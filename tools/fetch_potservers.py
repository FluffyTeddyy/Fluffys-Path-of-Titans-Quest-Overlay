"""Download map images, item spawn points and quests from the Potservers API.

    python -m tools.fetch_potservers                # all maps, skip what's already downloaded
    python -m tools.fetch_potservers --maps riparia
    python -m tools.fetch_potservers --refresh      # re-download everything

Data from Potservers (https://potservers.net). Unofficial; Path of Titans belongs to Alderon Games.
The API allows 120 requests a minute; this stays under that. After downloading it runs
tools.build_quests to turn the raw data into data/quests/<map>.json.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from potoverlay import config as C
from potoverlay.netutil import check_https_host, host_opener

BASE = "https://potservers.net/api/v1"
ALLOWED_HOST = "potservers.net"
MAPS = ("riparia", "gondwa", "gondwa_tlc", "panjura")
RAW = C.DATA_DIR / "potservers"
HEADERS = {"User-Agent": "pot-quest-overlay/0.1 (personal minimap overlay)"}
MIN_INTERVAL = 0.6  # seconds between requests (100/min)
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]+\Z")

_last = 0.0


def check_url(url: str) -> str:
    """Only HTTPS requests to Potservers itself (never http://, file://, or another host)."""
    return check_https_host(url, ALLOWED_HOST)


_OPENER = host_opener(ALLOWED_HOST)


def _sleep_cancel(seconds: float, cancel: threading.Event | None) -> None:
    if seconds <= 0:
        return
    if cancel is not None:
        if cancel.wait(seconds):
            raise InterruptedError("cancelled")
    else:
        time.sleep(seconds)


def fetch(url: str, retries: int = 4, cancel: threading.Event | None = None) -> bytes:
    global _last
    check_url(url)
    for attempt in range(retries):
        if cancel is not None and cancel.is_set():
            raise InterruptedError("cancelled")
        wait = MIN_INTERVAL - (time.monotonic() - _last)
        _sleep_cancel(wait, cancel)
        _last = time.monotonic()
        try:
            with _OPENER.open(urllib.request.Request(url, headers=HEADERS), timeout=120) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                if attempt + 1 < retries:
                    _sleep_cancel(10 * (attempt + 1), cancel)
                continue
            raise
        except urllib.error.URLError:
            if attempt + 1 < retries:
                _sleep_cancel(5 * (attempt + 1), cancel)
    raise RuntimeError(f"giving up on {url}")


def save(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)


def _image_url_from_bytes(raw: bytes) -> str | None:
    try:
        data = json.loads(raw.decode("utf-8"))["data"]
        return next(i["url"] for i in data["images"] if i["size"] == 4096 and i["format"] == "webp")
    except (UnicodeDecodeError, ValueError, KeyError, StopIteration):
        return None


def _image_url(map_json: Path) -> str | None:
    try:
        return _image_url_from_bytes(map_json.read_bytes())
    except OSError:
        return None


def fetch_map(name: str, refresh: bool, image: bool = False, retries: int = 4,
              cancel: threading.Event | None = None) -> None:
    """`image`: download the picture again even if its URL looks unchanged (it's outdated)."""
    def _get(url: str) -> bytes:
        if retries == 4 and cancel is None:
            return fetch(url)
        try:
            return fetch(url, retries=retries, cancel=cancel)
        except TypeError:
            return fetch(url)

    path = RAW / f"map_{name}.json"
    old_url = _image_url(path)
    raw_bytes = None
    if refresh or image or not path.exists():
        print(f"[{name}] map data...", flush=True)
        raw_bytes = _get(f"{BASE}/maps/{name}")
        url = _image_url_from_bytes(raw_bytes)
    else:
        url = old_url
    out = C.MAPS_DIR / f"{name}.webp"
    # The image URL carries a version (?v=...): only download when it changed (or is missing).
    # Save map_<name>.json AFTER the image succeeds so an interrupted download retries on next run.
    if image or not out.exists() or (refresh and url != old_url):
        if not url:
            raise ValueError(f"no 4096px webp image URL in {path.name}")
        print(f"[{name}] map image 4096px...", flush=True)
        save(out, _get(url))
        print(f"[{name}] saved {out.name} ({out.stat().st_size / 1e6:.1f} MB)", flush=True)
    elif refresh:
        print(f"[{name}] map image unchanged, kept", flush=True)
    if raw_bytes is not None:
        save(path, raw_bytes)


def fetch_hd(name: str) -> Path:
    """Potservers' biggest picture of the map (16384 px JPEG, ~135 MB) for the build tools that
    trace water: data/potservers/hd/<map>.jpg, the same version as the map picture (downloaded again
    when that changes). Not used by the overlay itself."""
    path = RAW / f"map_{name}.json"
    if not path.exists():
        save(path, fetch(f"{BASE}/maps/{name}"))
    images = json.loads(path.read_text(encoding="utf-8"))["data"]["images"]
    url = max((i for i in images if i["format"] == "jpeg"), key=lambda i: i["size"])["url"]
    out, stamp = RAW / "hd" / f"{name}.jpg", RAW / "hd" / f"{name}.url"
    if not out.exists() or not stamp.exists() or stamp.read_text(encoding="utf-8") != url:
        print(f"[{name}] map picture {url.split('size=')[1].split('&')[0]}px (about 135 MB)...", flush=True)
        save(out, fetch(url))
        stamp.write_text(url, encoding="utf-8")
    return out


def fetch_quests(maps: tuple[str, ...], refresh: bool) -> None:
    lst_path = RAW / "quests.json"
    if refresh or not lst_path.exists():
        save(lst_path, fetch(f"{BASE}/quests"))
    listing = json.loads(lst_path.read_text(encoding="utf-8"))["data"]
    quests = [q for q in listing if q.get("map") in maps and _SAFE_ID.match(str(q.get("id") or ""))]
    qdir = RAW / "quests"
    # Quests removed from the game (gone from the list) must not linger in the quest files.
    current = {q["id"] for q in listing if _SAFE_ID.match(str(q.get("id") or ""))}
    stale = [p for p in qdir.glob("*.json") if p.stem not in current] if qdir.exists() else []
    for p in stale:
        p.unlink()
    if stale:
        print(f"removed {len(stale)} quests no longer in the game", flush=True)
    marker = RAW / ".refresh_in_progress"
    if refresh:
        # A refresh re-downloads everything. If an earlier one was interrupted, carry on from it:
        # files written since it started are already fresh.
        if not marker.exists():
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("started", encoding="utf-8")
        else:
            print("continuing an interrupted update", flush=True)
        since = marker.stat().st_mtime

        def fresh(p: Path) -> bool:
            return p.exists() and p.stat().st_mtime >= since
        todo = [q for q in quests if not fresh(qdir / f"{q['id']}.json")]
    else:
        todo = [q for q in quests if not (qdir / f"{q['id']}.json").exists()]
    print(f"quests: {len(quests)} for {', '.join(maps)}, {len(todo)} to download "
          f"(~{len(todo) * MIN_INTERVAL / 60:.0f} min)", flush=True)
    for i, q in enumerate(todo, 1):
        save(qdir / f"{q['id']}.json", fetch(q["url"]))
        if i % 50 == 0 or i == len(todo):
            print(f"  {i}/{len(todo)}", flush=True)
    marker.unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--maps", nargs="+", default=list(MAPS), choices=MAPS)
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--images-only", action="store_true",
                    help="only the map images (the quest files in data/quests are already there)")
    args = ap.parse_args()
    maps = tuple(args.maps)
    for m in maps:
        fetch_map(m, args.refresh)
    if args.images_only:
        print("done", flush=True)
        return 0
    fetch_quests(maps, args.refresh)
    if not args.no_build:
        from tools.build_quests import build_all

        build_all(maps)
    print("done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
