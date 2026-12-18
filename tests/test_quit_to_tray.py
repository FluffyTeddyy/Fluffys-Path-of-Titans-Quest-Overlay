"""Control panel "Quit to tray": off (the default), closing the panel quits the overlay; on, it only hides it.

    python -m tests.test_quit_to_tray

Uses a temporary config.json, so yours isn't touched.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")

from PySide6.QtWidgets import QApplication  # noqa: E402

from potoverlay import config as C  # noqa: E402

failures = 0


def check(name, cond, detail=""):
    global failures
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({detail})" if detail else ""))
    failures += not cond


def close_and_wait(app) -> bool:
    """Click the panel's X (as far as the panel can tell) and run events for a moment. True if the app quit."""
    asked = []
    app.quit = lambda: asked.append(True)  # the real one would end the test (and runs only inside exec())
    try:
        app.panel.closed_by_user()
        end = time.monotonic() + 0.4
        while time.monotonic() < end:
            QApplication.processEvents()
            time.sleep(0.02)
    finally:
        del app.quit
    return bool(asked)


def main() -> int:
    check("off by default", C.DEFAULTS.get("quit_to_tray") is False)
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_quit_tray_"))
    shutil.copy(C.CONFIG_PATH, tmp / "config.json")
    C.CONFIG_PATH = tmp / "config.json"
    cfg = json.loads(C.CONFIG_PATH.read_text(encoding="utf-8"))
    cfg.pop("quit_to_tray", None)
    # No panel opening by itself 0.3 s after start: it would reopen the panel this test just closed.
    cfg.update(toggle_hotkey="", refresh_hotkey="", check_for_data_updates=False, open_panel_at_start=False,
               panel_seen=True)
    C.CONFIG_PATH.write_text(json.dumps(cfg), encoding="utf-8")

    qapp = QApplication(sys.argv)
    qapp.setQuitOnLastWindowClosed(False)
    from potoverlay.app import App
    app = App(qapp)
    try:
        app.open_panel("Settings")
        row = app.panel.row_quit_tray
        check("Settings shows Quit to tray, off", not row.toggle.isChecked())

        row.toggle.toggle()  # what a click on the row does
        disk = json.loads(C.CONFIG_PATH.read_text(encoding="utf-8"))
        check("turning it on saves it", disk.get("quit_to_tray") is True)
        quit_ = close_and_wait(app)
        check("on: closing the panel hides it", not app.panel.isVisible())
        check("on: the overlay keeps running", not quit_)

        row.toggle.toggle()
        check("turning it off saves it", json.loads(C.CONFIG_PATH.read_text(encoding="utf-8"))["quit_to_tray"] is False)
        app.open_panel()
        check("panel opens again", app.panel.isVisible())
        quit_ = close_and_wait(app)
        check("off: closing the panel quits the overlay", quit_)
    finally:
        app.shutdown()
    print("\nALL PASSED" if failures == 0 else f"\n{failures} FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
