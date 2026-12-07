"""Updates for the exe edition (PoTQuestOverlay.exe). The Python edition updates with
tools/self_update.py, which run.bat and tools/launch.py start.

On start the exe asks GitHub for the latest release (one request, about a second; skipped quietly
when offline or with "check_for_app_updates": false in config.json). When a newer release has the
exe zip, the new version is put together in _update/ next to the exe, from one of two downloads:

- the small update zip (usually ~4 MB): when every file this install lacks is in it. The release's
  file list (...-Windows-files.json) has each file's size and SHA-256; files this install already
  has (Qt, OpenCV... in _internal) are copied from here, and every file is checked against the list.
- the full exe zip (~70 MB) otherwise, or if anything about the small one doesn't add up.

Then the NEW exe is started as

    _update/<folder>/PoTQuestOverlay.exe --finish-update <path of the running exe> <its process id> [args]

while the running one quits. The new exe waits for the old one to close, moves the old
PoTQuestOverlay.exe, _internal and VERSION aside (*.old), copies its own in, then copies the release's
other files (quest data, README...) like the Python edition's updater does: config.json, your
downloads, logs and quests you made in the quest editor stay. Then it starts the updated overlay
(with the same args, e.g. --with-game), which deletes _update and the *.old copies. If copying the
program fails (most often: another copy of the overlay is still running), the old files are put
back, you can quit that copy and retry, or start the current version with --skip-update, so it
doesn't download the same update again straight away.

Keep the --finish-update arguments as they are: an installed exe hands them to the next version.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from . import applog
from . import config as C

log = logging.getLogger(__name__)

EXE_NAME = C.EXE_NAME
REPLACED = ("_internal", "VERSION")  # besides the exe itself
UPDATE_DIR = "_update"
FINISH_FLAG = "--finish-update"
NOTES = C.UPDATE_NOTES  # what the release brought; shown once the new version runs
# A restart after an update couldn't be installed: start without checking for updates this time.
# Versions up to 1.2.0 don't know it (see _knows_skip_flag).
SKIP_FLAG = "--skip-update"
_cleanup: threading.Thread | None = None  # clean_up's thread, so an update waits for it
_DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


# ---------- in the running app ----------
def app_dir() -> Path:
    return Path(sys.executable).resolve().parent


def check(local_version: str) -> dict | None:
    """The newer release if there is one with an exe zip, else None (also when offline)."""
    from tools import self_update
    try:
        rel = self_update.latest(C.UPDATE_REPO)
    except Exception as e:  # offline, GitHub down, rate limited...
        log.info("Couldn't check for overlay updates: %s", e)
        return None
    if not rel or not rel.get("exe_zip_url"):
        return None
    if self_update.parse(rel["version"]) <= self_update.parse(local_version):
        log.info("Overlay %s is up to date", local_version)
        return None
    return rel


def _open(url: str):
    """A release file (zip, file list) from GitHub."""
    from tools.self_update import HEADERS
    req = urllib.request.Request(url, headers={**HEADERS, "Accept": "application/octet-stream"})
    return urllib.request.urlopen(req, timeout=30)


def download(url: str, dest: Path, progress=None) -> None:
    """progress(done_bytes, total_bytes) -> False cancels (raises InterruptedError)."""
    with _open(url) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(256 * 1024):
            f.write(chunk)
            done += len(chunk)
            if progress and progress(done, total) is False:
                raise InterruptedError("cancelled")


def _unsafe(name: str) -> bool:
    """A path from an update (zip entry or file list) that could point outside its folder."""
    return name.startswith(("/", "\\")) or ".." in Path(name).parts or ":" in name


def _extract(zpath: Path, root: Path) -> Path:
    dest = root / UPDATE_DIR
    shutil.rmtree(dest, ignore_errors=True)
    with zipfile.ZipFile(zpath) as z:
        for name in z.namelist():  # refuse anything that would land outside the folder
            if _unsafe(name):
                raise ValueError(f"unsafe path in update: {name}")
        z.extractall(dest)
    return dest


def unpack(zpath: Path, root: Path) -> Path:
    """Unpacks a release's exe zip into root/_update; returns the folder holding the new exe."""
    dest = _extract(zpath, root)
    found = [p.parent for p in dest.rglob(EXE_NAME) if (p.parent / "_internal").is_dir()]
    if len(found) != 1 or not (found[0] / "VERSION").is_file():
        raise ValueError("the update zip doesn't look like this overlay")
    return found[0]


# ---------- the small update ----------
def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


_digests: dict[str, tuple[int, int, str]] = {}  # path -> (size, mtime, sha256): each file hashed once


def _same(p: Path, size: int, digest: str) -> bool:
    """p is the listed file. A file already hashed (the check before an update, then the copy) isn't
    hashed again unless it changed since (size or modification time)."""
    try:
        st = p.stat()
        if st.st_size != size:
            return False
        key = str(p.resolve())
        known = _digests.get(key)
        if known is None or known[:2] != (st.st_size, st.st_mtime_ns):
            known = _digests[key] = (st.st_size, st.st_mtime_ns, sha256(p))
        return known[2] == digest
    except OSError:
        return False


def files_needed(files: dict, root: Path, tick=None) -> list[str]:
    """The files of a release (its file list) this install doesn't have as they are. tick() after
    each file (the update window stays responsive while ~200 MB are checked)."""
    need = []
    for n, (size, digest) in files.items():
        if not _same(root / n, size, digest):
            need.append(n)
        if tick:
            tick()
    return need


def fetch_file_list(url: str) -> dict:
    with _open(url) as r:
        lst = json.loads(r.read().decode("utf-8"))
    if not isinstance(lst.get("files"), dict) or not isinstance(lst.get("update_zip"), list):
        raise ValueError("unexpected file list")
    bad = [n for n in [*lst["files"], *lst["update_zip"]] if not isinstance(n, str) or _unsafe(n)]
    if bad:  # the same rule as zip entries: every file stays inside the install
        raise ValueError(f"unsafe path in file list: {bad[0]}")
    return lst


def small_update(rel: dict, root: Path, tick=None) -> dict | None:
    """The release's file list if its update zip has everything this install lacks, else None."""
    if not rel.get("patch_zip_url") or not rel.get("files_url"):
        return None
    lst = fetch_file_list(rel["files_url"])
    need = files_needed(lst["files"], root, tick)
    missing = set(need) - set(lst["update_zip"])
    if missing:
        log.info("The small update lacks %d file(s) this install needs (e.g. %s): full download",
                 len(missing), sorted(missing)[0])
        return None
    return lst


def unpack_small(zpath: Path, lst: dict, root: Path, tick=None) -> Path:
    """Puts the new version together in root/_update: the update zip, plus the files this install
    already has (copied). Every file is checked against the release's list."""
    dest = _extract(zpath, root)
    found = [p.parent for p in dest.rglob(EXE_NAME)]
    if len(found) != 1:
        raise ValueError("the update zip doesn't look like this overlay")
    new_dir = found[0]
    files = lst["files"]
    for n, (size, digest) in files.items():
        p = new_dir / n
        if p.is_file():  # from the zip: must be exactly the listed file
            if not _same(p, size, digest):
                raise ValueError(f"{n} in the update zip isn't the listed file")
            continue
        src = root / n
        if not _same(src, size, digest):  # changed since the check: let the full zip do it
            raise ValueError(f"{n} isn't the same here any more")
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, p)
        if p.stat().st_size != size:
            raise ValueError(f"copying {n} failed")
        if tick:
            tick()
    extra = [p for p in new_dir.rglob("*") if p.is_file() and p.relative_to(new_dir).as_posix() not in files]
    if extra or not (new_dir / "_internal").is_dir() or not (new_dir / "VERSION").is_file():
        raise ValueError("the update doesn't match its file list")
    return new_dir


def start_new_version(new_dir: Path, args: list[str]) -> None:
    """Starts the new exe in update mode; the caller must quit right after."""
    subprocess.Popen([str(new_dir / EXE_NAME), FINISH_FLAG, str(Path(sys.executable).resolve()), str(os.getpid()),
                      *args], cwd=str(new_dir), creationflags=_DETACHED, close_fds=True)


def leftovers(root: Path) -> list[Path]:
    names = [UPDATE_DIR, UPDATE_DIR + ".zip", EXE_NAME + ".old"] + [n + ".old" for n in REPLACED]
    return [root / n for n in names if (root / n).exists()]


def clean_up(root: Path | None = None, tries: int = 30) -> threading.Thread | None:
    """Deletes what an update left behind. Runs in the background: the process that did the update
    may take a moment to close."""
    root = root or app_dir()
    if not leftovers(root):
        return None

    def run():
        for _ in range(tries):
            for p in leftovers(root):
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    try:
                        p.unlink()
                    except OSError:
                        pass
            if not leftovers(root):
                return
            time.sleep(1)
    global _cleanup
    t = _cleanup = threading.Thread(target=run, daemon=True, name="update-cleanup")
    t.start()
    return t


def wait_for_clean_up(timeout_s: float = 40) -> bool:
    """True once clean_up is done. An update must wait for it: it deletes _update and _update.zip,
    the very paths a new update is downloaded and unpacked to."""
    t = _cleanup
    if t is not None:
        t.join(timeout_s)
        return not t.is_alive()
    return True


def prepare(rel: dict, root: Path, zpath: Path, progress=None, status=lambda text, installing=False: None) -> Path:
    """Downloads the new version and puts it together in root/_update (the small update if it's
    enough, the full zip otherwise); returns the folder of the new exe."""
    def sized(size):  # GitHub may not say how big the download is: the release does
        return lambda done, total: progress(done, total or size) if progress else True

    lst = None
    try:
        status("Checking which files changed…")
        lst = small_update(rel, root, tick=lambda: status("Checking which files changed…"))
    except Exception as e:  # no list, offline for a moment...: the full zip still works
        log.info("No small update (%s): full download", e)
    if lst is not None:
        size = rel.get("patch_zip_size") or 0
        try:
            status(f"Downloading the changed files ({size / 1e6:.1f} MB)…")
            download(rel["patch_zip_url"], zpath, sized(size))
            status("Installing…", installing=True)
            new_dir = unpack_small(zpath, lst, root, tick=lambda: status("Installing…", installing=True))
            log.info("Small update to %s ready (%.1f MB downloaded)", rel["version"], zpath.stat().st_size / 1e6)
            return new_dir
        except InterruptedError:
            raise
        except Exception as e:
            log.warning("The small update didn't work (%s): downloading the full version", e)
            shutil.rmtree(root / UPDATE_DIR, ignore_errors=True)
    size = rel.get("exe_zip_size") or 0
    status(f"Downloading ({size / 1e6:.0f} MB)…")
    download(rel["exe_zip_url"], zpath, sized(size))
    status("Installing…", installing=True)
    return unpack(zpath, root)


def run_update_ui(cfg: dict, local_version: str, args: list[str]) -> bool:
    """Checks for a newer exe and installs it with a progress window. True = the new version is
    starting and this one has to quit; False = carry on (up to date, offline, cancelled, failed)."""
    if cfg.get("check_for_app_updates", True) is False:
        return False
    rel = check(local_version)
    if not rel:
        return False
    if not wait_for_clean_up():
        log.info("The last update's files are still in use; installing %s next time", rel["version"])
        return False
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog

    root = app_dir()
    notes = rel["notes"][:600]
    log.info("A new version of the overlay is out: %s (you have %s)", rel["version"], local_version)
    head = f"Updating PoT Quest Overlay to {rel['version']} (you have {local_version})"
    dlg = QProgressDialog("", "Skip for now", 0, 100)
    dlg.setWindowTitle("PoT Quest Overlay update")
    dlg.setWindowModality(Qt.ApplicationModal)
    dlg.setMinimumWidth(460)
    dlg.setMinimumDuration(0)
    dlg.setValue(0)

    def status(text, installing=False):
        dlg.setLabelText("\n".join(filter(None, (head, text))) + (f"\n\n{notes}" if notes else ""))
        if installing:
            dlg.setCancelButton(None)
        else:  # downloading (again, after a small update that didn't work out): it can be skipped
            dlg.setCancelButtonText("Skip for now")
        QApplication.processEvents()

    def progress(done, total):
        if total:
            dlg.setValue(min(99, int(done * 100 / total)))
        QApplication.processEvents()
        return not dlg.wasCanceled()

    status("")
    zpath = root / (UPDATE_DIR + ".zip")
    try:
        new_dir = prepare(rel, root, zpath, progress, status)
        from tools import self_update
        self_update.write_notes(new_dir, rel)
        start_new_version(new_dir, args)
        log.info("Update to %s downloaded; the new version takes over", rel["version"])
        return True
    except InterruptedError:
        log.info("Update to %s skipped", rel["version"])
    except Exception as e:  # never stop the overlay from starting
        log.exception("Update to %s failed", rel["version"])
        QMessageBox.warning(None, "PoT Quest Overlay update",
                            f"Couldn't install the update to {rel['version']} ({e}).\n\n"
                            "Starting the current version; it tries again next time.")
    finally:
        dlg.close()
        try:
            zpath.unlink()
        except OSError:
            pass
    clean_up(root)
    return False


# ---------- in the new exe, started with --finish-update ----------
def _wait_for_exit(pid: int, timeout_s: float = 60) -> None:
    SYNCHRONIZE = 0x00100000
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(SYNCHRONIZE, False, pid)
    if h:  # no handle = it's gone already
        k32.WaitForSingleObject(h, int(timeout_s * 1000))
        k32.CloseHandle(h)


def _retry(fn, tries: int = 20):
    for i in range(tries):
        try:
            return fn()
        except OSError:
            if i == tries - 1:
                raise
            time.sleep(0.5)  # an antivirus scan or the old process still letting go


def _remove(p: Path) -> None:
    if p.is_dir():
        shutil.rmtree(p)
    elif p.exists():
        p.unlink()


def swap(new_dir: Path, exe: Path) -> None:
    """Replaces exe (and the _internal and VERSION next to it) with the ones in new_dir.
    On failure everything is put back as it was and the error is raised."""
    target = exe.parent
    pairs = [(new_dir / EXE_NAME, exe)] + [(new_dir / n, target / n) for n in REPLACED]
    for new, _ in pairs:
        if not new.exists():
            raise FileNotFoundError(new)
    moved: list[tuple[Path, Path]] = []
    created: list[Path] = []
    try:
        for _, cur in pairs:
            old = cur.with_name(cur.name + ".old")
            _retry(lambda: _remove(old))
            if cur.exists():
                _retry(lambda: cur.rename(old))
                moved.append((cur, old))
        for new, cur in pairs:
            created.append(cur)
            if new.is_dir():
                shutil.copytree(new, cur)
            else:
                shutil.copy2(new, cur)
    except Exception:
        for cur in created:
            try:
                _remove(cur)
            except OSError:
                pass
        for cur, old in moved:
            try:
                if not cur.exists():
                    old.rename(cur)
            except OSError:
                pass
        raise


def _note(target: Path, msg: str) -> None:
    """A line in the installed overlay's log (data/overlay.log; its Log page shows it)."""
    try:
        (target / "data").mkdir(exist_ok=True)
        with open(target / "data" / "overlay.log", "a", encoding="utf-8") as f:
            f.write(time.strftime(applog.DATEFMT) + f" INFO update: {msg}\n")
    except OSError:
        pass


def _message(text: str, flags: int) -> int:
    """A Windows message box (the finishing exe has no Qt window); returns the button clicked."""
    return ctypes.windll.user32.MessageBoxW(None, text, "PoT Quest Overlay update", flags)


MB_WARNING, MB_ERROR, MB_RETRYCANCEL, IDRETRY = 0x30, 0x10, 0x5, 4


def _knows_skip_flag(target: Path) -> bool:
    """Whether the installed (old) version understands SKIP_FLAG: every version after 1.2.0 does.
    An older one would download the same update again at once, so it isn't restarted."""
    try:
        from tools import self_update
        return self_update.parse((target / "VERSION").read_text(encoding="utf-8").strip()) > \
            self_update.parse("1.2.0")
    except Exception:
        return False


def _repair(exe: Path) -> None:
    """After a failed install: anything still missing (the rollback couldn't put it back) comes back
    from its *.old copy."""
    for cur in [exe] + [exe.parent / n for n in REPLACED]:
        old = cur.with_name(cur.name + ".old")
        if not cur.exists() and old.exists():
            try:
                _retry(lambda: old.rename(cur))
            except OSError:
                pass


def _start(exe: Path, args: list[str], target: Path) -> None:
    try:
        subprocess.Popen([str(exe), *args], cwd=str(target), creationflags=_DETACHED, close_fds=True)
    except OSError as e:
        _note(target, f"couldn't start {exe.name}: {e!r}")
        _message(f"Couldn't start the overlay ({e}).\n\nIts files are in {target}. If it doesn't start, "
                 "download it again from the project page (your settings in config.json stay).", MB_ERROR)


def finish_update(args: list[str]) -> int:
    """Entry point of --finish-update <old exe> <old pid> [args] (see the module notes)."""
    if len(args) < 2:
        return 2
    exe, pid, rest = Path(args[0]), int(args[1]), args[2:]
    target = exe.parent
    new_dir = app_dir()
    _wait_for_exit(pid)
    knows_skip = _knows_skip_flag(target)
    while True:
        try:
            swap(new_dir, exe)
            break
        except Exception as e:
            _note(target, f"failed: {e!r}")
            then = ("Cancel starts the current version; it tries the update again next time." if knows_skip else
                    "Cancel: start the overlay again yourself later; it tries the update again then.")
            if _message(f"Couldn't install the update ({e}).\n\nIs the overlay still running somewhere (its "
                        f"icon in the tray, bottom right)? Quit it there, then click Retry.\n\n{then}",
                        MB_WARNING | MB_RETRYCANCEL) == IDRETRY:
                continue
            _repair(exe)
            if knows_skip:
                _start(exe, [SKIP_FLAG, *rest], target)
            return 1
    version = (new_dir / "VERSION").read_text(encoding="utf-8").strip()
    try:  # quest data, README...: the program is in place already, so a problem here isn't fatal
        from tools import self_update
        self_update.apply_files(new_dir, target, skip=(EXE_NAME, "_internal/", "VERSION", NOTES))
    except Exception as e:
        _note(target, f"couldn't copy all of {version}'s data files: {e!r}")
    try:
        shutil.copy2(new_dir / NOTES, target / "data" / NOTES)
    except OSError:
        pass
    _note(target, f"installed {version}")
    _start(exe, rest, target)
    return 0
