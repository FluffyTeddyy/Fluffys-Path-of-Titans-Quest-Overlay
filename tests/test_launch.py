"""Starting without a console: the launcher (tools/launch.py), the log it shares with the overlay,
the desktop shortcut, and run.bat. Nothing real is started: processes and message boxes are faked.

    python -m tests.test_launch
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")

from potoverlay import config as C  # noqa: E402

failures = 0
ROOT = Path(__file__).resolve().parent.parent

# run.bat as every installed copy up to v1.1.11 has it, up to and including its update step. An
# update rewrites run.bat while the old one is still running, and Windows carries on reading a
# running .bat from the same byte position: so these lines must never change.
RUN_BAT_PREFIX = (
    '@echo off\n'
    'rem Starts the overlay. It lives in the system tray (bottom-right); right-click the icon for options.\n'
    'rem On the first run it sets everything up automatically.\n'
    'cd /d "%~dp0"\n'
    'set "NEEDSETUP="\n'
    'if not exist ".venv\\Scripts\\python.exe" set "NEEDSETUP=1"\n'
    'for %%M in (riparia gondwa panjura) do if not exist "data\\maps\\%%M.webp" set "NEEDSETUP=1"\n'
    'if defined NEEDSETUP (\n'
    '    echo First run: setting things up...\n'
    '    call setup.bat --quiet\n'
    '    if errorlevel 1 exit /b 1\n'
    ')\n'
    'rem Newer version of the overlay on GitHub? Installs it first (quick; skipped when offline).\n'
    '".venv\\Scripts\\python.exe" -m tools.self_update\n'
)


def check(name, cond, detail=""):
    global failures
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({detail})" if detail else ""))
    failures += not cond


class FakeProc:
    def __init__(self, code_after: list):
        self.codes = list(code_after)  # poll() results in turn; the last one repeats

    def poll(self):
        return self.codes.pop(0) if len(self.codes) > 1 else self.codes[0]


def test_launcher() -> None:
    print("launcher")
    from potoverlay import applog
    from tools import launch, self_update
    C.DATA_DIR = Path(tempfile.mkdtemp(prefix="potoverlay_launch_"))
    applog.setup("test")
    launch.WATCH_S = 1.5
    real_popen = subprocess.Popen
    calls = {"update": 0, "boxes": [], "cmd": None}

    def fake_update_main():
        calls["update"] += 1
        print("Overlay 9.9.9 is up to date.")
        return 0
    self_update.main = fake_update_main
    launch.message_box = lambda title, text: calls["boxes"].append((title, text))

    def run(argv, proc):
        def popen(cmd, cwd=None):
            calls["cmd"] = cmd
            return proc
        launch.subprocess.Popen = popen
        sys.argv = ["launch"] + argv
        return launch.main()

    code = run([], FakeProc([None]))
    check("update check runs first", calls["update"] == 1)
    for h in logging.getLogger().handlers:
        h.flush()
    check("its messages go to the log", any("Overlay 9.9.9 is up to date." in l for l in applog.tail()),
          str(applog.tail()[-3:]))
    check("overlay started without a console (pythonw)", Path(calls["cmd"][0]).name.lower() == "pythonw.exe"
          and calls["cmd"][1:] == ["-m", "potoverlay"], str(calls["cmd"]))
    check("still running after the first seconds: no message", code == 0 and not calls["boxes"])

    run(["--updated", "--with-game"], FakeProc([None]))
    check("--updated (run.bat already checked): no second check", calls["update"] == 1)
    check("--with-game passed on, --updated not", calls["cmd"][3:] == ["--with-game"], str(calls["cmd"]))

    # The control panel's Restart: wait for the old overlay to quit before updating over it.
    order = []
    real_wait = launch.instance.wait_until_closed
    launch.instance.wait_until_closed = lambda s: order.append(f"wait {s:.0f}") or True
    self_update.main = lambda: order.append("update") or 0
    try:
        run([launch.instance.RESTART_FLAG, "--with-game"], FakeProc([None]))
    finally:
        launch.instance.wait_until_closed = real_wait
        self_update.main = fake_update_main
    check("--restarted: waits for the old overlay, then the update check", order == ["wait 30", "update"], str(order))
    check("... and the overlay gets the flag (it waits too)",
          calls["cmd"][3:] == [launch.instance.RESTART_FLAG, "--with-game"], str(calls["cmd"]))

    logging.getLogger("potoverlay").error("Traceback: something broke while starting")
    code = run(["--updated"], FakeProc([None, 1]))
    check("overlay stops with an error: a message says so", code == 1 and len(calls["boxes"]) == 1)
    check("...with the end of the log", "something broke while starting" in calls["boxes"][-1][1],
          calls["boxes"][-1][1][:200] if calls["boxes"] else "")

    n = len(calls["boxes"])
    run(["--updated"], FakeProc([None, 2]))
    check("problem the overlay explained itself (code 2): no second message", len(calls["boxes"]) == n)
    launch.subprocess.Popen = real_popen


def test_log_errors_dont_loop() -> None:
    """Without a console, stderr is the log: a handler that fails reports it on stderr, which must
    not be logged again (it would fail again, endlessly)."""
    print("a failing log handler")
    from potoverlay import applog
    calls = {"n": 0}

    def failing(cls):
        class Broken(cls):
            def emit(self, record):
                calls["n"] += 1
                try:
                    raise PermissionError("the log file is locked")
                except PermissionError:
                    self.handleError(record)
        return Broken

    logger = logging.getLogger("test.broken")
    logger.propagate = False
    real = (sys.stdout, sys.stderr, logging.raiseExceptions)
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_logerr_"))
    handler = failing(logging.handlers.RotatingFileHandler)(tmp / "x.log", delay=True)
    logger.addHandler(handler)
    try:
        sys.stderr = None  # as under pythonw
        applog._std_streams_to_log("test.broken")
        logger.error("a line")
        check("log file can't be written: its failure report isn't logged again", calls["n"] == 1,
              f"{calls['n']} attempts")
        logger.error("next line")
        check("...and later lines are still tried", calls["n"] == 2, f"{calls['n']} attempts")
    except RecursionError:
        check("no endless loop", False, "RecursionError")
    finally:
        sys.stdout, sys.stderr, logging.raiseExceptions = real
        logger.removeHandler(handler)


def test_shortcut() -> None:
    print("desktop shortcut")
    from potoverlay import gamelaunch
    desk = Path(tempfile.mkdtemp(prefix="potoverlay_desk_"))
    gamelaunch.desktop_dir = lambda: desk
    lnk = desk / gamelaunch.SHORTCUT_NAME
    check("no shortcut: nothing to update", gamelaunch.old_style_shortcut() is None)
    lnk.write_bytes(b"L\x00\x00\x00" + "C:\\Windows\\System32\\cmd.exe".encode("utf-16-le") + b"\x00" * 8 +
                    '/c ""C:\\x\\run.bat" --with-game"'.encode("utf-16-le"))
    check("old shortcut (console running run.bat) is recognised", gamelaunch.old_style_shortcut() == lnk)
    gamelaunch.create_shortcut(ROOT)
    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK); "
          "$s.TargetPath + '|' + $s.Arguments + '|' + $s.WorkingDirectory")
    got = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                         text=True, env=dict(os.environ, LNK=str(lnk)), timeout=30).stdout.strip().split("|")
    check("new shortcut starts the launcher with no console", len(got) == 3
          and got[0].lower().endswith("\\.venv\\scripts\\pythonw.exe") and got[1] == "-m tools.launch --with-game"
          and Path(got[2]) == ROOT, str(got))
    check("...and isn't taken for an old one", gamelaunch.old_style_shortcut() is None)

    start = Path(tempfile.mkdtemp(prefix="potoverlay_start_"))
    gamelaunch.start_menu_dir = lambda: start
    lnk2 = gamelaunch.create_start_menu_shortcut(ROOT)
    ps2 = ps + " + '|' + $s.IconLocation"
    got = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps2], capture_output=True,
                         text=True, env=dict(os.environ, LNK=str(lnk2)), timeout=30).stdout.strip().split("|")
    check("Start menu shortcut: the overlay on its own, no console, with its icon", len(got) == 4
          and got[0].lower().endswith("\\.venv\\scripts\\pythonw.exe") and got[1] == "-m tools.launch"
          and got[3].lower().endswith("potoverlay\\assets\\icon.ico,0"), str(got))


def test_icon_file() -> None:
    print("icon file")
    import struct
    from potoverlay import appicon
    data = appicon.ICO_PATH.read_bytes()
    n = struct.unpack_from("<HHH", data, 0)[2]
    sizes = sorted((struct.unpack_from("<B", data, 6 + 16 * i)[0] or 256) for i in range(n))
    check("shipped icon.ico has every size", sizes == sorted(appicon.SIZES), str(sizes))
    check("...and is the current drawing", data == appicon.ico_bytes())
    from tools import make_release
    check("goes into the release zip", appicon.ICO_PATH in make_release.files())


def test_run_bat() -> None:
    print("run.bat")
    text = (ROOT / "run.bat").read_bytes().decode("ascii")
    check("first lines exactly as installed copies have them", text.startswith(RUN_BAT_PREFIX))
    check("then starts the overlay windowless and closes",
          'start "" ".venv\\Scripts\\pythonw.exe" -m tools.launch --updated %*' in text[len(RUN_BAT_PREFIX):]
          and "pause" not in text[len(RUN_BAT_PREFIX):])


if __name__ == "__main__":
    test_launcher()
    test_log_errors_dont_loop()
    test_shortcut()
    test_icon_file()
    test_run_bat()
    print("\nALL PASSED" if failures == 0 else f"\n{failures} FAILED")
    sys.exit(1 if failures else 0)
