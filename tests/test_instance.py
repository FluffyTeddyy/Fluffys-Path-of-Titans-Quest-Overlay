"""One overlay at a time (potoverlay.instance): a second start doesn't become a second overlay, it asks
the running one to open its control panel; the update check waits while one is running. Uses its own
mutex name, so a real running overlay doesn't matter.

    python -m tests.test_instance
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import time
from contextlib import redirect_stdout

from potoverlay import instance

failures = 0
NAME = f"Local\\PoTOverlayTest{os.getpid()}"


def check(name, cond, detail=""):
    global failures
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({detail})" if detail else ""))
    failures += not cond


def other_process(code: str) -> str:
    """Run a snippet in another Python process (a mutex is held per thread/process)."""
    out = subprocess.run([sys.executable, "-c", "from potoverlay import instance\n" + code],
                         capture_output=True, text=True, timeout=30)
    return (out.stdout + out.stderr).strip()


def test_guard() -> None:
    print("instance guard")
    check("nothing running at first", not instance.running(NAME))
    guard = instance.acquire(0, NAME)
    check("the first start becomes the overlay", guard is not None)
    check("running() sees it", instance.running(NAME))
    check("no panel request yet", not guard.show_requested())
    got = other_process(f"print(instance.acquire(0.2, {NAME!r}) is None, instance.ask_to_show({NAME!r}))")
    check("a second start (another process) doesn't become a second overlay", got.startswith("True"), got)
    check("... and asks the running one to open its panel", got.endswith("True"), got)
    check("the running one sees the request", guard.show_requested())
    check("once", not guard.show_requested())
    guard.release()
    check("released: nothing running", not instance.running(NAME))
    check("no one to ask then", not instance.ask_to_show(NAME))

    # A start right after the other one quits (restart after an update): waits instead of giving up.
    proc = subprocess.Popen([sys.executable, "-c", "from potoverlay import instance\nimport time\n"
                             f"g = instance.acquire(0, {NAME!r})\nprint('held', flush=True)\ntime.sleep(1.5)"],
                            stdout=subprocess.PIPE, text=True)
    check("the other process holds it", proc.stdout.readline().strip() == "held")
    t = time.monotonic()
    guard = instance.acquire(10, NAME)
    check("a start while the other one quits takes over when it's gone",
          guard is not None and time.monotonic() - t < 9, f"{time.monotonic() - t:.1f} s")
    proc.wait(10)
    if guard:
        guard.release()


def test_update_waits() -> None:
    print("update check while the overlay runs")
    from tools import self_update
    calls = []
    real_running, real_trim = instance.running, self_update.trim
    try:
        instance.running = lambda name=instance.NAME: True
        self_update.trim = lambda: calls.append("trim")
        argv, sys.argv = sys.argv, ["self_update"]
        out = io.StringIO()
        with redirect_stdout(out):
            code = self_update.main()
        sys.argv = argv
        check("doesn't update a running overlay", code == 0 and not calls and "already running" in out.getvalue(),
              out.getvalue().strip())
    finally:
        instance.running, self_update.trim = real_running, real_trim


def test_restart() -> None:
    print("Restart (About page)")
    from potoverlay import config as C
    cmd = C.start_command(instance.RESTART_FLAG, "--with-game")
    check("starts the launcher, so the update check runs",
          cmd[1:] == ["-m", "tools.launch", instance.RESTART_FLAG, "--with-game"], str(cmd))
    check("... without a console window", cmd[0].lower().endswith("pythonw.exe"), cmd[0])
    proc = subprocess.Popen([sys.executable, "-c", "from potoverlay import instance\nimport time\n"
                             f"g = instance.acquire(0, {NAME!r})\nprint('held', flush=True)\ntime.sleep(1.5)"],
                            stdout=subprocess.PIPE, text=True)
    check("the old overlay holds it", proc.stdout.readline().strip() == "held")
    check("a short wait gives up while it runs", not instance.wait_until_closed(0.3, NAME))
    t = time.monotonic()
    check("the new one waits until the old one has quit",
          instance.wait_until_closed(10, NAME) and time.monotonic() - t < 9, f"{time.monotonic() - t:.1f} s")
    proc.wait(10)


if __name__ == "__main__":
    test_guard()
    test_update_waits()
    test_restart()
    print("all ok" if not failures else f"{failures} FAILED")
    sys.exit(1 if failures else 0)
