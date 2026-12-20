"""Start the overlay without a console window: run.bat and the desktop shortcut run this.

    .venv\\Scripts\\pythonw.exe -m tools.launch [--with-game] [--updated] [--restarted]

--restarted (the control panel's Restart): first waits for the running overlay to quit.

1. Checks GitHub for a newer version of the overlay and installs it (tools.self_update), unless
   --updated says run.bat just did. Its messages go to data\\overlay.log, which the control panel's
   Log page shows.
2. Starts the overlay (pythonw: no console) and watches its first seconds: if it stops with an
   error, a message box says so and shows the end of the log, instead of nothing happening.

Runs before Qt is loaded, so an update can replace any file (Qt's included).
"""
from __future__ import annotations

import ctypes
import logging
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from potoverlay import applog, instance  # noqa: E402  (no Qt)

log = logging.getLogger("launcher")
WATCH_S = 10  # how long to watch the overlay start
OK_CODES = (0, 2)  # 2: the overlay explained the problem itself (e.g. no map images yet)


def windowless_python() -> str:
    """pythonw.exe next to the running Python (no console window); python.exe if there's none."""
    w = Path(sys.executable).with_name("pythonw.exe")
    return str(w) if w.exists() else sys.executable


def update() -> None:
    """The self-update check; its printed messages land in the log."""
    import contextlib
    from tools import self_update
    argv = sys.argv
    out = applog._Writer(logging.getLogger("update"), logging.INFO)
    try:
        sys.argv = [argv[0]]
        with contextlib.redirect_stdout(out):  # "up to date" / "Updated to ..." into the log
            self_update.main()
    except SystemExit:
        pass
    except Exception:
        log.exception("Update check failed; starting the current version")
    finally:
        out.flush()
        sys.argv = argv


def message_box(title: str, text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, title, 0x10 | 0x40000)  # error icon, on top


def main() -> int:
    applog.setup("launcher")
    args = sys.argv[1:]
    if instance.RESTART_FLAG in args:  # the control panel's Restart: the old overlay is quitting
        if not instance.wait_until_closed(instance.RESTART_WAIT_S):
            log.warning("The overlay didn't quit in time for the restart; starting anyway")
    if "--updated" in args:
        args = [a for a in args if a != "--updated"]
    else:
        update()
    crash_size = applog.crash_path().stat().st_size if applog.crash_path().exists() else 0
    cmd = [windowless_python(), "-m", "potoverlay", *args]
    log.info("Starting the overlay%s", " (with the game)" if "--with-game" in args else "")
    proc = subprocess.Popen(cmd, cwd=str(ROOT))
    end = time.monotonic() + WATCH_S
    while time.monotonic() < end:
        code = proc.poll()
        if code is not None:
            break
        time.sleep(0.25)
    else:
        return 0  # still running: started fine
    if code in OK_CODES:
        return 0
    lines = [l for l in applog.tail(40) if l.strip()][-12:]
    crashed = applog.crash_path().exists() and applog.crash_path().stat().st_size > crash_size
    log.error("The overlay stopped while starting (exit code %s)", code)
    message_box(
        "PoT Quest Overlay didn't start",
        "The overlay stopped while starting" + (" (it crashed)" if crashed else "") + ".\n\n"
        "Last lines of its log (data\\overlay.log):\n\n" + "\n".join(lines)[-1500:] +
        "\n\nRunning setup.bat again often fixes it. If not, please report it with this log on the "
        "project page (Issues).")
    return 1


if __name__ == "__main__":
    sys.exit(main())
