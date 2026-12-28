"""Party position sharing: share your live map position with friends using a short room code.

Uses a lightweight HTTPS relay (Cloudflare Worker + Durable Object, see relay/) with Python's
built-in urllib — no extra packages required. Each sync POST sends your own position and returns
the room's active members in one round trip.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import logging
import math
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from PySide6.QtCore import QThread, Signal

log = logging.getLogger("potoverlay.party")

# Default public relay URL (deployed from relay/); can be overridden with "party_relay_url" in config.json.
DEFAULT_RELAY_URL = "https://pot-quest-overlay-party.fluffyteddy.workers.dev"

MAX_RESPONSE_BYTES = 65_536
MAX_MEMBERS = 32
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}\Z")
_MAP_RE = re.compile(r"^[a-z0-9_]{1,32}\Z")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

# Short, easy-to-read dinosaur prefixes + unambiguous characters (no 0/O/1/I/L) for room codes.
CODE_WORDS = (
    "REX", "SPINO", "SARCO", "ALLO", "CERATO", "STEGO", "PACHY", "DEINO",
    "STRUTHI", "HATZ", "THAL", "MEGA", "IGGY", "MIRA", "TITAN", "RHAMPH",
)
CODE_CHARS = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"

PARTY_COLORS = (
    "#3fd2ff", "#ff6bd6", "#7cff6b", "#ff9f40",
    "#c77dff", "#ff5f5f", "#5fffd7", "#ffe85f",
)

MOVE_INTERVAL_S = 1.2   # sync cadence while your dinosaur is moving
STILL_INTERVAL_S = 3.0  # sync cadence while standing still or in menus
MEMBER_STALE_S = 15.0   # drop a member locally if no fresh ping within this window


@dataclass
class PartyMember:
    id: str
    name: str
    map: str
    x: float | None
    y: float | None
    color: str
    seen_mono: float = 0.0  # local monotonic timestamp when last seen


def make_room_code() -> str:
    """Generate an easy-to-share room code like 'REX-K7M4P2' (~33.7 bits of entropy)."""
    word = secrets.choice(CODE_WORDS)
    suffix = "".join(secrets.choice(CODE_CHARS) for _ in range(6))
    return f"{word}-{suffix}"


def normalize_code(code: str) -> str:
    return "".join(ch for ch in (code or "").strip().upper() if ch.isalnum() or ch == "-")


def room_id(code: str) -> str:
    """Hash a human room code into a 32-char hex room ID so the raw code never appears in URLs."""
    norm = normalize_code(code).replace("-", "")
    if len(norm) < 4:
        return ""
    return hashlib.sha256(f"pot-overlay-party-v1:{norm}".encode("utf-8")).hexdigest()[:32]


def pick_color(client_id: str) -> str:
    idx = int(hashlib.sha256(client_id.encode("utf-8")).hexdigest()[:8], 16) % len(PARTY_COLORS)
    return PARTY_COLORS[idx]


def _friendly_error(exc: Exception) -> tuple[str, bool]:
    """Turn a relay/network error into plain English plus whether retrying is pointless (fatal)."""
    if isinstance(exc, urllib.error.HTTPError):
        err_msg = ""
        try:
            body = exc.read(4096)
            parsed = json.loads(body.decode("utf-8", "replace"))
            if isinstance(parsed, dict):
                err_msg = str(parsed.get("error") or "").strip().lower()
        except Exception:
            pass
        finally:
            try:
                exc.close()
            except Exception:
                pass
        if exc.code == 403 and "room full" in err_msg:
            return "Room is full (16 players max).", True
        if exc.code == 400 and "invalid room" in err_msg:
            return "Invalid room code.", True
        if exc.code == 403 and "forbidden" in err_msg:
            return "Party session was rejected by the relay; try rejoining.", True
        return f"Party relay returned HTTP {exc.code}.", False
    if isinstance(exc, TimeoutError):
        return "Party relay timed out — check your internet connection.", False
    if isinstance(exc, urllib.error.URLError):
        return "Cannot reach party relay — check your internet connection.", False
    return str(exc) or "Connection error", False


def check_relay_url(url: str) -> str:
    """Only HTTPS relay URLs (plus localhost HTTP for local testing); never file:// or redirects."""
    u = urllib.parse.urlsplit((url or "").strip())
    host = (u.hostname or "").lower()
    if u.scheme == "https" and host:
        return url
    if u.scheme == "http" and host in _LOOPBACK_HOSTS:
        return url
    raise ValueError(f"refusing unsafe party relay URL: {url!r}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError(f"refusing redirect ({code}) from party relay")


_OPENER = urllib.request.build_opener(_NoRedirect())


def post_json(url: str, payload: dict, timeout: float = 5.0) -> dict:
    check_relay_url(url)
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "PoT-Quest-Overlay"},
    )
    with _OPENER.open(req, timeout=timeout) as resp:
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("party relay response too large")
    out = json.loads(raw.decode("utf-8"))
    if not isinstance(out, dict):
        raise ValueError("party relay returned non-object JSON")
    return out


class PartyWorker(QThread):
    """Background sync loop for one joined party room."""

    members_changed = Signal(object)  # list[PartyMember] (other players in the room)
    status_changed = Signal(str)      # human-readable connection status for the control panel

    def __init__(self, relay_url: str, code: str, name: str, get_position):
        super().__init__()
        self.relay_url = (relay_url or "").strip().rstrip("/")
        self.code = normalize_code(code)
        self.rid = room_id(self.code)
        self.name = (name or "").strip()[:24] or "Player"
        self.client_id = secrets.token_hex(8)
        self.client_token = secrets.token_hex(16)
        self.color = pick_color(self.client_id)
        self._get_position = get_position
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._last_sent_pos: tuple[str, float, float] | None = None

    def set_name(self, name: str) -> None:
        with self._lock:
            self.name = (name or "").strip()[:24] or "Player"

    def stop(self) -> None:
        self._stop.set()

    def _endpoint(self) -> str:
        return f"{self.relay_url}/room/{self.rid}"

    def run(self) -> None:
        if not self.relay_url or not self.rid:
            self.status_changed.emit("Party relay is not configured.")
            return
        try:
            check_relay_url(self._endpoint())
        except ValueError:
            self.status_changed.emit("Party relay URL must use https://.")
            return
        self.status_changed.emit(f"Connecting to {self.code}...")
        errors = 0
        last_err = ""
        while not self._stop.is_set():
            t0 = time.perf_counter()
            pos = self._get_position()
            map_name = ""
            x = y = None
            moved = False
            if pos is not None and time.monotonic() - float(pos.get("time", 0.0)) < 5.0:
                map_name = str(pos.get("map") or "")
                pt = pos.get("player")
                if pt is not None and len(pt) >= 2:
                    x, y = float(pt[0]), float(pt[1])
                    prev = self._last_sent_pos
                    if prev is None or prev[0] != map_name or math.hypot(x - prev[1], y - prev[2]) >= 8.0:
                        moved = True
                    self._last_sent_pos = (map_name, x, y)
            with self._lock:
                my_name = self.name
            payload = {
                "id": self.client_id,
                "token": self.client_token,
                "name": my_name,
                "map": map_name,
                "x": x,
                "y": y,
                "color": self.color,
            }
            try:
                res = post_json(self._endpoint(), payload, timeout=5.0)
                errors = 0
                last_err = ""
                now_m = time.monotonic()
                others: list[PartyMember] = []
                raw_members = res.get("members")
                if not isinstance(raw_members, list):
                    raw_members = []
                for m in raw_members[:MAX_MEMBERS]:
                    if not isinstance(m, dict):
                        continue
                    mid = str(m.get("id") or "")[:32]
                    if not mid or mid == self.client_id:
                        continue
                    try:
                        age_s = float(m.get("age_ms") or 0) / 1000.0
                    except (ValueError, TypeError):
                        continue
                    if not math.isfinite(age_s) or age_s > MEMBER_STALE_S:
                        continue
                    age_s = max(0.0, age_s)
                    mx, my = m.get("x"), m.get("y")
                    try:
                        fx = float(mx) if mx is not None else None
                        fy = float(my) if my is not None else None
                    except (ValueError, TypeError):
                        fx = fy = None
                    if fx is not None and fy is not None and not (math.isfinite(fx) and math.isfinite(fy)):
                        fx = fy = None
                    mmap = str(m.get("map") or "").strip()
                    if not _MAP_RE.match(mmap):
                        mmap = ""
                    mcol = str(m.get("color") or "")
                    if not _COLOR_RE.match(mcol):
                        mcol = "#3fd2ff"
                    others.append(PartyMember(
                        id=mid,
                        name=str(m.get("name") or "Player")[:24],
                        map=mmap,
                        x=fx,
                        y=fy,
                        color=mcol,
                        seen_mono=now_m - age_s,
                    ))
                if self._stop.is_set():
                    break
                self.members_changed.emit(others)
                total = len(others) + 1
                if others:
                    names = ", ".join(m.name for m in others[:4])
                    extra = f" +{len(others) - 4}" if len(others) > 4 else ""
                    self.status_changed.emit(f"Connected ({total} in room): {names}{extra}")
                else:
                    self.status_changed.emit(f"Room {self.code} ready — waiting for friends to join")
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, ValueError, TypeError, OSError) as e:
                if self._stop.is_set():
                    break
                msg, fatal = _friendly_error(e)
                errors += 1
                if msg != last_err:
                    log.warning("Party sync failed: %s (%s)", msg, e)
                    last_err = msg
                if fatal:
                    self.members_changed.emit([])
                    self.status_changed.emit(msg)
                    break
                if errors >= 3:
                    self.members_changed.emit([])
                self.status_changed.emit(f"Reconnecting... {msg}")

            wait_s = MOVE_INTERVAL_S if moved else STILL_INTERVAL_S
            if errors:
                wait_s = min(10.0, 2.0 * errors)
            rem = wait_s - (time.perf_counter() - t0)
            if rem > 0:
                self._stop.wait(rem)

        # Best-effort clean leave so friends see us disappear right away (skip if relay is down).
        if errors == 0:
            try:
                post_json(self._endpoint(), {"id": self.client_id, "token": self.client_token, "leave": True},
                          timeout=1.5)
            except Exception:
                pass
        self.members_changed.emit([])
