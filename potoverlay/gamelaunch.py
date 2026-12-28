"""Start Path of Titans together with the overlay (desktop shortcut "Path of Titans + Overlay").

The game itself can't be started directly: the Alderon Games Launcher starts it with a fresh
sign-in (-AuthToken). So the shortcut opens the launcher (you click Play as usual) and starts the
overlay in "with game" mode: it waits without looking at the screen, only checking every few
seconds whether the game's process is running, starts tracking when it is, and quits when the game
closes.

The launcher is found wherever it was installed: its Windows uninstall entry, then its
alderon-games:// link handler, then the default folder.
"""
from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import winreg
from ctypes import wintypes
from pathlib import Path

log = logging.getLogger(__name__)

GAME_PROCESSES = ("pathoftitans-win64-shipping.exe", "pathoftitans-win64-shipping_be.exe")
SHORTCUT_NAME = "Path of Titans + Overlay.lnk"


# ---------- finding the launcher ----------
def _reg_values(root, path: str):
    try:
        with winreg.OpenKey(root, path) as k:
            i = 0
            while True:
                try:
                    yield winreg.EnumValue(k, i)
                except OSError:
                    return
                i += 1
    except OSError:
        return


def _exe_from(text: str) -> Path | None:
    """'"C:\\x\\Alderon Games Launcher.exe" "%1"' or 'C:\\x\\Launcher.exe,0' -> the exe path."""
    text = (text or "").strip()
    if text.startswith('"'):
        text = text[1:].split('"', 1)[0]
    else:
        text = text.split(",")[0].strip()
    p = Path(text)
    return p if p.suffix.lower() == ".exe" and p.exists() else None


def find_launcher() -> Path | None:
    """The Alderon Games Launcher's exe, wherever it was installed."""
    # 1) Its uninstall entry (per-user or per-machine install).
    for root, base in ((winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
                       (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
                       (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall")):
        try:
            with winreg.OpenKey(root, base) as k:
                n = winreg.QueryInfoKey(k)[0]
                subs = [winreg.EnumKey(k, i) for i in range(n)]
        except OSError:
            continue
        for sub in subs:
            vals = dict((name, val) for name, val, _ in _reg_values(root, f"{base}\\{sub}"))
            if str(vals.get("DisplayName", "")).lower().startswith("alderon games launcher"):
                for key in ("DisplayIcon", "InstallLocation"):
                    v = str(vals.get(key) or "")
                    exe = _exe_from(v) if key == "DisplayIcon" else (
                        Path(v) / "Alderon Games Launcher.exe" if v and (Path(v) / "Alderon Games Launcher.exe").exists()
                        else None)
                    if exe:
                        return exe
    # 2) The alderon-games:// link handler it registers.
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            cmd = winreg.QueryValue(root, r"Software\Classes\alderon-games\shell\open\command")
        except OSError:
            continue
        exe = _exe_from(cmd)
        if exe:
            return exe
    # 3) The default folder.
    default = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "alderon-games-launcher" / \
        "Alderon Games Launcher.exe"
    return default if default.exists() else None


def start_launcher() -> bool:
    """Open the Alderon Games Launcher (if it's already open, it just comes to the front)."""
    exe = find_launcher()
    if exe is None:
        log.info("Alderon Games Launcher not found; start Path of Titans yourself")
        return False
    # Its own log (Electron, libtorrent, update checks...) goes nowhere instead of into our window.
    try:
        subprocess.Popen([str(exe)], cwd=str(exe.parent), close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    except OSError as e:
        log.warning("Could not start Alderon Games Launcher (%s): %s", exe, e)
        return False
    return True


# ---------- is the game running? (process list only, no screen capture) ----------
class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_wchar * 260)]


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_k32.Process32FirstW.restype = wintypes.BOOL
_k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_k32.Process32NextW.restype = wintypes.BOOL
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CloseHandle.restype = wintypes.BOOL


def game_running() -> bool:
    snap = _k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snap in (None, wintypes.HANDLE(-1).value):
        return False
    try:
        e = _PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        ok = _k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.szExeFile.lower() in GAME_PROCESSES:
                return True
            ok = _k32.Process32NextW(snap, ctypes.byref(e))
        return False
    finally:
        _k32.CloseHandle(snap)


# ---------- the desktop shortcut ----------
def old_style_shortcut() -> Path | None:
    """The desktop shortcut, if it's the old kind (a minimised console running run.bat)."""
    lnk = desktop_dir() / SHORTCUT_NAME
    try:
        data = lnk.read_bytes()
    except OSError:
        return None
    for needle in ("cmd.exe", "run.bat"):
        if needle.encode("utf-16-le") in data.lower() or needle.encode() in data.lower():
            return lnk
    return None

def desktop_dir() -> Path:
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0:  # CSIDL_DESKTOPDIRECTORY
        return Path(buf.value)
    return Path.home() / "Desktop"


def shortcut_target(overlay_root: Path) -> Path:
    from .config import EXE_NAME, FROZEN
    if FROZEN:  # exe edition
        return overlay_root / EXE_NAME
    return overlay_root / ".venv" / "Scripts" / "pythonw.exe"


def _launch_args(extra: str = "") -> str:
    """The shortcut's arguments: the exe edition updates itself and needs none; the Python edition
    runs tools.launch (update check, then the overlay, no console window)."""
    from .config import FROZEN
    return extra if FROZEN else ("-m tools.launch " + extra).strip()


def _write_lnk(lnk: Path, overlay_root: Path, args: str, description: str, icon: Path | None) -> Path:
    """A shortcut that runs `pythonw.exe <args>` (or PoTQuestOverlay.exe <args>) in the overlay's
    folder (no console window)."""
    ps = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK); "
        "$s.TargetPath = $env:TARGET; "
        "$s.Arguments = $env:ARGS; "
        "$s.WorkingDirectory = $env:ROOT; "
        "$s.WindowStyle = 1; "
        "$s.Description = $env:DESC; "
        "if ($env:ICON) { $s.IconLocation = $env:ICON + ',0' }; "
        "$s.Save()"
    )
    lnk.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, LNK=str(lnk), TARGET=str(shortcut_target(overlay_root)), ROOT=str(overlay_root),
               ARGS=args, DESC=description, ICON=str(icon or ""))
    ps_exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    res = subprocess.run([str(ps_exe) if ps_exe.exists() else "powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                         env=env, capture_output=True, text=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=30)
    if res.returncode != 0:
        err = (res.stderr or res.stdout or f"exit code {res.returncode}").strip()
        if any(s in err.lower() for s in ("access is denied", "unauthorized", "permission")):
            err += "\n(Windows Controlled Folder Access may be blocking writes to Desktop.)"
        raise RuntimeError(err)
    _refresh_icons()
    return lnk


def _refresh_icons() -> None:
    """Tell Explorer icons changed, so a shortcut shows its new icon straight away."""
    try:
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED
    except (AttributeError, OSError):
        pass


def overlay_icon() -> Path | None:
    from .config import FROZEN
    if FROZEN:  # the icon is built into the exe
        return Path(sys.executable)
    from .appicon import ico_path
    p = ico_path()
    return p if p.exists() else None


def create_shortcut(overlay_root: Path) -> Path:
    """Desktop shortcut that opens the Alderon launcher and the overlay together, without a console
    window (tools.launch: update check, then the overlay). Uses the launcher's icon when found (it
    starts the game), the overlay's otherwise."""
    return _write_lnk(desktop_dir() / SHORTCUT_NAME, overlay_root, _launch_args("--with-game"),
                      "Opens the Alderon Games Launcher and the PoT overlay together",
                      find_launcher() or overlay_icon())


START_MENU_NAME = "PoT Quest Overlay.lnk"


def start_menu_dir() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def create_start_menu_shortcut(overlay_root: Path) -> Path:
    """Start menu entry that starts the overlay on its own (no console window), with its icon."""
    return _write_lnk(start_menu_dir() / START_MENU_NAME, overlay_root, _launch_args(),
                      "Path of Titans Quest Overlay: quest, food and water markers on your minimap", overlay_icon())
