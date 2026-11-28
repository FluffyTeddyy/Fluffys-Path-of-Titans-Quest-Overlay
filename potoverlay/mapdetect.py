"""Track the minimap on the selected map, and switch maps automatically when it's clearly another one."""
from __future__ import annotations

import logging
import math
from typing import Callable

import numpy as np

from .locator import Fix, MapLocator

log = logging.getLogger(__name__)


class MultiMapTracker:
    """Wraps one MapLocator per map.

    Every frame the selected map is tried. Once it has failed for `search_after_s`, one other map is
    also tried per frame (round robin). A switch needs `confirm` matches in a row on that map, each
    with at least `min_switch_inliers` agreeing features, so a menu or loading screen can't trigger it.
    Maps tried during a search are unloaded again once the active one has tracked fine for
    `unload_after_s` (each loaded map holds ~150 MB; it loads again in under half a second if needed).
    """

    def __init__(
        self,
        map_names: list[str],
        active: str,
        make_locator: Callable[[str], MapLocator],
        auto: bool = True,
        search_after_s: float = 1.5,
        confirm: int = 3,
        min_switch_inliers: int = 25,
        unload_after_s: float = 60.0,
        locators: dict | None = None,
    ):
        self.names = list(map_names)
        self.active = active if active in self.names else (self.names[0] if self.names else "")
        self.make_locator = make_locator
        self.auto = auto
        self.search_after_s = search_after_s
        self.confirm = confirm
        self.min_switch_inliers = min_switch_inliers
        self.errors: dict[str, str] = {}
        # Loaded maps. May be handed over from the previous tracker (tray toggles restart it), so
        # they aren't loaded again; one whose picture was replaced since (data update) is dropped.
        self._locators: dict[str, MapLocator] = locators if locators is not None else {}
        for n, loc in list(self._locators.items()):
            try:
                st = loc.map_path.stat()
                fresh = (st.st_size, st.st_mtime_ns) == getattr(loc, "source_stamp", None)
            except OSError:
                fresh = False
            if fresh:
                loc.reset()
            else:
                del self._locators[n]
        self._last_ok: float | None = None
        self._rr = 0
        self._streak_map: str | None = None
        self._streak = 0
        self.searching: str | None = None  # map being tried right now, for the status text
        self.unload_after_s = unload_after_s
        self._calm_since: float | None = None  # tracking the active map without searching since

    def locator(self, name: str) -> MapLocator | None:
        if name not in self._locators and name not in self.errors:
            try:
                self._locators[name] = self.make_locator(name)
            except Exception as e:  # missing/corrupt map image
                log.exception("Could not load map %s", name)
                self.errors[name] = str(e)
        return self._locators.get(name)

    def _unload_others(self) -> None:
        dropped = [n for n in self._locators if n != self.active]
        for n in dropped:
            del self._locators[n]
        if dropped:
            log.info("Unloaded maps not in use: %s", ", ".join(dropped))

    def set_active(self, name: str) -> None:
        if name != self.active:
            self.active = name
            self._last_ok = None
            self._streak_map, self._streak = None, 0
            loc = self._locators.get(name)
            if loc:
                loc.reset()

    def step(self, img: np.ndarray, mask: np.ndarray | None, upscale: float, now: float
             ) -> tuple[str, MapLocator | None, Fix | None, bool]:
        """Returns (active map, its locator, fix or None, whether the map just changed)."""
        loc = self.locator(self.active) if self.active else None
        fix = loc.locate(img, mask, upscale) if loc else None
        if fix is not None:
            self._last_ok = now
            self._streak_map, self._streak = None, 0
            self.searching = None
            if self._calm_since is None:
                self._calm_since = now
            elif len(self._locators) > 1 and now - self._calm_since >= self.unload_after_s:
                self._unload_others()
            return self.active, loc, fix, False

        lost_for = math.inf if self._last_ok is None else now - self._last_ok
        others = [n for n in self.names if n != self.active and n not in self.errors]
        if not (self.auto and others and lost_for >= self.search_after_s):
            self.searching = None
            return self.active, loc, None, False

        cand = self._streak_map or others[self._rr % len(others)]
        self.searching = cand
        self._calm_since = None
        cl = self.locator(cand)
        cf = cl.locate(img, mask, upscale) if cl else None
        if cf is not None and cf.inliers >= self.min_switch_inliers:
            self._streak = self._streak + 1 if self._streak_map == cand else 1
            self._streak_map = cand
            if self._streak >= self.confirm:
                log.info("Minimap matches %s (%d inliers); switching from %s", cand, cf.inliers, self.active)
                if loc:
                    loc.reset()
                self.active = cand
                self._last_ok = now
                self._streak_map, self._streak = None, 0
                self.searching = None
                return cand, cl, cf, True
        else:
            if cl:
                cl.reset()
            self._streak_map, self._streak = None, 0
            self._rr += 1
        return self.active, loc, None, False
