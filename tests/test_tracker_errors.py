"""The tracker thread survives an error in a frame: it hides the overlays, logs it and carries on
(it used to stop for good, leaving the last markers and fresh water frozen on screen and the
toggles doing nothing).

    python -m tests.test_tracker_errors

Nothing is shown on screen: the screen grabber is replaced by one that fails for the first second.
"""
from __future__ import annotations

import os
import sys
import time

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")

import numpy as np  # noqa: E402
from PySide6.QtCore import QCoreApplication, QTimer  # noqa: E402

import potoverlay.app as A  # noqa: E402
from potoverlay import config as C  # noqa: E402
from potoverlay.quests import QuestDB  # noqa: E402

T0: float | None = None
FAIL_FOR_S = 1.0


class FailingGrabber:
    def __init__(self, monitor_index: int = 1):
        self.monitor = {"left": 0, "top": 0, "width": 1920, "height": 1200}

    def grab_many(self, regions):
        return [self.grab(r) for r in regions]

    def grab(self, region=None):
        global T0
        if T0 is None:
            T0 = time.perf_counter()
        if time.perf_counter() - T0 < FAIL_FOR_S:
            raise RuntimeError("simulated capture failure")
        w, h = (1920, 1200) if region is None else (int(region["w"]), int(region["h"]))
        return np.zeros((h, w, 3), np.uint8)

    def close(self):
        pass


def main() -> int:
    A.ScreenGrabber = FailingGrabber  # (map screen mode off: nothing is learned or written to data/)
    cfg = C.load_config()
    C.apply_layout(cfg, 1920, 1200)
    cfg.update(only_when_game_focused=False, active_map="riparia", auto_detect_map=False,
               map_screen_mode=False, tracking_fps=10, show_all_quests=False, fresh_water=False)
    db = QuestDB.load(C.quest_file("riparia"), "riparia")

    app = QCoreApplication(sys.argv)
    tr = A.TrackerWorker(cfg, db)
    log = []  # (t, kind, state)
    tr.state_ready.connect(lambda s: log.append((0.0 if T0 is None else time.perf_counter() - T0, "minimap", s)))
    tr.view_ready.connect(lambda s: log.append((0.0 if T0 is None else time.perf_counter() - T0, "view", s)))

    def toggle_water():  # after the errors: switching fresh water on must still reach the tracker
        cfg["fresh_water"] = True
        tr.reload_layers()

    QTimer.singleShot(int((FAIL_FOR_S + 0.8) * 1000), toggle_water)
    QTimer.singleShot(int((FAIL_FOR_S + 2.8) * 1000), app.quit)
    tr.start()
    app.exec()
    alive = tr.isRunning()
    tr.stop()
    tr.wait(5000)

    failures = 0

    def check(name, cond, detail=""):
        nonlocal failures
        print(("  ok   " if cond else "  FAIL ") + name + (f"  ({detail})" if detail else ""))
        failures += not cond

    check("tracker still running after the errors", alive)
    early = [(k, s) for t, k, s in log if t < FAIL_FOR_S]
    last = {k: s for k, s in early}  # the last state of each overlay while frames fail
    check("overlays hidden while frames fail", set(last) == {"minimap", "view"}
          and not any(s.visible for s in last.values()), f"{len(early)} states")
    late = [s for t, k, s in log if k == "minimap" and t > FAIL_FOR_S + 0.2]
    check("frames handled again afterwards", any(s.visible for s in late), f"{len(late)} states")
    check("fresh water toggle picked up", not tr._layers_dirty and getattr(tr, "_fresh", None) is not None)
    print("\nALL PASSED" if failures == 0 else f"\n{failures} FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
