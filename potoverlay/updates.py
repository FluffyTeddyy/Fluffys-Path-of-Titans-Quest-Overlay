"""Is newer quest data out? One small request to Potservers, compared with the date stamped into
data/quests/*.json when they were built. Downloading is what's slow (update-data.bat); checking isn't.
"""
from __future__ import annotations

import json
import logging
import threading
import urllib.parse
import urllib.request

from PySide6.QtCore import QObject, Signal

from . import config as C

log = logging.getLogger(__name__)
QUESTS_URL = "https://potservers.net/api/v1/quests"
ALLOWED_HOST = "potservers.net"
MAX_QUESTS_LIST_BYTES = 10 * 1024 * 1024
HEADERS = {"User-Agent": "pot-quest-overlay/0.1 (personal minimap overlay)"}


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        u = urllib.parse.urlsplit(target)
        if u.scheme != "https" or (u.hostname or "").lower() != ALLOWED_HOST:
            raise ValueError(f"refusing redirect to {target!r}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SameHostRedirect())


def local_data_date() -> str:
    """Date of the quest data in use ("" if unknown, e.g. built before dates were stamped)."""
    dates = []
    for p in C.QUESTS_DIR.glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8")).get("data_updated_at", "")
        except (OSError, ValueError):
            continue
        if d:
            dates.append(d)
    # No stamp (built by an older version): treat as old, so an update gets offered. (Not the
    # downloaded list's date: an update replaces that first, before the quest files are rebuilt.)
    return min(dates) if dates else ""


def remote_data_date(timeout: float = 15.0) -> str:
    with _OPENER.open(urllib.request.Request(QUESTS_URL, headers=HEADERS), timeout=timeout) as r:
        raw = r.read(MAX_QUESTS_LIST_BYTES + 1)
    if len(raw) > MAX_QUESTS_LIST_BYTES:
        raise ValueError("Potservers quest list response too large")
    return json.loads(raw)["meta"].get("updated_at", "")


def is_newer(remote: str, local: str) -> bool:
    # ISO-8601 UTC strings ("2026-11-12T23:08:25Z") sort correctly as text.
    return bool(remote) and (not local or remote > local)


class UpdateChecker(QObject):
    """Checks in a background thread; emits `available(remote_date, local_date)` if newer data is out."""

    available = Signal(str, str)

    def check(self) -> None:
        threading.Thread(target=self._run, name="update-check", daemon=True).start()

    def _run(self) -> None:
        try:
            local = local_data_date()
            remote = remote_data_date()
        except Exception as e:  # offline, site down...: just try again next start
            log.info("Quest data update check skipped: %s", e)
            return
        log.info("Quest data: ours %s, Potservers %s", local or "?", remote or "?")
        if is_newer(remote, local):
            self.available.emit(remote, local)


def app_version_state(cfg: dict, latest=None) -> tuple[str, str]:
    """Is a newer version of the overlay out on GitHub? (state, newest version). States: "new"
    (restarting installs it), "current", "off" (updates turned off in config.json), "git" (a git
    checkout: git updates it, not a restart), "no_zip" (released without this edition's zip, so a
    restart wouldn't install it). Raises when GitHub can't be reached. `latest` is for the tests."""
    from appkit import fetch
    from appkit.info import parse_version

    from .appinfo import APP
    rel = (latest or fetch.latest)(APP)
    newest = (rel or {}).get("version", "")
    if not rel or parse_version(newest) <= parse_version(C.app_version()):
        return "current", newest
    if cfg.get("check_for_app_updates", True) is False:
        return "off", newest
    if not C.FROZEN and (C.ROOT / ".git").exists():
        return "git", newest
    if not rel.get("exe_zip_url" if C.FROZEN else "zip_url"):
        return "no_zip", newest
    return "new", newest


class AppVersionChecker(QObject):
    """Asks GitHub in a background thread; emits `done(state, newest version, error)`: see
    app_version_state for the states, plus "error" when GitHub couldn't be reached."""

    done = Signal(str, str, str)

    def check(self, cfg: dict) -> None:
        threading.Thread(target=self._run, args=(dict(cfg),), name="version-check", daemon=True).start()

    def _run(self, cfg: dict) -> None:
        try:
            state, newest, error = *app_version_state(cfg), ""
            log.info("Version check: newest %s, this one %s (%s)", newest or "?", C.app_version(), state)
        except Exception as e:  # offline, GitHub down, rate limited...
            log.info("Couldn't check for a new version: %s", e)
            state, newest, error = "error", "", str(getattr(e, "reason", e))
        try:
            self.done.emit(state, newest, error)
        except RuntimeError:  # the control panel closed meanwhile (the app is quitting)
            pass
