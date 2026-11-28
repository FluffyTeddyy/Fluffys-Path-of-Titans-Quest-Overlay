"""Screen capture with mss. Create one ScreenGrabber per thread (mss isn't thread-safe)."""
from __future__ import annotations

import mss
import numpy as np


def list_monitors() -> list[dict]:
    with mss.mss() as sct:
        return [dict(m) for m in sct.monitors]


class ScreenGrabber:
    def __init__(self, monitor_index: int = 1):
        self.sct = mss.mss()
        mons = self.sct.monitors  # [0] = all monitors combined, [1..] = each monitor
        idx = monitor_index if 1 <= monitor_index < len(mons) else 1
        self.monitor = dict(mons[idx])

    def grab(self, region: dict | None = None) -> np.ndarray:
        """Return a BGR image of the whole monitor or of a region relative to it."""
        m = self.monitor
        if region is None:
            box = {"left": m["left"], "top": m["top"], "width": m["width"], "height": m["height"]}
        else:
            box = {
                "left": m["left"] + int(region["x"]),
                "top": m["top"] + int(region["y"]),
                "width": int(region["w"]),
                "height": int(region["h"]),
            }
        shot = self.sct.grab(box)
        return np.ascontiguousarray(np.asarray(shot)[:, :, :3])

    def grab_many(self, regions: list[dict]) -> list[np.ndarray]:
        """BGR images of several regions (relative to the monitor) from ONE capture of the box
        around them. Each capture waits for the screen's next refresh (~17 ms at 60 Hz) whatever its
        size, so one capture of a bigger box is faster than two small ones."""
        if len(regions) == 1:
            return [self.grab(regions[0])]
        x0 = min(int(r["x"]) for r in regions)
        y0 = min(int(r["y"]) for r in regions)
        x1 = max(int(r["x"]) + int(r["w"]) for r in regions)
        y1 = max(int(r["y"]) + int(r["h"]) for r in regions)
        m = self.monitor
        shot = np.asarray(self.sct.grab({"left": m["left"] + x0, "top": m["top"] + y0,
                                         "width": x1 - x0, "height": y1 - y0}))
        return [np.ascontiguousarray(shot[int(r["y"]) - y0:int(r["y"]) - y0 + int(r["h"]),
                                          int(r["x"]) - x0:int(r["x"]) - x0 + int(r["w"]), :3])
                for r in regions]

    def close(self) -> None:
        self.sct.close()
