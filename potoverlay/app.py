"""Main app: background workers for tracking and OCR, the overlay, and a tray menu."""
from __future__ import annotations

import json
import logging
import math
import os
import re
import sys
import threading
import time
from collections import deque
from dataclasses import replace

import cv2
import numpy as np
import shiboken6

# One Qt pixel = one physical screen pixel, so overlay coordinates match mss captures.
os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")

from PySide6.QtCore import QProcess, Qt, QThread, QTimer, QUrl, Signal  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QAction, QDesktopServices,
)
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon  # noqa: E402

from . import config as C  # noqa: E402
from . import fishbuffs, freshwater, gamelaunch  # noqa: E402
from . import applog, appicon, instance, underwater  # noqa: E402
from .appicon import make_icon  # noqa: E402
from .capture import ScreenGrabber  # noqa: E402
from .locator import Fix, MapLocator, StillMinimap, build_minimap_mask  # noqa: E402
from .mapdetect import MultiMapTracker  # noqa: E402
from .mapview import MapScreenDetector, MapWindowProbe, layout_view_layer, layout_view_markers, shift_view  # noqa: E402
from .layers import (HOARD_LISTS, hoard_layer, hoard_type,  # noqa: E402
                     NEST_KINDS, Layer, layer_legend, load_layers, nest_layers, place_layers, spawn_index)
from .markers import Marker, OverlayState, assign_colors, item_color, layout_layer, layout_markers  # noqa: E402
from .overlay import MapScreenOverlay, Overlay  # noqa: E402
from .panel import ControlPanel  # noqa: E402
from .party import DEFAULT_RELAY_URL, PartyWorker, make_room_code, normalize_code, room_id  # noqa: E402
from .quests import NEST_KEY, ActiveQuestTracker, Quest, QuestDB, is_hoard_key, objective_id  # noqa: E402
from .questlog import QuestLog  # noqa: E402
from .updates import UpdateChecker  # noqa: E402
from .winutil import GlobalHotkey, game_in_view, game_is_focused, region_points  # noqa: E402

try:  # extras kept on this PC only: git-ignored, never in a release, nothing happens without it
    from . import local_extras  # noqa: E402
except ImportError:
    local_extras = None

log = logging.getLogger("potoverlay")


def load_db(map_name: str) -> QuestDB:
    try:
        return QuestDB.load(C.quest_file(map_name), map_name)
    except Exception as e:
        log.error("Could not read quest file for %s: %s", map_name, e)
        return QuestDB(map_name)


STILL_REUSE_S = 0.5  # standing still: reuse a minimap match for at most this long
MAP_PATCH = 200  # px: the patch of the in-game map that tells whether it was panned or zoomed
MAP_STILL_PERIOD_S = 1 / 30  # in-game map open and still: how often to check it's still open
MAP_REANCHOR_S = 2.5  # max time between SIFT anchor frames during a continuous map drag
MAP_VIEW_SMOOTH = 0.78  # 0..1, high = snappy with a tiny bit of smoothing (~0.28-frame lag at 60 Hz)


def _center_patch(viewport, mon: dict) -> dict:
    """A MAP_PATCH square in the middle of the map window, inside the screen."""
    x0, y0, x1, y1 = viewport
    cx = (max(0.0, x0) + min(float(mon["width"]), x1)) / 2
    cy = (max(0.0, y0) + min(float(mon["height"]), y1)) / 2
    x = int(min(max(0, cx - MAP_PATCH / 2), mon["width"] - MAP_PATCH))
    y = int(min(max(0, cy - MAP_PATCH / 2), mon["height"] - MAP_PATCH))
    return {"x": x, "y": y, "w": MAP_PATCH, "h": MAP_PATCH}


def _sleep_until(t_end: float, stop_flag) -> None:
    while not stop_flag() and time.perf_counter() < t_end:
        time.sleep(min(0.05, max(0.0, t_end - time.perf_counter())))


class TrackerWorker(QThread):
    """Captures the minimap, finds it on the full map, and lays out markers."""

    state_ready = Signal(object)         # minimap overlay
    view_ready = Signal(object)          # in-game map screen overlay
    map_screen = Signal(bool)            # in-game map opened / closed
    map_detected = Signal(str, object)   # map name, its QuestDB

    def __init__(self, cfg: dict, db: QuestDB):
        super().__init__()
        self.cfg = cfg
        self.db = db
        self.active: list = []  # (candidate quest keys, title shown in game) per objective
        self._layers: list = []  # always-on map layers (fish spawns...), loaded per map in run()
        # The Hoard event in the quest list, if any: (label, item names read), e.g. ("Hoard: Gemstones",
        # {...}); its layer (every spawn of its items on this map) is built when needed, then cached.
        self._hoard: tuple | None = None
        self._hoard_cache: tuple = (None, None)  # (key, layer)
        # Every spawn on the map by kind: active quests' items near you are shown wherever they are.
        self._spawns: dict = {}
        self._near_radius = 400.0  # map px the minimap shows around you (updated every frame)
        self._underwater = None  # spawns too deep to reach without diving, for this map
        self._layers_map = ""
        self.position: dict | None = None  # latest player position (unsmoothed), for extras
        self.show_all = bool(cfg["show_all_quests"])
        self.locators: dict | None = None  # maps loaded by the previous tracker (App hands them over)
        self.maps_locked = False  # the previous tracker had found the map (no automatic search)
        self.maps: MultiMapTracker | None = None
        self._stop = False
        self._lock = threading.Lock()
        self._map_name = cfg["active_map"]
        self._map_dirty = False
        self._map_search = False  # F9: look on the other maps too
        self._layers_dirty = False  # food or fresh water switched: load them again
        self._party_members: list = []  # PartyMember list from PartyWorker

    def set_party_members(self, members: list) -> None:
        with self._lock:
            self._party_members = list(members)

    def _party_minimap_markers(self, locator: MapLocator, fix: Fix, map_name: str,
                               w: int, h: int, shape: str, r: float) -> list[Marker]:
        with self._lock:
            members = list(self._party_members)
        if not members or not map_name:
            return []
        cx, cy = w / 2.0, h / 2.0
        radius = min(w, h) / 2.0 - r - 2.0
        out: list[Marker] = []
        for m in members:
            if m.map != map_name or m.x is None or m.y is None:
                continue
            pt = locator.full_to_minimap(fix, [[m.x, m.y]])[0]
            x, y = float(pt[0]), float(pt[1])
            dx, dy = x - cx, y - cy
            inside = (math.hypot(dx, dy) <= radius) if shape == "circle" else (r <= x <= w - r and r <= y <= h - r)
            if inside:
                out.append(Marker(x, y, m.color, m.name, True, style="player"))
            else:
                ang = math.atan2(dy, dx)
                if shape == "circle":
                    ex, ey = cx + math.cos(ang) * radius, cy + math.sin(ang) * radius
                else:
                    ex = min(max(x, r), w - r)
                    ey = min(max(y, r), h - r)
                out.append(Marker(ex, ey, m.color, m.name, False, angle=ang, style="player"))
        return out

    def _party_view_markers(self, view, locator: MapLocator, map_name: str,
                            screen_w: int, screen_h: int) -> list[Marker]:
        with self._lock:
            members = list(self._party_members)
        if not members or not map_name:
            return []
        vx0, vy0, vx1, vy1 = view.viewport
        x0, y0 = max(vx0, 4.0), max(vy0, 4.0)
        x1, y1 = min(vx1, screen_w - 4.0), min(vy1, screen_h - 4.0)
        out: list[Marker] = []
        for m in members:
            if m.map != map_name or m.x is None or m.y is None:
                continue
            pt = locator.full_to_minimap(view.fix, [[m.x, m.y]])[0]
            x, y = float(pt[0]), float(pt[1])
            if x0 <= x <= x1 and y0 <= y <= y1:
                out.append(Marker(x, y, m.color, m.name, True, style="player"))
        return out

    def reload_layers(self) -> None:
        """Food or fresh water switched in the control panel: load them again (no restart)."""
        with self._lock:
            self._layers_dirty = True

    def request_map_search(self) -> None:
        """F9: look for the minimap on the other maps for a while (if it doesn't match this one)."""
        with self._lock:
            self._map_search = True

    def stop(self) -> None:
        self._stop = True

    def set_map(self, name: str, db: QuestDB) -> None:
        with self._lock:
            self._map_name, self.db, self._map_dirty = name, db, True

    def set_active(self, active: list) -> None:
        """(candidate quest keys, title, objective) triples, pairs, or plain candidate sets."""
        self.active = list(active)
        hoard = next((it for it in self.active if isinstance(it, tuple) and len(it) > 2 and is_hoard_key(it[2])), None)
        # (Hoard entries carry the item names read from the HUD where quests carry candidates.)
        self._hoard = (hoard[1], frozenset(hoard[0])) if hoard else None
        # "Finish Nest Construction" in the quest list: show the nest materials (as nesting mode).
        self._nest_quest = any(isinstance(it, tuple) and len(it) > 2 and it[2] == NEST_KEY for it in self.active)

    def _leave_map_screen(self) -> None:
        self.view_ready.emit(OverlayState(False))
        self.map_screen.emit(False)

    def _mlog(self, text: str) -> None:
        """"map_timing_log": true in config.json: what the in-game map detection does, frame by frame,
        with clock times (data/map_timing.log), to see how fast markers follow opening/closing."""
        if not self.cfg.get("map_timing_log"):
            return
        import datetime
        try:
            with open(C.DATA_DIR / "map_timing.log", "a", encoding="utf-8") as f:
                f.write(f"{datetime.datetime.now():%H:%M:%S.%f}"[:-3] + "  " + text + "\n")
        except OSError:
            pass

    def _load_layers(self, map_name: str) -> None:
        self._layers = load_layers(map_name, list(self.cfg.get("layers") or []))
        self._places = place_layers(map_name, bool(self.cfg.get("points_of_interest")), bool(self.cfg.get("lookouts")))
        self._spawns = spawn_index(map_name)
        self._underwater = underwater.load(map_name)
        self._layers_map = map_name
        self._fresh = None
        if self.cfg.get("fresh_water"):
            try:  # baked data: data/freshwater/<map>.json
                self._fresh = freshwater.load(map_name)
            except Exception:
                log.exception("Could not work out fresh water for %s", map_name)

    def _shown_layers(self) -> list:
        """Food layers, places (points of interest, lookouts), nest materials (nesting mode), plus every
        item of the Hoard event (Gemstones, Beachcomber...) in the quest list."""
        base = self._layers + getattr(self, "_places", [])
        if self.cfg.get("nesting_mode") or getattr(self, "_nest_quest", False):
            if getattr(self, "_nest_cache", (None, None))[0] != self._layers_map:
                self._nest_cache = (self._layers_map, nest_layers(self._layers_map))
            # a material also switched on under Food is drawn once, as a nest material
            base = [l for l in base if l.kind.id not in NEST_KINDS] + self._nest_cache[1]
        hoard = getattr(self, "_hoard", None)
        if not hoard:
            return base
        label, items = hoard
        # Known Hoard types have a fixed list: a new item misread doesn't need a rebuild.
        uw = getattr(self, "_underwater", None) if self.cfg.get("hide_underwater") else None
        key = (self._layers_map, label, None if hoard_type(label) in HOARD_LISTS else items, uw is not None)
        if self._hoard_cache[0] != key:
            layer = hoard_layer(self._layers_map, label, items)
            if layer is not None and uw is not None and len(uw):  # can't dive: not the deep ones
                layer = Layer(layer.kind, layer.points[~uw.mask(layer.points)])
            self._hoard_cache = (key, layer)
        layer = self._hoard_cache[1]
        return base + ([layer] if layer is not None else [])

    def _near(self, player, everywhere: bool = False):
        """For pick_labeled: every spawn of the given kinds within minimap reach of the player
        (`everywhere`: on the whole map)."""
        spawns, r = self._spawns, (math.inf if everywhere else self._near_radius)
        px, py = float(player[0]), float(player[1])

        def near(kinds) -> list:
            out = []
            for k in kinds:
                p = spawns.get(k)
                if p is not None and len(p):
                    sel = p[np.hypot(p[:, 0] - px, p[:, 1] - py) <= r]
                    out += [(float(x), float(y)) for x, y in sel]
            return out
        return near

    def _dry(self, shown: list) -> list:
        """Quest markers without the spawns too deep to reach, if your dinosaur can't dive (tray)."""
        uw = getattr(self, "_underwater", None)
        if not self.cfg.get("hide_underwater") or not uw:
            return shown
        return [(replace(q, points=uw.dry(q.points)), name) for q, name in shown]

    def _zones(self, to_screen, x0: float, y0: float, x1: float, y1: float) -> list:
        fresh = getattr(self, "_fresh", None)
        return fresh.project(to_screen, x0, y0, x1, y1) if fresh else []

    def _legend(self, colors: dict, map_name: str = "") -> list:
        if not self.cfg["show_legend"]:
            return []
        water = [(freshwater.LABEL, freshwater.COLOR, "zone")] if getattr(self, "_fresh", None) else []
        party = []
        if map_name:
            with self._lock:
                party = sorted(
                    ((m.name, m.color, "player") for m in self._party_members
                     if m.map == map_name and m.x is not None and m.y is not None),
                    key=lambda it: it[0].lower(),
                )
        return sorted(colors.items()) + party + layer_legend(self._shown_layers()) + water

    def _emit_view(self, view, locator: MapLocator, db: QuestDB, index: dict, player, mon: dict,
                   moving: bool = False) -> None:
        """Markers for the in-game map screen, in screen pixels."""
        if player is None:  # never saw the minimap: use the middle of the visible map instead
            player = locator.work_to_full(view.fix.apply([[mon["width"] / 2, mon["height"] / 2]]))[0]
        if self.show_all:
            shown = [(q, q.name) for q in db.quests if q.points or q.targets]
        else:
            everywhere = bool(self.cfg.get("map_all_item_spawns"))
            shown = pick_labeled(self.active, index, player, self._near(player, everywhere))
        shown = self._dry(shown)
        colors = {} if self.show_all else assign_colors([name for _, name in shown], item_colors(shown))
        items = [(name, colors.get(name) or q.color or self.cfg["default_marker_color"], q.points, q.targets)
                 for q, name in shown]
        markers = layout_view_markers(view, locator, items, mon["width"], mon["height"])
        for layer in self._shown_layers():  # food, places, Hoard items
            k = layer.kind
            markers += layout_view_layer(view, locator, layer.points, mon["width"], mon["height"],
                                         k.label, k.color, k.style, names=layer.names)
        markers += self._party_view_markers(view, locator, db.map_name, mon["width"], mon["height"])
        legend = self._legend(colors, db.map_name)
        vx0, vy0 = max(0.0, view.viewport[0]), max(0.0, view.viewport[1])
        vx1, vy1 = min(float(mon["width"]), view.viewport[2]), min(float(mon["height"]), view.viewport[3])
        zones = self._zones(lambda pts: locator.full_to_minimap(view.fix, pts), vx0, vy0, vx1, vy1)
        self.view_ready.emit(OverlayState(True, True, markers, "", legend, (vx0 + 10, vy0 + 10),
                                          zones=zones, clip=(vx0, vy0, vx1, vy1), map_moving=moving))

    def _make_locator(self, name: str) -> MapLocator:
        path = C.map_image_path(name)
        if path is None:
            raise FileNotFoundError(f"no map image '{name}' in data/maps")
        self.state_ready.emit(OverlayState(True, False, [], f"loading map {name}..."))
        return MapLocator(path, self.cfg["map_work_max_dim"], C.CACHE_DIR, self.cfg["min_inliers"])

    def run(self) -> None:
        cfg = self.cfg
        mm = cfg["minimap"]
        w, h, shape = int(mm["w"]), int(mm["h"]), mm.get("shape", "circle")
        grab = ScreenGrabber(cfg["monitor"])
        try:
            self._run_loop(grab, cfg, mm, w, h, shape)
        finally:
            grab.close()

    def _run_loop(self, grab, cfg: dict, mm: dict, w: int, h: int, shape: str) -> None:
        if hasattr(grab, "enable_fast"):
            grab.enable_fast()
        mask = build_minimap_mask(w, h, shape, cfg["center_mask"], cfg["edge_mask"])
        period = 1.0 / max(1.0, float(cfg["tracking_fps"]))
        maps = MultiMapTracker(
            C.list_maps(), self._map_name, self._make_locator,
            auto=bool(cfg["auto_detect_map"]), search_after_s=float(cfg["map_search_after_s"]),
            locators=self.locators, locked=self.maps_locked,
        )
        self.maps = maps
        smooth: np.ndarray | None = None
        last_ok = 0.0
        db = self.db
        index = db.by_key()
        self._load_layers(maps.active or self._map_name)
        mon = grab.monitor
        # minimap_upscale is a first guess tuned for 1080p; the minimap grows with the screen.
        mm_upscale = float(cfg["minimap_upscale"]) * 1080.0 / min(mon["width"], mon["height"])
        detector = MapScreenDetector(
            mon["width"], mon["height"], (int(mm["x"]), int(mm["y"]), w, h),
            scale=float(cfg["map_screen_scale"]), min_inliers=int(cfg["map_screen_min_inliers"]),
            max_features=int(cfg["map_screen_features"]),
        )
        probe = MapWindowProbe(C.DATA_DIR / f"map_probe_{mon['width']}x{mon['height']}.png")
        probe_learned = False  # learned (or confirmed) during this map-screen session
        view_frames = 0
        on_map_screen = False
        view_misses = 0
        last_player = None  # full-map position from the minimap, for picking quest versions
        inlier_hist: deque[int] = deque(maxlen=30)  # recent minimap match strength
        last_probe = 0.0
        # Standing still: the minimap doesn't change, so the last match is reused for a moment
        # instead of matching again (a full match still runs at least every STILL_REUSE_S).
        still = StillMinimap(mask)
        last_fix: tuple[str, Fix, float] | None = None  # (map, fix, when matched)
        # Same for the in-game map window: a patch in its middle tells whether it was panned.
        map_still = StillMinimap(np.full((MAP_PATCH, MAP_PATCH), 255, np.uint8))
        last_view = None  # (view, when found, patch region)
        last_anchor_t = 0.0  # when SIFT last anchored the in-game map view
        last_move_t = 0.0  # when the map last actually moved (for rest re-anchor)
        prev_vel: tuple[float, float] | None = None  # previous frame's pan velocity (screen px/s)
        lead_xy = (0.0, 0.0)  # smoothly ramped 1-frame vblank lead in screen px
        view_smooth: np.ndarray | None = None  # gently smoothed display transform (never mutates tracker)
        errors = 0  # frames that failed (logged, then tracking carries on)

        def clear_view_state() -> None:
            nonlocal last_view, prev_vel, view_smooth, lead_xy, last_move_t
            last_view = prev_vel = view_smooth = None
            lead_xy = (0.0, 0.0)
            last_move_t = 0.0

        def exit_map_screen() -> None:
            nonlocal on_map_screen
            on_map_screen = False
            detector.reset_viewport()
            clear_view_state()
            self._leave_map_screen()

        while not self._stop:
            try:
                t0 = time.perf_counter()
                with self._lock:
                    map_switched = self._map_dirty
                    if map_switched:  # map picked by hand in the tray menu
                        maps.set_active(self._map_name)
                        last_fix = None
                        last_player = None
                        inlier_hist.clear()
                        still.reset()
                        map_still.reset()
                        self.set_active([])
                        db, index, smooth = self.db, self.db.by_key(), None
                        self._load_layers(maps.active or self._map_name)
                        self._map_dirty = False
                    if getattr(self, "_map_search", False):
                        maps.request_search(time.perf_counter())
                        self._map_search = False
                    if self._layers_dirty:
                        self._load_layers(maps.active or self._map_name)
                        self._layers_dirty = False
                if map_switched and on_map_screen:
                    exit_map_screen()

                if not game_shown(cfg, mon, mm):
                    self.state_ready.emit(OverlayState(False))
                    if on_map_screen:
                        exit_map_screen()
                    _sleep_until(t0 + 0.3, lambda: self._stop)
                    continue

                # ---- In-game map screen open: follow its pan/zoom until it closes ----
                if on_map_screen:
                    locator = maps.locator(maps.active)
                    view = None
                    tracked = False
                    moved_from_still = False
                    use_dxgi = getattr(grab, "dxgi_active", False)
                    # The map sitting still (not panned or zoomed): only look at the title bar (is it
                    # still open?) and a patch in the middle of the map (did it move?), in one small
                    # capture. With DXGI, wait_ms=25 sleeps in the kernel and wakes on the exact
                    # frame movement starts.
                    if (probe_learned and last_view is not None and detector.track_steps == 0
                            and time.perf_counter() - last_view[1] < STILL_REUSE_S):
                        if use_dxgi:
                            strip_img, patch = grab.grab_many([probe.region, last_view[2]], wait_ms=25)
                        else:
                            strip_img, patch = grab.grab_many([probe.region, last_view[2]])
                        s = probe.score_image(strip_img)
                        if s is not None and s < probe.CLOSED:
                            view_misses = 99  # the window's title bar is gone: closed
                        elif map_still.same(patch):
                            if self.position is not None and self.position.get("map") == maps.active:
                                self.position = {**self.position, "time": time.monotonic()}
                            if not use_dxgi:
                                _sleep_until(t0 + MAP_STILL_PERIOD_S, lambda: self._stop)
                            continue
                        else:
                            # Movement just started: DXGI already latched this new frame into its
                            # GPU copy, so the viewport read right below has the fresh pixels even
                            # though AcquireNextFrame(0) will return WAIT_TIMEOUT.
                            moved_from_still = True
                            last_anchor_t = time.perf_counter()
                    cap_img = None
                    cap_off = (0, 0)
                    if view_misses < 99:
                        vp_region = detector.viewport_region() if probe_learned else None
                        wait_ms = 20 if (use_dxgi and detector.track_steps > 0) else 0
                        if vp_region is not None:
                            if wait_ms:
                                strip_img, cap_img = grab.grab_many([probe.region, vp_region], wait_ms=wait_ms)
                            else:
                                strip_img, cap_img = grab.grab_many([probe.region, vp_region])
                            cap_off = (vp_region["x"], vp_region["y"])
                        else:
                            cap_img = grab.grab()  # full screen until title bar is learned
                            strip_img = probe.crop(cap_img) if probe_learned else None
                        t_cap = time.perf_counter()
                        fresh = moved_from_still or getattr(grab, "last_fresh", True)
                        s = probe.score_image(strip_img) if probe_learned else None
                        if s is not None and s < probe.CLOSED:
                            view_misses = 99  # the window's title bar is gone: closed, no need to wait
                        elif locator:
                            # If DXGI waited 20 ms with no new game present while fast-tracking, or
                            # the map has had zero real motion for 120 ms, the drag has paused: run
                            # one SIFT re-anchor so resting markers snap cleanly.
                            if fresh and (detector.track_steps == 0 or t_cap - last_anchor_t < MAP_REANCHOR_S):
                                if detector.track_steps == 0:
                                    last_anchor_t = t_cap
                                view = detector.track(locator, cap_img, cap_off)
                                tracked = view is not None
                            moved = tracked and detector.last_motion_px >= 0.4
                            if moved:
                                prev_move_t = last_move_t
                                last_move_t = t_cap
                            else:
                                prev_move_t = last_move_t
                            # Single repeated game frame (< 30 ms since last motion): skip so lead
                            # stays steady. Once still for >= 30 ms, let the loop emit with lead
                            # decaying smoothly to (0, 0) so markers settle right onto the resting
                            # map before the 120 ms SIFT re-anchor (zero jump on stop).
                            if tracked and not moved:
                                if t_cap - last_move_t < 0.030:
                                    continue
                                if t_cap - last_move_t < 0.060 and lead_xy == (0.0, 0.0):
                                    continue
                            sift_moved = False
                            need_anchor = (view is None or not fresh
                                           or (tracked and detector.track_steps > 1
                                               and t_cap - last_move_t >= 0.12))
                            if need_anchor:
                                anchored = detector.detect(locator, cap_img, cap_off)
                                if anchored is not None:
                                    if last_view is not None:
                                        vx0, vy0, vx1, vy1 = anchored.viewport
                                        c_pt = [[(vx0 + vx1) / 2.0, (vy0 + vy1) / 2.0]]
                                        p_old = last_view[0].fix.apply_inverse(anchored.fix.apply(c_pt))[0]
                                        shift_px = math.hypot(float(p_old[0]) - c_pt[0][0], float(p_old[1]) - c_pt[0][1])
                                        sc_ratio = anchored.fix.scale / max(last_view[0].fix.scale, 1e-6)
                                        if shift_px >= 0.4 or abs(sc_ratio - 1.0) >= 0.005:
                                            sift_moved = True
                                            last_move_t = t_cap
                                    view = anchored
                                    tracked = False
                                    prev_vel = None
                                    lead_xy = (0.0, 0.0)
                                    last_anchor_t = time.perf_counter()
                        mode = ("tracked" if tracked else
                                ("SIFT" + (f" ({detector.track_reason})" if detector.track_reason else "")
                                 if view is not None else "map NOT found"))
                        self._mlog(f"map open (dxgi={int(use_dxgi)} fresh={int(fresh)} step={detector.track_steps} "
                                   f"mot={detector.last_motion_px:.1f}): cap {(t_cap - t0) * 1000:.0f} ms, "
                                   + f"{mode}, total {(time.perf_counter() - t0) * 1000:.0f} ms")
                    else:
                        self._mlog(f"map still: title bar {s:.2f}, closed")
                    if view is not None:
                        if self.position is not None and self.position.get("map") == maps.active:
                            self.position = {**self.position, "time": time.monotonic()}
                        view_misses = 0
                        view_frames += 1
                        # Compute pan velocity in screen px/s (handles games running 35-55 FPS on a
                        # 60 Hz screen cleanly), then smoothly ramp ~15 ms of lead to cancel DWM
                        # vblank + paint latency without ever mutating the tracker's anchor.
                        target_lead = (0.0, 0.0)
                        if tracked and moved and abs(detector.last_scale_step - 1.0) < 0.005:
                            px, py = detector.last_pan_px
                            dt_m = max(0.012, min(0.06, t_cap - prev_move_t)) if prev_move_t > 0 else 0.017
                            vx, vy = px / dt_m, py / dt_m
                            vm = math.hypot(vx, vy)
                            if prev_vel is not None and vm >= 100.0:
                                vm0 = math.hypot(prev_vel[0], prev_vel[1])
                                if vm0 >= 100.0:
                                    cos = (vx * prev_vel[0] + vy * prev_vel[1]) / (vm * vm0)
                                    ratio = vm / vm0
                                    if cos > 0.85 and 0.4 <= ratio <= 2.5:
                                        # 15 ms lead (blended with previous velocity for smoothness)
                                        target_lead = (0.0075 * (vx + prev_vel[0]), 0.0075 * (vy + prev_vel[1]))
                            prev_vel = (vx, vy) if vm >= 80.0 else None
                        else:
                            prev_vel = None
                        lead_xy = (0.45 * lead_xy[0] + 0.55 * target_lead[0],
                                   0.45 * lead_xy[1] + 0.55 * target_lead[1])
                        if math.hypot(*lead_xy) < 0.4:
                            lead_xy = (0.0, 0.0)
                        emit_v = shift_view(view, locator, lead_xy[0], lead_xy[1]) if lead_xy != (0.0, 0.0) else view
                        vx0, vy0, vx1, vy1 = emit_v.viewport
                        view_smooth = _blend_view(view_smooth, emit_v.fix.M, MAP_VIEW_SMOOTH,
                                                  (vx0 + vx1) / 2.0, (vy0 + vy1) / 2.0,
                                                  max(vx1 - vx0, vy1 - vy0))
                        if view_smooth is not emit_v.fix.M:
                            sfix = Fix(view_smooth, emit_v.fix.inliers, emit_v.fix.matches)
                            ww, wh = locator.work_size
                            emit_v = type(emit_v)(sfix, sfix.apply_inverse([[0, 0], [ww, 0], [ww, wh], [0, wh]]),
                                                  emit_v.viewport)
                        moving = ((tracked and moved) or sift_moved
                                  or (last_move_t > 0.0 and t_cap - last_move_t < 0.060))
                        self._emit_view(emit_v, locator, db, index, last_player, mon, moving=moving)
                        patch_r = _center_patch(view.viewport, mon)
                        px, py = patch_r["x"] - cap_off[0], patch_r["y"] - cap_off[1]
                        if (cap_img is not None and px >= 0 and py >= 0
                                and px + patch_r["w"] <= cap_img.shape[1]
                                and py + patch_r["h"] <= cap_img.shape[0]):
                            map_still.remember(cap_img[py:py + patch_r["h"], px:px + patch_r["w"]])
                        last_view = (view, time.perf_counter(), patch_r)
                        if not probe_learned and view_frames >= 3 and cap_img is not None and cap_off == (0, 0):
                            probe_learned = probe.learn(cap_img, view.viewport)
                    else:
                        clear_view_state()
                        view_misses += 1
                        # Hide straight away so stale markers never hang around; give the matcher one
                        # more try before leaving map mode (a single frame can fail mid-zoom).
                        self.view_ready.emit(OverlayState(False))
                        self._mlog("markers hidden")
                        if view_misses >= 2:  # map closed
                            self._mlog("left map mode (" + ("title bar gone" if view_misses >= 99 else "no match twice")
                                       + "), minimap markers back")
                            inlier_hist.clear()
                            last_probe = time.perf_counter()
                            exit_map_screen()
                            if locator:
                                locator.reset()
                    if not (tracked and getattr(grab, "dxgi_active", False)):
                        busy = time.perf_counter() - t0
                        base_fps = max(1.0, float(cfg["map_screen_fps"]))
                        fps = min(120.0, max(base_fps * 6.0, 60.0)) if tracked else base_fps
                        _sleep_until(t0 + max(1.0 / fps, busy), lambda: self._stop)
                    continue
                if maps.locator(maps.active) is None and not maps.auto:
                    err = maps.errors.get(maps.active, "no map selected")
                    self.state_ready.emit(OverlayState(True, False, [], err))
                    _sleep_until(t0 + 0.5, lambda: self._stop)
                    continue

                # The minimap and the map window's title-bar strip in one capture (each capture waits
                # for a screen refresh, so two would cost twice the time).
                if cfg["map_screen_mode"] and probe.ready:
                    img, strip = grab.grab_many([mm, probe.region])
                else:
                    img, strip = grab.grab(mm), None
                now = time.perf_counter()
                s = probe.score_image(strip) if cfg["map_screen_mode"] else None
                title_bar = s is not None and s >= probe.OPEN and maps.locator(maps.active) is not None
                reused = (not title_bar and last_fix is not None and last_fix[0] == maps.active
                          and now - last_fix[2] < STILL_REUSE_S and still.same(img))
                if title_bar:
                    # The map window is opening: take the minimap's markers off right away (finding the
                    # map in the window takes ~170 ms more) and don't match the minimap this frame.
                    self.state_ready.emit(OverlayState(False))
                    self._mlog(f"title bar seen ({s:.2f}): minimap markers off")
                    name, locator, fix, switched = maps.active, maps.locator(maps.active), None, False
                elif reused:
                    name, locator, fix, switched = maps.active, maps.locator(maps.active), last_fix[1], False
                else:
                    name, locator, fix, switched = maps.step(img, mask, mm_upscale, now)
                    if fix is not None:
                        still.remember(img)
                        last_fix = (name, fix, now)
                    else:
                        last_fix = None
                if switched:
                    db = load_db(name)
                    index, smooth = db.by_key(), None
                    last_player = None
                    inlier_hist.clear()
                    still.reset()
                    self.set_active([])
                    self._load_layers(name)
                    with self._lock:
                        self._map_name, self.db = name, db
                    self.map_detected.emit(name, db)
                if fix is not None:
                    smooth = _blend(smooth, fix.M, float(cfg["smoothing"]), w, h)
                    last_ok = now
                    # Where the player is (minimap centre), unsmoothed.
                    self.position = {"map": name, "player": locator.work_to_full(fix.apply([[w / 2.0, h / 2.0]]))[0],
                                     "time": time.monotonic(), "minimap": img,
                                     "map_px_per_minimap_px": float(fix.scale) / locator.work_scale}
                elif smooth is not None and now - last_ok > cfg["lost_after_s"]:
                    smooth = None
                    if locator:
                        locator.reset()

                if title_bar:
                    pass  # map window opening: the minimap markers stay off
                elif smooth is not None:
                    f = Fix(smooth, 0, 0)
                    player = locator.work_to_full(f.apply([[w / 2.0, h / 2.0]]))[0]
                    last_player = player
                    # Map pixels from the minimap's centre to its corner: quest items that close are shown.
                    self._near_radius = 0.5 * math.hypot(w, h) * f.scale / locator.work_scale
                    if self.show_all:
                        shown = [(q, q.name) for q in db.quests if q.points or q.targets]
                    else:
                        shown = pick_labeled(self.active, index, player, self._near(player))
                    shown = self._dry(shown)
                    colors = {} if self.show_all else assign_colors([name for _, name in shown], item_colors(shown))
                    items = [
                        (name, colors.get(name) or q.color or cfg["default_marker_color"],
                         locator.full_to_minimap(f, q.points), locator.full_to_minimap(f, q.targets))
                        for q, name in shown
                    ]
                    arrows = cfg["show_offscreen_arrows"] and not self.show_all
                    markers = layout_markers(items, w, h, shape, cfg["marker_radius"], arrows)
                    for layer in self._shown_layers():  # food, places, Hoard items
                        k = layer.kind
                        markers += layout_layer(locator.full_to_minimap(f, layer.points), w, h, shape,
                                                cfg["marker_radius"] + 1, k.label, k.color, k.style, layer.names)
                    markers += self._party_minimap_markers(locator, f, name, w, h, shape, cfg["marker_radius"])
                    if self.show_all:
                        status = "showing all quests"
                    else:
                        n = len({it[1] for it in self.active if isinstance(it, tuple)} or {nm for _, nm in shown})
                        status = f"{n} active quest" + ("" if n == 1 else "s")
                    zones = self._zones(lambda pts: locator.full_to_minimap(f, pts), 0, 0, w, h)
                    self.state_ready.emit(OverlayState(True, True, markers, status, self._legend(colors, name), zones=zones))
                else:
                    if maps.searching:
                        status = f"searching... (trying {C.map_display_name(maps.searching)})"
                    elif maps.auto and maps.locked:
                        key = cfg.get("refresh_hotkey") or "tray: Refresh"
                        status = f"minimap not found ({key}: check other maps)"
                    else:
                        status = "searching map..."
                    self.state_ready.emit(OverlayState(True, False, [], status))

                # Has the in-game map been opened? It's a window, and half the minimap still shows beside
                # it, so the minimap may keep matching (just with far fewer features). The full check
                # (~70 ms) runs when:
                #  - the remembered strip of the map window's title bar is on screen (instant, ~1 ms),
                #  - its match suddenly got much weaker than usual,
                #  - the minimap has been lost for a moment (menus, loading: at most every 0.5 s, or 3 s
                #    once the title bar is known, as that catches the map straight away),
                #  - and every map_screen_probe_s anyway until the title bar is known; every 5 s after
                #    (in case the game's UI changed and the strip no longer matches).
                if fix is not None and not reused:
                    inlier_hist.append(fix.inliers)
                weak = (fix is not None and len(inlier_hist) >= 10
                        and fix.inliers < 0.5 * float(np.median(inlier_hist)))
                since = now - last_probe
                lost = (fix is None and now - last_ok >= cfg["map_screen_after_s"]
                        and since >= (3.0 if probe.ready else 0.5))
                due = since >= (max(5.0, float(cfg["map_screen_probe_s"])) if probe.ready
                                else float(cfg["map_screen_probe_s"]))
                if (cfg["map_screen_mode"] and (title_bar or lost or weak or due)
                        and maps.locator(maps.active) is not None):
                    last_probe = now
                    view = detector.detect(maps.locator(maps.active), grab.grab())
                    why = ("title bar" if title_bar else "weak minimap" if weak else "minimap lost" if lost
                           else "regular check")
                    self._mlog(f"map check ({why}, title bar " + ("not learned" if s is None else f"{s:.2f}")
                               + "): " + ("FOUND, map markers on" if view is not None else "no map")
                               + f", took {(time.perf_counter() - now) * 1000:.0f} ms")
                    if view is not None:
                        on_map_screen, view_misses, smooth = True, 0, None
                        last_fix = None
                        clear_view_state()
                        last_anchor_t = time.perf_counter()
                        view_frames = 1
                        # Found via the title bar: it's confirmed. Found another way: (re)learn it.
                        probe_learned = title_bar
                        self.state_ready.emit(OverlayState(False))  # hide the minimap overlay
                        self.map_screen.emit(True)
                        self._emit_view(view, maps.locator(maps.active), db, index, last_player, mon)
                busy = time.perf_counter() - t0
                # While lost (menus, loading screens), searching is costly: keep it to ~50% of one core.
                _sleep_until(t0 + max(period, busy * 2 if fix is None else 0), lambda: self._stop)
            except Exception:
                # Never let one bad frame end tracking: a dead tracker leaves the last markers frozen
                # on screen (and the toggles stop working) until the overlay is restarted.
                errors += 1
                if errors <= 3 or errors % 100 == 0:
                    log.exception("Tracking failed (%d time%s); carrying on", errors, "" if errors == 1 else "s")
                self.state_ready.emit(OverlayState(False))
                if on_map_screen:
                    on_map_screen = False
                    detector.reset_viewport()
                    self.map_screen.emit(False)
                self.view_ready.emit(OverlayState(False))
                smooth = last_fix = None
                clear_view_state()
                _sleep_until(time.perf_counter() + 1.0, lambda: self._stop)


def _distance(pts: list, player) -> float:
    if not pts:
        return math.inf
    a = np.asarray(pts, np.float64)
    return float(np.min(np.hypot(a[:, 0] - float(player[0]), a[:, 1] - float(player[1]))))


def _item_name(q: Quest, key: str | None) -> str | None:
    """The item a collect/deliver objective is about, as the catalog writes it ("Collect 15 Death
    Cap" -> "Death Cap"); None for other objectives (waystones, places to find)."""
    if not key or not key.startswith(("collect:", "deliver:")):
        return None
    for o in q.objectives:
        if objective_id(o) == key:
            m = re.match(r"^\s*(?:collect|deliver)\s+\d+\s+(.+?)\s*$", o, re.I)
            if m:
                return m[1]
    return key.split(":", 1)[1].title()


def pick_labeled(active: list, index: dict[str, Quest], player, nearby=None) -> list[tuple[Quest, str]]:
    """For each active objective (candidate quests, title shown in game, objective id), the
    nearest catalog version and the name to show. Only the items of objectives listed on the HUD
    get markers: a finished objective leaves the list, and its markers go with it. Item objectives
    are named after their item ("Death Cap", "Chanterelle Mushroom"), so two items of one quest get
    their own colour and legend line; other quests show their title.
    `nearby(kinds)`: spawns of those kinds close to the player, added whatever POI they're in."""
    picked: dict[tuple[str, str], tuple[Quest, str, set]] = {}
    for item in active:
        if isinstance(item, tuple):
            group, label, key = (tuple(item) + (None,))[:3]
        else:
            group, label, key = item, None, None
        if is_hoard_key(key) or key == NEST_KEY:  # Hoard event, nest quest: shown as layers of their items
            continue
        cands = [index[k] for k in group if k in index]
        if not cands:
            continue
        # Nearest by where this objective's own items are (not the whole quest's).
        q = min(cands, key=lambda c: _distance(c.points_for({key}) + list(c.targets)
                                               + ([c.center] if c.center else []), player))
        name = _item_name(q, key) or label or q.name
        entry = picked.setdefault((name, q.key), (q, name, set()))  # same item twice: once
        if key:
            entry[2].add(key)
    out, ringed = [], set()
    for q, name, ids in picked.values():
        # Places to go (drop-off, waystone) belong to the quest: draw them once, not per item.
        targets = q.targets if q.key not in ringed else []
        ringed.add(q.key)
        pts = q.points_for(ids)
        extra = nearby(q.kinds_for(ids)) if nearby else []
        if extra and pts:  # the quest's own spawns are among them: add each spawn once
            a, e = np.asarray(pts, np.float64), np.asarray(extra, np.float64)
            dup = (np.abs(e[:, None, :] - a[None, :, :]).max(2) < 1.0).any(1)
            pts = pts + [p for p, d in zip(extra, dup) if not d]
        elif extra:
            pts = list(extra)
        kinds = {o: k for o, k in q.objective_kinds.items() if objective_id(o) in ids} or q.objective_kinds
        out.append((replace(q, points=pts, targets=targets, objective_kinds=kinds), name))
    return out


def item_colors(shown: list[tuple[Quest, str]]) -> dict[str, str]:
    """Entries named after an item ("Death Cap"), or quests with one item: that item's own colour."""
    out = {}
    for q, name in shown:
        kinds = q.kinds_for(())
        if kinds and (name != q.name or len(q.objective_kinds) == 1):
            color = item_color(kinds[0])
            if color:
                out[name] = color
    return out


def pick_nearest(groups: list[frozenset[str]], index: dict[str, Quest], player) -> list[Quest]:
    """The same quest exists at many POIs; for each active quest use the version closest to the player."""
    out: dict[str, Quest] = {}
    px, py = float(player[0]), float(player[1])

    def dist(q: Quest) -> float:
        pts = q.all_points() + ([q.center] if q.center else [])
        if not pts:
            return math.inf
        a = np.asarray(pts, np.float64)
        return float(np.min(np.hypot(a[:, 0] - px, a[:, 1] - py)))

    for g in groups:
        cands = [index[k] for k in g if k in index]
        if cands:
            best = min(cands, key=dist)
            # Two entries for one quest at one POI (e.g. "Deliver 1 Bones" and "Deliver 3 Bones")
            # would draw the same markers twice.
            out[f"{best.name}|{best.poi}"] = best
    return list(out.values())


def _blend_view(prev: np.ndarray | None, new: np.ndarray, alpha: float,
                vcx: float, vcy: float, span: float) -> np.ndarray:
    """Gentle smoothing for the non-rotating in-game map transform around the viewport centre;
    snaps immediately on big jumps."""
    if prev is None or alpha >= 1.0:
        return new
    c_scr = np.array([vcx, vcy], np.float64)
    pc = prev[:, :2] @ c_scr + prev[:, 2]
    nc = new[:, :2] @ c_scr + new[:, 2]
    ps, ns = float(prev[0, 0]), float(new[0, 0])
    if ps <= 1e-6 or ns <= 1e-6 or not (0.5 < ns / ps < 2.0):
        return new
    if np.linalg.norm(nc - pc) > 0.35 * max(span, 200.0) * ns:
        return new
    c = pc + alpha * (nc - pc)
    s = ps + alpha * (ns - ps)
    return np.array([[s, 0.0, c[0] - s * vcx], [0.0, s, c[1] - s * vcy]], np.float64)


def _blend(prev: np.ndarray | None, new: np.ndarray, alpha: float, w: int, h: int) -> np.ndarray:
    """Smooth the minimap transform around the minimap centre; snap on big jumps (respawn, teleport)."""
    if prev is None or alpha >= 1.0:
        return new
    c_local = np.array([w / 2.0, h / 2.0])

    def params(M):
        c = M[:, :2] @ c_local + M[:, 2]
        return c, math.hypot(M[0, 0], M[1, 0]), math.atan2(M[1, 0], M[0, 0])

    pc, ps, pa = params(prev)
    nc, ns, na = params(new)
    if np.linalg.norm(nc - pc) > 0.5 * max(w, h) * ns:
        return new
    da = (na - pa + math.pi) % (2 * math.pi) - math.pi
    c = pc + alpha * (nc - pc)
    s = ps + alpha * (ns - ps)
    a = pa + alpha * da
    R = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]]) * s
    return np.hstack([R, (c - R @ c_local).reshape(2, 1)])


class QuestWorker(QThread):
    """Reads the quest panel with OCR and reports which quests are active."""

    active_changed = Signal(object, object)  # set[str], list[str] raw lines
    refreshed = Signal(int)  # manual refresh done: number of quests found (-1: map open, can't read)
    failed = Signal(str)

    def __init__(self, cfg: dict, db: QuestDB):
        super().__init__()
        self.cfg = cfg
        self.tracker = ActiveQuestTracker(db, cfg["quest_match_threshold"], cfg["quest_miss_tolerance"])
        self._lock = threading.Lock()
        self._pending_db: QuestDB | None = None
        self._stop = False
        # Set while the in-game map is open: the quest list isn't on screen then, and whatever is
        # in its place must not make quests look finished.
        self.paused = False
        self._refresh = False
        self.qlog = QuestLog(C.DATA_DIR / "quest_log.txt")

    def stop(self) -> None:
        self._stop = True

    def request_refresh(self) -> None:
        """Re-read the quest list now, thoroughly (F9)."""
        self._refresh = True

    def _quest_names(self) -> list[str]:
        return sorted({name for _, name in self.tracker.labeled})

    def _do_refresh(self, ocr, grab, region, upscale) -> None:
        if self.paused:
            self.refreshed.emit(-1)
            return
        captures: list[list[list[str]]] = []
        for i in range(3):  # a few moments apart: pop-ups and flickers come and go
            if i:
                time.sleep(0.15)
            captures.append(ocr.read_lines_all_ways(grab.grab(region), upscale))
        self.tracker.refresh(captures)
        self.qlog.write("refresh (F9) found", self._quest_names(), [c[0] for c in captures])
        if self.tracker.dropped:
            self.qlog.write("refresh (F9) removed", sorted(set(self.tracker.dropped)), [])
        best = max((r for c in captures for r in c), key=len)
        self.qlog.saw(best)
        self.active_changed.emit(self.tracker.labeled_objectives, best)
        self.refreshed.emit(len(self._quest_names()))

    def set_db(self, db: QuestDB) -> None:
        with self._lock:
            self._pending_db = db

    def run(self) -> None:
        from .ocr import WindowsOcr

        cfg = self.cfg
        try:
            ocr = WindowsOcr(cfg["ocr_language"])
        except Exception as e:
            self.failed.emit(f"OCR unavailable: {e}")
            return
        grab = None
        try:
            grab = ScreenGrabber(cfg["monitor"])
            region = cfg["quest_panel"]
            upscale = C.ocr_upscale_for(cfg, grab.monitor["width"], grab.monitor["height"])
            while not self._stop:
                t0 = time.perf_counter()
                with self._lock:
                    if self._pending_db is not None:
                        self.tracker.set_db(self._pending_db)
                        self._pending_db = None
                if self._refresh:
                    self._refresh = False
                    try:
                        self._do_refresh(ocr, grab, region, upscale)
                    except Exception:
                        log.exception("Quest refresh failed")
                elif not self.paused and game_shown(cfg, grab.monitor, region):
                    try:
                        lines = ocr.read_lines(grab.grab(region), upscale)
                        self.tracker.update(lines)
                        self.qlog.saw(lines)
                        if self.tracker.dropped:
                            self.qlog.write("dropped (not seen in the last reads)", sorted(set(self.tracker.dropped)))
                        if self.tracker.added:
                            self.qlog.write("added", sorted(set(self.tracker.added)), [lines])
                        self.active_changed.emit(self.tracker.labeled_objectives, lines)
                    except Exception:
                        log.exception("OCR read failed")
                _sleep_until(t0 + float(cfg["ocr_interval_s"]), lambda: self._stop or self._refresh)
        finally:
            if grab is not None:
                grab.close()
            ocr.close()


def game_shown(cfg: dict, monitor: dict, region: dict) -> bool:
    """Whether to show markers / read the screen: the game is in front, or (stay_when_game_visible)
    it's still the window you see over the whole region, e.g. after a click on another screen."""
    if not cfg["only_when_game_focused"]:
        return True
    if cfg.get("stay_when_game_visible", True):
        return game_in_view(cfg["game_window_titles"], region_points(monitor, region))
    return game_is_focused(cfg["game_window_titles"])


class App:
    GAME_CHECK_MS = 3000         # with_game: how often the process list is checked
    GIVE_UP_WAITING_S = 30 * 60  # with_game: quit if the game never starts

    def __init__(self, qapp: QApplication, with_game: bool = False, guard: instance.Guard | None = None):
        self.qapp = qapp
        self.with_game = with_game
        self.guard = guard  # held while running: a second start opens our control panel instead
        # with_game: True until Path of Titans is running; no screen capture meanwhile.
        self.waiting_for_game = with_game and not gamelaunch.game_running()
        self._game_misses = 0
        self._wait_started = time.monotonic()
        grab = ScreenGrabber(C.load_config()["monitor"])
        self.monitor = grab.monitor
        grab.close()
        self.cfg = self._load_cfg()
        self.cfg["active_map"] = self._resolve_active_map(self.cfg.get("active_map", ""))
        self.last_lines: list[str] = []
        self.active: list[frozenset[str]] = []
        self.db = QuestDB(self.cfg["active_map"])
        self.tracker: TrackerWorker | None = None
        self.quests: QuestWorker | None = None
        self.party: PartyWorker | None = None
        self.party_code = ""
        self.party_status = "Not in a party"
        self.party_members: list = []
        self.proc: QProcess | None = None

        self.overlay = Overlay(self.cfg, self.monitor)
        self.map_overlay = MapScreenOverlay(self.cfg, self.monitor)
        self.map_overlay.winId()  # create the native window now, so the first show has no stall
        self._apply_fish_buffs()

        self.tray = QSystemTrayIcon(make_icon())
        self.tray.setToolTip("PoT Quest Overlay (click for the control panel)")
        self.tray.activated.connect(self._on_tray_activated)
        self.extras = local_extras.Extras(self) if local_extras else None
        self.panel: ControlPanel | None = None
        self.map_screen_open = False
        self._shutting_down = False
        self._stragglers: list = []  # old workers still finishing after a restart
        self.data_update: str = ""   # Potservers' newer quest data date, if any
        self._update_proc: QProcess | None = None
        self._update_progress = ""
        self._update_last_line = ""
        self._update_before: set = set()
        self._build_menu()
        self.tray.show()

        self.hotkey = None
        self.refresh_hotkey = None
        self._register_hotkeys()

        if self.waiting_for_game:
            self.tray.setToolTip("PoT Quest Overlay - waiting for Path of Titans (click Play in the launcher)")
            if gamelaunch.start_launcher():
                self.tray.showMessage("PoT Quest Overlay", "Opening the Alderon Games Launcher. Click Play: "
                                      "the overlay starts by itself once the game is running.",
                                      QSystemTrayIcon.Information, 6000)
            else:
                self.tray.showMessage("PoT Quest Overlay", "Couldn't find the Alderon Games Launcher. Start "
                                      "Path of Titans as usual: the overlay starts once the game is running.",
                                      QSystemTrayIcon.Information, 8000)
        else:
            self.start_workers()
        if self.with_game:
            self._game_timer = QTimer()
            self._game_timer.timeout.connect(self._check_game)
            self._game_timer.start(self.GAME_CHECK_MS)
        self.overlay.show()
        qapp.aboutToQuit.connect(self.shutdown)
        # The control panel shows at start (setting), and always the first time, so it's easy to find.
        self._panel_auto = False
        if self.cfg.get("open_panel_at_start", True) or not self.cfg.get("panel_seen"):
            if not self.cfg.get("panel_seen"):
                self._save_cfg_key("panel_seen", True)
            self._panel_auto = True
            QTimer.singleShot(300, self.open_panel)
        QTimer.singleShot(1500, self._after_start)
        if guard is not None:  # started again while running: open the control panel
            self._show_timer = QTimer()
            self._show_timer.timeout.connect(self._check_show_request)
            self._show_timer.start(500)

        # Newer quest data out (e.g. after a game patch)? One quick request, in the background.
        self._msg_is_update = False
        self.tray.messageClicked.connect(self._on_message_clicked)
        self.updater = UpdateChecker()
        self.updater.available.connect(self.on_data_update)
        if self.cfg.get("check_for_data_updates", True):
            self.updater.check()

    def _check_show_request(self) -> None:
        if self.guard is not None and self.guard.show_requested():
            log.info("Started again while running: opening the control panel")
            self.open_panel()

    def _check_game(self) -> None:
        """with_game: start when Path of Titans is running, quit when it's closed. Only looks at the
        process list (cheap), never the screen."""
        running = gamelaunch.game_running()
        if self.waiting_for_game:
            if running:
                self.waiting_for_game = False
                self.tray.setToolTip("PoT Quest Overlay")
                log.info("Path of Titans is running: tracking starts")
                self.start_workers()
                if self.panel is not None and self._panel_auto and self.panel.isVisible():
                    self.panel.showMinimized()  # opened by itself at start: out of the game's way
            elif time.monotonic() - self._wait_started > self.GIVE_UP_WAITING_S:
                log.info("Path of Titans didn't start; quitting")
                self.qapp.quit()
            return
        self._game_misses = 0 if running else self._game_misses + 1
        if self._game_misses >= 2:  # gone for two checks in a row: the game was closed
            log.info("Path of Titans closed; quitting")
            self.qapp.quit()

    def _load_cfg(self) -> dict:
        cfg = C.load_config()
        C.apply_layout(cfg, self.monitor["width"], self.monitor["height"])
        return cfg

    # ---------- workers ----------
    def start_workers(self) -> None:
        db = self.db = load_db(self.cfg["active_map"])
        self.tracker = TrackerWorker(self.cfg, db)
        # Maps already loaded by the previous tracker are reused (a tray toggle doesn't load them
        # again), unless the settings they were built with changed.
        key = (self.cfg["map_work_max_dim"], self.cfg["min_inliers"])
        if getattr(self, "_locators_key", None) != key:
            self._locators, self._locators_key = {}, key
        self.tracker.locators = self._locators
        self.tracker.maps_locked = getattr(self, "_maps_locked", False)
        if self.party_members:
            self.tracker.set_party_members(self.party_members)
        tr = self.tracker
        tr.state_ready.connect(lambda s, w=tr: self.overlay.set_state(s) if w is self.tracker else None)
        tr.view_ready.connect(lambda s, w=tr: self.map_overlay.set_state(s) if w is self.tracker else None)
        tr.map_screen.connect(lambda on, w=tr: self.on_map_screen(on) if w is self.tracker else None)
        tr.map_detected.connect(lambda n, d, w=tr: self.on_map_detected(n, d) if w is self.tracker else None)
        tr.finished.connect(lambda w=tr: self._tracker_ended(w))
        tr.start()
        if self.cfg["ocr_enabled"] and C.region_ok(self.cfg["quest_panel"]) and not self.cfg["show_all_quests"]:
            qw = self.quests = QuestWorker(self.cfg, db)
            qw.active_changed.connect(lambda lab, lines, w=qw: self.on_active(lab, lines) if w is self.quests else None)
            qw.refreshed.connect(lambda c, w=qw: self.on_refreshed(c) if w is self.quests else None)
            qw.failed.connect(lambda msg, w=qw: self.tray.showMessage("PoT Quest Overlay", msg) if w is self.quests else None)
            qw.start()
        elif not self.cfg["show_all_quests"]:
            log.warning("Quest panel not calibrated; no quests will show until you calibrate it "
                        "or enable 'Show all quests'")

    @staticmethod
    def _resolve_active_map(name: str) -> str:
        maps = C.list_maps()
        if not maps:
            return name if C.is_safe_map_name(name) else ""
        if name in maps:
            return name
        low = (name or "").strip().lower()
        for m in maps:
            if m.lower() == low:
                return m
        return maps[0]

    def _register_hotkeys(self) -> None:
        """Register (or re-register on Reload) the global hotkeys from self.cfg."""
        for attr, key_name, slot in (
            ("hotkey", "toggle_hotkey", self.toggle_overlay),
            ("refresh_hotkey", "refresh_hotkey", self.refresh_quests),
        ):
            spec = (self.cfg.get(key_name) or "").strip()
            cur = getattr(self, attr, None)
            if cur is not None and cur.spec == spec:
                continue
            if cur is not None:
                cur.stop()
                setattr(self, attr, None)
            if spec:
                try:
                    hk = GlobalHotkey(spec)
                    hk.triggered.connect(slot)
                    setattr(self, attr, hk)
                except ValueError as e:
                    log.warning("%s", e)

    def _tracker_ended(self, wkr: "TrackerWorker") -> None:
        """The tracker stopped without being asked to (an error while starting): take its last markers
        off the screen rather than leave them frozen there."""
        if wkr._stop or wkr is not self.tracker or self._shutting_down:
            return
        log.error("Tracking stopped unexpectedly; use Settings > Reload to start it again")
        self.tracker = None
        self.map_screen_open = False
        self.overlay.set_state(OverlayState(False))
        self.map_overlay.set_state(OverlayState(False))

    def stop_workers(self) -> None:
        for wkr in (self.tracker, self.quests):
            if wkr is not None:
                wkr.stop()
                if not wkr.wait(5000):
                    # Still busy (e.g. Windows' OCR engine starting up, which can't be interrupted).
                    # Keep hold of it until it ends: a thread thrown away while running makes Qt abort.
                    self._stragglers = [w for w in self._stragglers if w.isRunning()] + [wkr]
                    if wkr is self.tracker:
                        self._locators = {}  # don't share its maps with the next one
                elif wkr is self.tracker and wkr.maps is not None:
                    self._maps_locked = wkr.maps.locked  # map found: the next tracker doesn't search
        self.tracker = self.quests = None

    def restart(self) -> None:
        if self._shutting_down:
            return
        self.stop_workers()
        self.map_screen_open = False
        old_map = self.cfg.get("active_map", "")
        disk = C.load_config()
        grab = ScreenGrabber(disk["monitor"])
        try:
            self.monitor = grab.monitor
        finally:
            grab.close()
        self.cfg = self._load_cfg()
        self.cfg["active_map"] = self._resolve_active_map(self.cfg.get("active_map") or old_map)
        cv2.setNumThreads(max(1, int(self.cfg["cpu_threads"])))
        self._register_hotkeys()
        self.overlay.apply_geometry(self.cfg, self.monitor)
        self.map_overlay.set_state(OverlayState(False))
        self.map_overlay.apply_geometry(self.cfg, self.monitor)
        self._apply_fish_buffs()  # also picks up edited data/fish_buffs.json
        self.active = []
        self._build_menu()
        if not self.waiting_for_game:
            self.start_workers()

    def refresh_quests(self) -> None:
        """F9 / tray: re-read the quest list now, and if the minimap doesn't match the current map,
        look for it on the other maps (after a server change: the search stops once a map is found)."""
        if self.waiting_for_game:
            self.overlay.flash("waiting for Path of Titans to start")
            return
        if self.tracker is not None:
            self.tracker.request_map_search()
        if self.quests is None:
            self.overlay.flash("checking the map (quest reading is off)")
            return
        self.overlay.flash("refreshing quests...")
        self.quests.request_refresh()

    def on_refreshed(self, count: int) -> None:
        if count < 0:
            self.overlay.flash("close the map to refresh quests")
        else:
            self.overlay.flash(f"quests refreshed: {count} found")

    # ---------- quest data updates ----------
    def on_data_update(self, remote: str, local: str) -> None:
        self.data_update = remote
        if self.cfg.get("auto_update_data", True):
            self.run_data_update(auto=True)
            return
        self._build_menu()
        self._notify("New quest data available",
                     f"Potservers has updated quests ({remote[:10]}), e.g. after a game patch. Click here to "
                     "update in the background: keep playing, the overlay keeps working and switches to the new "
                     "quests by itself when it's done (about 15 min).",
                     is_update=True)

    def _notify(self, title: str, text: str, is_update: bool = False) -> None:
        self._msg_is_update = is_update  # so clicking another notification doesn't start an update
        self.tray.showMessage(title, text, QSystemTrayIcon.Information, 10000)

    def _on_message_clicked(self) -> None:
        if self._msg_is_update:
            self.run_data_update()

    UPDATE_MODULE = ("tools.fetch_potservers", "--refresh")

    def run_data_update(self, auto: bool = False) -> None:
        """Update the quest data invisibly in the background. The overlay keeps running on the
        current quests meanwhile (progress in the tray menu/tooltip) and reloads when it's done.
        `auto`: started by itself at launch because Potservers has newer data."""
        if self._update_proc is not None:
            return  # already running
        self._update_before = self._quest_names_on_disk()
        self._update_progress = "starting"
        self._update_last_line = ""
        p = QProcess()
        p.setWorkingDirectory(str(C.ROOT))
        p.setProcessChannelMode(QProcess.MergedChannels)
        p.readyReadStandardOutput.connect(self._on_update_output)
        p.finished.connect(self._on_update_finished)
        p.errorOccurred.connect(lambda err, proc=p: self._on_update_error(proc, err))
        self._update_proc = p
        p.start(*C.module_command(*self.UPDATE_MODULE))
        self._build_menu()
        if auto:
            when = f" ({self.data_update[:10]})" if self.data_update else ""
            self._notify("Updating quest data in the background",
                         f"Potservers has new quest data{when}, e.g. after a game patch; it's downloading now. "
                         "Keep playing: the overlay keeps working and switches to the new quests by itself "
                         "when it's done (about 15 min).")
        else:
            self._notify("Updating quest data in the background",
                         "Keep playing: the overlay keeps working with the current quests and switches to the "
                         "new ones by itself when it's done (about 15 min). Progress is in the control panel.")

    def _on_update_output(self) -> None:
        text = bytes(self._update_proc.readAllStandardOutput()).decode("utf-8", "replace")
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            self._update_last_line = line
            m = re.match(r"(\d+)/(\d+)$", line)
            if m:
                self._update_progress = f"{m[1]}/{m[2]} quests"
            elif line.startswith("quests:"):
                self._update_progress = "downloading quests"
            elif line.startswith("["):
                self._update_progress = "maps"
            if not m:  # the update's own messages (not its "12/300" counter) go to the log
                log.info("quest data update: %s", line)
        self.tray.setToolTip(f"PoT Quest Overlay - updating quest data: {self._update_progress}"[:127])
        if self.act_update is not None:
            self.act_update.setText(self._update_text())
        if self.panel is not None and self.panel.isVisible():
            self.panel.sync_live()

    def _update_text(self) -> str:
        return f"Updating quest data in the background: {self._update_progress} (keep playing)"

    def _on_update_error(self, proc: QProcess, err) -> None:
        if proc is not self._update_proc or self._shutting_down:
            return
        if err == QProcess.FailedToStart:
            self._update_last_line = proc.errorString() or "couldn't start the data updater"
            self._on_update_finished(-1)

    def _on_update_finished(self, code: int, _status=None) -> None:
        if self._shutting_down or self._update_proc is None:
            return
        self._finished_proc = self._update_proc  # keep it alive until Qt is done with this signal
        self._update_proc = None
        if code == 0:
            self.data_update = ""
            after = self._quest_names_on_disk()
            new, gone = len(after - self._update_before), len(self._update_before - after)
            self._locators = {}  # pick up newly downloaded map pictures / retired game_maps overrides
            self.restart()  # loads the new quest files
            self._notify("Quest data updated",
                         f"Now using the new quests ({new} new, {gone} removed). Nothing else to do.")
        else:
            log.warning("Quest data update failed: %s", self._update_last_line)
            self._build_menu()
            self._notify("Quest data update stopped",
                         f"{self._update_last_line[:120]}\nNo harm done: the overlay still uses the current "
                         "quests. Try again from the control panel; it continues where it stopped.")

    @staticmethod
    def _quest_names_on_disk() -> set:
        out = set()
        for p in C.QUESTS_DIR.glob("*.json"):
            try:
                out |= {(p.stem, q["name"]) for q in json.loads(p.read_text(encoding="utf-8"))["quests"]}
            except (OSError, ValueError, KeyError):
                pass
        return out

    def on_map_screen(self, is_open: bool) -> None:
        self.map_screen_open = bool(is_open)
        if self.quests:
            self.quests.paused = is_open

    def on_map_detected(self, name: str, db: QuestDB) -> None:
        self.cfg["active_map"] = name
        self.db = db
        self.active = []
        if self.tracker:
            self.tracker.set_active([])
        if self.quests:
            self.quests.set_db(db)
        self._save_cfg_key("active_map", name)
        self._build_menu()
        self.tray.showMessage("PoT Quest Overlay", f"Detected map: {C.map_display_name(name)}",
                              QSystemTrayIcon.Information, 3000)

    def active_names(self) -> list[str]:
        return sorted({item[1] for item in self.active})

    def on_active(self, labeled: list, lines: list) -> None:
        self.active = list(labeled)  # (candidate quest keys, title) per objective
        self.last_lines = list(lines)
        if self.tracker:
            self.tracker.set_active(self.active)
        names = ", ".join(self.active_names()) or "none"
        self.tray.setToolTip(f"PoT Quest Overlay - active: {names}"[:127])

    # ---------- tray menu ----------
    def _build_menu(self) -> None:
        """The tray menu: just the essentials. Everything else is in the control panel (click the tray
        icon). Called whenever settings change, so it also refreshes the panel."""
        menu = QMenu()
        a = menu.addAction("Open control panel", self.open_panel)
        f = a.font()
        f.setBold(True)
        a.setFont(f)
        menu.addSeparator()
        a = QAction(f"Show markers ({self.cfg.get('toggle_hotkey') or 'no hotkey'})", menu, checkable=True)
        a.setChecked(not self.overlay.user_hidden)
        a.toggled.connect(self.set_overlay_visible)
        self.act_show = a
        menu.addAction(a)
        menu.addAction(f"Refresh quests and map now ({self.cfg.get('refresh_hotkey') or 'no hotkey'})",
                       self.refresh_quests)
        self.act_update = None
        if self._update_proc is not None:
            self.act_update = menu.addAction(self._update_text())
            self.act_update.setEnabled(False)
        elif self.data_update:
            self.act_update = menu.addAction(f"Update quest data: new from {self.data_update[:10]}",
                                             self.run_data_update)
        if self.extras:
            menu.addSeparator()
            self.extras.add_menu(menu)
        menu.addSeparator()
        menu.addAction("Quit", self.qapp.quit)
        self.menu = menu  # keep a reference
        self.tray.setContextMenu(menu)
        self._sync_panel()

    def _after_start(self) -> None:
        """Once running: show what an update brought, and bring an old desktop shortcut up to date."""
        notes_file = C.DATA_DIR / C.UPDATE_NOTES
        try:
            info = json.loads(notes_file.read_text(encoding="utf-8"))
            notes_file.unlink()
            log.info("Updated to %s: %s", info.get("version"), info.get("notes"))
            self._notify(f"Updated to {info.get('version')}", (info.get("notes") or "")[:240])
        except (OSError, ValueError):
            pass
        if gamelaunch.old_style_shortcut() is not None:
            def renew():
                try:
                    gamelaunch.create_shortcut(C.ROOT)
                    log.info("Desktop shortcut updated: it now starts without a console window")
                except Exception as e:
                    log.warning("Couldn't update the desktop shortcut: %s", e)
            threading.Thread(target=renew, name="shortcut", daemon=True).start()

    # ---------- control panel ----------
    def open_panel(self, page: str | None = None) -> None:
        if self.panel is None:
            self.panel = ControlPanel(self)
        self.panel.bring_up(page)

    def quit(self) -> None:
        self.qapp.quit()  # aboutToQuit runs shutdown()

    def restart_app(self) -> None:
        """About: quit and start again the normal way, which installs a new version if there is one.
        The new overlay waits for this one to be gone (instance.RESTART_FLAG); same arguments
        (--with-game) as now."""
        import subprocess
        args = [a for a in sys.argv[1:] if a != instance.RESTART_FLAG]
        cmd = C.start_command(instance.RESTART_FLAG, *args)
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            subprocess.Popen(cmd, cwd=str(C.ROOT), creationflags=flags, close_fds=True)
        except OSError as e:
            log.exception("Couldn't restart the overlay")
            QMessageBox.warning(None, "PoT Quest Overlay", f"Couldn't restart the overlay ({e}).\n\n"
                                "Quit it from the tray icon and start it again.")
            return
        log.info("Restarting the overlay")
        self.quit()

    def _sync_panel(self) -> None:
        if self.panel is not None:
            self.panel.sync()

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.open_panel()

    def toggle_overlay(self) -> None:
        self.act_show.setChecked(self.overlay.user_hidden)

    def set_overlay_visible(self, on: bool) -> None:
        self.overlay.user_hidden = not on
        self.overlay.update()
        self.map_overlay.user_hidden = not on
        self.map_overlay.set_state(self.map_overlay.state)
        self._sync_panel()

    def set_nesting_mode(self, on: bool) -> None:
        """Tray: show every spawn of the nest materials, in their item colours."""
        self.cfg["nesting_mode"] = bool(on)  # the tracker reads this live
        self._save_cfg_key("nesting_mode", bool(on))
        self._sync_panel()

    def set_stay_when_game_visible(self, on: bool) -> None:
        """Tray: keep the overlay up while the game is still in plain sight behind another window's
        focus (a click on another screen, then back to the game with a controller)."""
        self.cfg["stay_when_game_visible"] = bool(on)  # both workers read this live
        self._save_cfg_key("stay_when_game_visible", bool(on))

    def set_open_panel_at_start(self, on: bool) -> None:
        self.cfg["open_panel_at_start"] = bool(on)
        self._save_cfg_key("open_panel_at_start", bool(on))

    def set_quit_to_tray(self, on: bool) -> None:
        """Settings: the control panel's X only hides it (on) or quits the overlay (off)."""
        self.cfg["quit_to_tray"] = bool(on)  # the panel reads this when you close it
        self._save_cfg_key("quit_to_tray", bool(on))

    def set_hide_underwater(self, on: bool) -> None:
        """Tray: hide quest and Hoard items too deep to reach without diving."""
        self.cfg["hide_underwater"] = bool(on)  # the tracker reads this live
        self._save_cfg_key("hide_underwater", bool(on))

    def set_map_all_item_spawns(self, on: bool) -> None:
        """Tray: on the big map, every spawn of the items still needed, not just nearby ones."""
        self.cfg["map_all_item_spawns"] = bool(on)  # the tracker reads this live
        self._save_cfg_key("map_all_item_spawns", bool(on))

    def set_map_screen_mode(self, on: bool) -> None:
        self._save_cfg_key("map_screen_mode", on)
        self.restart()

    def set_map_fade_on_move(self, on: bool) -> None:
        self.cfg["map_fade_on_move"] = bool(on)
        self._save_cfg_key("map_fade_on_move", bool(on))
        self.map_overlay.sync_fade_cfg()
        self._sync_panel()

    def set_map_fade_speed(self, speed: str) -> None:
        self.cfg["map_fade_speed"] = speed
        self._save_cfg_key("map_fade_speed", speed)
        self.map_overlay.sync_fade_cfg()
        self._sync_panel()

    # ----- party position sharing -----
    def _party_relay_url(self) -> str:
        return (self.cfg.get("party_relay_url") or DEFAULT_RELAY_URL or "").strip()

    def set_party_name(self, name: str) -> None:
        clean = (name or "").strip()[:24]
        self.cfg["party_name"] = clean
        self._save_cfg_key("party_name", clean)
        if self.party is not None:
            self.party.set_name(clean)

    def create_party(self, name: str = "") -> str:
        code = make_room_code()
        self.join_party(code, name or self.cfg.get("party_name", ""))
        return code

    def join_party(self, code: str, name: str = "") -> bool:
        norm = normalize_code(code)
        if not room_id(norm):
            self.party_status = "Enter a room code (at least 4 letters or numbers)."
            if self.panel:
                self.panel.sync_live()
            return False
        self.leave_party()
        if name is not None:
            self.set_party_name(name)
        relay = self._party_relay_url()
        self.party_code = norm
        self.party_status = f"Connecting to {norm}..."
        pw = self.party = PartyWorker(relay, norm, self.cfg.get("party_name", ""),
                                      lambda: getattr(self.tracker, "position", None))
        pw.members_changed.connect(lambda m, w=pw: self._on_party_members(w, m))
        pw.status_changed.connect(lambda s, w=pw: self._on_party_status(w, s))
        pw.finished.connect(lambda w=pw: self._on_party_ended(w))
        pw.start()
        self._sync_panel()
        return True

    def leave_party(self, wait_ms: int = 0) -> None:
        if self.party is not None:
            w = self.party
            self.party = None
            w.stop()
            still_running = (not w.wait(wait_ms)) if wait_ms > 0 else w.isRunning()
            if still_running:
                self._stragglers = [t for t in self._stragglers if t.isRunning()] + [w]
        self.party_code = ""
        self.party_members = []
        self.party_status = "Not in a party"
        if self.tracker is not None:
            self.tracker.set_party_members([])
        self._sync_panel()

    def _on_party_ended(self, w: PartyWorker) -> None:
        if w is not self.party or self._shutting_down:
            return
        self.party = None
        self.party_code = ""
        self.party_members = []
        if self.tracker is not None:
            self.tracker.set_party_members([])
        self._sync_panel()

    def _on_party_members(self, w: PartyWorker, members: list) -> None:
        if w is not self.party:
            return
        self.party_members = list(members)
        if self.tracker is not None:
            self.tracker.set_party_members(self.party_members)
        if self.panel:
            self.panel.sync_live()

    def _on_party_status(self, w: PartyWorker, status: str) -> None:
        if w is not self.party:
            return
        self.party_status = status
        if self.panel:
            self.panel.sync_live()

    def set_layers(self, kinds: list[str], on: bool) -> None:
        """Food: show or hide food kinds (one item, or a whole group). Applied live: the tracker loads
        them again, nothing restarts."""
        layers = [k for k in (self.cfg.get("layers") or []) if k not in kinds] + (list(kinds) if on else [])
        self.cfg["layers"] = layers
        self._save_cfg_key("layers", layers)
        self._layers_changed()

    def set_layer(self, kind: str, on: bool) -> None:
        self.set_layers([kind], on)

    def set_fresh_water(self, on: bool) -> None:
        """Fresh water: blue areas on the minimap and the in-game map. Applied live, like food."""
        self.cfg["fresh_water"] = on
        self._save_cfg_key("fresh_water", on)
        self._layers_changed()

    def set_points_of_interest(self, on: bool) -> None:
        """Places: points of interest and landmarks, with their names. Applied live, like food."""
        self.cfg["points_of_interest"] = bool(on)
        self._save_cfg_key("points_of_interest", bool(on))
        self._layers_changed()

    def set_lookouts(self, on: bool) -> None:
        """Places: lookout points. Applied live, like food."""
        self.cfg["lookouts"] = bool(on)
        self._save_cfg_key("lookouts", bool(on))
        self._layers_changed()

    def _layers_changed(self) -> None:
        if self.tracker:
            self.tracker.reload_layers()
        QTimer.singleShot(0, self._build_menu)  # not while the clicked switch's own signal is running

    def _apply_fish_buffs(self) -> None:
        notes = fishbuffs.notes(self.cfg.get("fish_buffs") or [])
        self.overlay.set_notes(notes)
        self.map_overlay.set_notes(notes)

    def set_fish_buff(self, fish_id: str, on: bool) -> None:
        """Tray "Fish buffs": show or hide one fish's buff next to the minimap. No restart needed."""
        ids = [k for k in (self.cfg.get("fish_buffs") or []) if k != fish_id] + ([fish_id] if on else [])
        self.set_fish_buffs(ids)

    def set_fish_buffs(self, ids: list[str]) -> None:
        self.cfg["fish_buffs"] = list(ids)
        self._save_cfg_key("fish_buffs", list(ids))
        self._apply_fish_buffs()
        QTimer.singleShot(0, self._build_menu)  # not while the menu's own signal is running

    def edit_fish_buffs(self) -> None:
        """Open data/fish_buffs.json to fill in the numbers; 'Reload config and quests' applies them."""
        if not fishbuffs.path().exists():
            try:
                fishbuffs.write_file()
            except OSError as e:
                self._warn("PoT Quest Overlay", f"Could not create {fishbuffs.path().name}:\n{e}")
                return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(fishbuffs.path())))
        self.tray.showMessage(
            "PoT Quest Overlay",
            "Fill in \"amount\" (e.g. \"+20%\") and \"duration\" (e.g. \"2 min\") for each fish, save, then "
            "click Reload in the control panel's Settings.",
            QSystemTrayIcon.Information, 8000)

    def set_speed(self, minimap_fps: float, map_fps: float) -> None:
        self._save_cfg_key("tracking_fps", minimap_fps)
        self._save_cfg_key("map_screen_fps", map_fps)
        self.restart()

    def edit_config(self) -> None:
        """Open config.json in the default editor; 'Reload config and quests' applies changes."""
        if not C.CONFIG_PATH.exists():
            try:
                C.save_config(C.load_config())
            except OSError as e:
                self._warn("PoT Quest Overlay", f"Could not create config.json:\n{e}")
                return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(C.CONFIG_PATH)))
        self.tray.showMessage(
            "PoT Quest Overlay",
            "Change any setting, save, then click Reload in the control panel's Settings.",
            QSystemTrayIcon.Information, 8000)

    def set_show_all(self, on: bool) -> None:
        self.cfg["show_all_quests"] = on
        self._save_cfg_key("show_all_quests", on)
        self.restart()

    def set_auto_detect(self, on: bool) -> None:
        self._save_cfg_key("auto_detect_map", on)
        self.restart()

    def set_map(self, name: str) -> None:
        self.cfg["active_map"] = name
        self._save_cfg_key("active_map", name)
        QTimer.singleShot(0, self._build_menu)
        db = self.db = load_db(name)
        self.active = []
        if self.tracker:
            self.tracker.set_active([])
            self.tracker.set_map(name, db)
        if self.quests:
            self.quests.set_db(db)

    def _save_cfg_key(self, key: str, value) -> None:
        disk = C.load_config()
        disk[key] = value
        try:
            C.save_config(disk)
        except OSError as e:
            QMessageBox.warning(None, "PoT Quest Overlay", f"Could not save config.json:\n{e}")

    def show_last_text(self) -> None:
        text = "\n".join(self.last_lines) or "(nothing read yet - is the quest panel calibrated and the game focused?)"
        index = self.db.by_key()
        found = []
        for g, name, *_ in self.active:
            qs = [index[k] for k in g if k in index]
            if qs:
                pois = sorted({q.poi for q in qs if q.poi})
                items = sorted({o for q in qs for o in q.objectives})[:1]
                what = f": {items[0]}" if items else ""
                where = f" ({len(pois)} possible POIs, nearest is used)" if len(pois) > 1 else (
                    f" ({pois[0]})" if pois else "")
                found.append(f"- {name}{what}{where}")
        active = "\n".join(found) or "none"
        QMessageBox.information(None, "Quest panel text", f"OCR read:\n\n{text}\n\nMatched quests:\n{active}")

    @staticmethod
    def _warn(title: str, text: str) -> None:
        box = QMessageBox(QMessageBox.Warning, title, text)
        box.setTextFormat(Qt.PlainText)
        box.exec()

    def run_tool(self, module: str) -> None:
        if self.proc is not None and self.proc.state() != QProcess.NotRunning:
            return
        self._panel_minimized_for_tool = False
        if module == "tools.calibrate" and self.panel is not None and self.panel.isVisible():
            self._panel_minimized_for_tool = True
            self.panel.showMinimized()
        p = QProcess()
        p.setWorkingDirectory(str(C.ROOT))
        p.setProcessChannelMode(QProcess.MergedChannels)
        out: list[str] = []
        p.readyReadStandardOutput.connect(
            lambda proc=p, buf=out: buf.append(bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")))
        p.errorOccurred.connect(lambda err, proc=p, mod=module: self._on_tool_error(proc, mod, err))
        p.finished.connect(lambda code, _st=None, proc=p, mod=module, buf=out: self._on_tool_finished(proc, mod, code, buf))
        self.proc = p
        p.start(*C.module_command(module))

    def _restore_panel_after_tool(self) -> None:
        if getattr(self, "_panel_minimized_for_tool", False):
            self._panel_minimized_for_tool = False
            if self.panel is not None:
                self.panel.showNormal()
                self.panel.raise_()
                self.panel.activateWindow()

    def _on_tool_error(self, proc: QProcess, module: str, err) -> None:
        if self._shutting_down or proc is not self.proc:
            return
        if err == QProcess.FailedToStart:
            self._restore_panel_after_tool()
            msg = proc.errorString() or "couldn't start tool"
            log.error("Tool %s failed to start: %s", module, msg)
            self._warn("PoT Quest Overlay", f"Could not start {module}:\n{msg}")

    def _on_tool_finished(self, proc: QProcess, module: str, code: int, buf: list[str]) -> None:
        if self._shutting_down or proc is not self.proc:
            return
        self._restore_panel_after_tool()
        if code != 0:
            tail = "".join(buf).strip().splitlines()[-8:]
            detail = "\n".join(tail) or f"exit code {code}"
            log.error("Tool %s exited with code %d:\n%s", module, code, detail)
            self._warn("PoT Quest Overlay", f"{module} stopped with an error:\n\n{detail}")
        self.restart()

    def make_start_menu_shortcut(self) -> None:
        """Settings: a Start menu entry that starts the overlay on its own."""
        try:
            lnk = gamelaunch.create_start_menu_shortcut(C.ROOT)
        except Exception as e:
            QMessageBox.warning(None, "PoT Quest Overlay", f"Couldn't create the Start menu shortcut:\n{e}")
            return
        log.info("Start menu shortcut made: %s", lnk)
        self.tray.showMessage("PoT Quest Overlay", f"'{lnk.stem}' is in your Start menu (search \"PoT\"). "
                              "Right-click it there to pin it to Start or the taskbar.",
                              QSystemTrayIcon.Information, 8000)

    def make_game_shortcut(self) -> None:
        """Tray: a desktop shortcut that opens the Alderon launcher and this overlay together."""
        try:
            lnk = gamelaunch.create_shortcut(C.ROOT)
        except Exception as e:
            QMessageBox.warning(None, "PoT Quest Overlay", f"Couldn't create the shortcut:\n{e}")
            return
        found = gamelaunch.find_launcher() is not None
        self.tray.showMessage(
            "PoT Quest Overlay",
            f"'{lnk.stem}' is on your desktop. It opens the Alderon Games Launcher"
            + ("" if found else " (not found on this PC: start the game yourself)")
            + " and the overlay, which waits for the game without using the screen and closes with it.",
            QSystemTrayIcon.Information, 8000)

    def shutdown(self) -> None:
        self._shutting_down = True
        for attr in ("_update_proc", "proc"):
            p = getattr(self, attr, None)
            if p is not None:
                setattr(self, attr, None)
                p.blockSignals(True)
                if p.state() != QProcess.NotRunning:
                    p.terminate()
                    if not p.waitForFinished(1500):
                        p.kill()
                        p.waitForFinished(1000)
        self.leave_party(wait_ms=1500)
        self.stop_workers()
        for w in self._stragglers:
            if not w.wait(15000):  # last resort, so quitting can't crash: it's ending anyway
                log.warning("A worker didn't stop; ending it")
                w.terminate()
                w.wait(2000)
        self._stragglers = []
        for hk in (self.hotkey, self.refresh_hotkey):
            if hk:
                hk.stop()
        if self.extras:
            self.extras.stop()
        self.tray.hide()
        if self.panel is not None:
            # Destroy the window now, while Qt is still up: left to Python's own shutdown it would be
            # destroyed after Qt, which makes Qt abort (exit code 0xC0000409, and run.bat then pauses).
            self.panel.dispose()
            shiboken6.delete(self.panel)
            self.panel = None


def download_maps(outdated: list[str] | None = None, missing: list[str] | None = None) -> bool:
    """First start (the exe edition has no setup.bat): the map images from Potservers, ~28 MB.
    `outdated`: maps whose picture is from before a game patch redrew them (C.outdated_maps).
    `missing`: maps added since the player first installed (C.missing_maps). If updating outdated
    or missing maps fails, the overlay still starts with the maps it has."""
    from PySide6.QtWidgets import QProgressDialog

    from tools import fetch_potservers
    partial = bool(outdated or missing)
    targets = list(dict.fromkeys([*(outdated or ()), *(missing or ())])) if partial else list(fetch_potservers.MAPS)
    outdated_set = set(outdated or ())
    if outdated and missing:
        names = ", ".join(C.map_display_name(n) for n in targets)
        log.info("Downloading outdated/new map pictures from Potservers: %s", ", ".join(targets))
        text = f"Downloading map pictures ({names}) from Potservers…"
    elif outdated:
        names = ", ".join(C.map_display_name(n) for n in outdated)
        log.info("Map picture from before the map was redrawn: downloading the new one for %s",
                 ", ".join(outdated))
        text = f"Downloading the new map picture of {names} from Potservers…"
    elif missing:
        names = ", ".join(C.map_display_name(n) for n in missing)
        log.info("New map not downloaded yet: downloading %s from Potservers", ", ".join(missing))
        text = f"Downloading {names} from Potservers…"
    else:
        log.info("No map images yet: downloading them from Potservers")
        text = "Downloading the map images from Potservers (about 28 MB, only this once)…"
    cancel = threading.Event()
    dlg = QProgressDialog(text, "Skip for now" if partial else "Cancel", 0, 0)
    dlg.setWindowTitle("PoT Quest Overlay")
    dlg.setMinimumWidth(420)
    dlg.setMinimumDuration(0)
    dlg.canceled.connect(cancel.set)
    dlg.show()
    problem: list[str] = []

    def run():
        try:
            for name in targets:
                if cancel.is_set():
                    return
                try:
                    fetch_potservers.fetch_map(name, False, image=name in outdated_set, retries=2, cancel=cancel)
                except TypeError:
                    fetch_potservers.fetch_map(name, False, image=name in outdated_set)
        except InterruptedError:
            return
        except Exception as e:
            if not cancel.is_set():
                problem.append(str(e))
                log.exception("Couldn't download the map images")
    t = threading.Thread(target=run, name="map-download", daemon=True)
    t.start()
    while t.is_alive() and not cancel.is_set():
        QApplication.processEvents()
        if dlg.wasCanceled():
            cancel.set()
            break
        t.join(0.05)
    cancelled = cancel.is_set() or dlg.wasCanceled()
    dlg.blockSignals(True)
    dlg.close()
    if cancelled:
        log.info("Map download %s by user", "skipped" if partial else "cancelled")
        return partial
    if partial:
        return True  # logged already; tried again at the next start
    if problem or not C.list_maps():
        hint = ("Check your internet connection and start the overlay again."
                if not any(s in (problem[0].lower() if problem else "") for s in ("permission", "access is denied"))
                else "Move the overlay folder outside Documents/Program Files and start it again.")
        box = QMessageBox(QMessageBox.Warning, "PoT Quest Overlay",
                          "Couldn't download the map images from Potservers"
                          + (f" ({problem[0]})" if problem else "") + f".\n\nThey go in {C.MAPS_DIR}.\n" + hint)
        box.setTextFormat(Qt.PlainText)
        box.exec()
        return False
    return True


def main() -> int:
    from appkit import exe_update  # the exe edition's updater, shared with other apps (appkit/)

    from .appinfo import APP
    # --skip-update: restarted after an update couldn't be installed (update_on_start sees it)
    # --restarted: the control panel's Restart started us and the old overlay is quitting
    restarted = instance.RESTART_FLAG in sys.argv
    args = [a for a in sys.argv[1:] if a != instance.RESTART_FLAG]
    sys.argv = [a for a in sys.argv if a not in (exe_update.SKIP_FLAG, instance.RESTART_FLAG)]
    applog.setup()  # data/overlay.log and the control panel's Log page (there may be no console)
    with_game = "--with-game" in sys.argv
    log.info("PoT Quest Overlay %s starting%s", C.app_version(), " (with the game)" if with_game else "")
    # One overlay at a time (a second one drew every marker and the legend twice). Checked before
    # the exe's update, so a second start never replaces the running one's files.
    guard = instance.acquire(instance.RESTART_WAIT_S) if restarted else instance.acquire()
    if guard is None:
        if with_game:  # the "Path of Titans + Overlay" shortcut: still open the game's launcher
            log.info("The overlay is already running: only opening the Alderon Games Launcher")
            if not gamelaunch.game_running():
                gamelaunch.start_launcher()
        else:
            log.info("The overlay is already running: opening its control panel instead")
            instance.ask_to_show()
        return 0
    # Create Qt before anything else touches the screen: Qt sets the process's DPI awareness
    # (per-monitor v2), and Windows only allows that once. Setting it earlier ourselves made Qt
    # print "SetProcessDpiAwarenessContext() failed: Access is denied".
    appicon.set_app_id()  # before any window: the taskbar then shows our icon, not Python's
    qapp = QApplication(sys.argv)
    qapp.setQuitOnLastWindowClosed(False)
    appicon.apply(qapp)
    cfg = C.load_config()
    # exe edition: update itself first (the Python edition's launcher does that before starting)
    if C.FROZEN and exe_update.update_on_start(APP, cfg, C.app_version(), args):
        return 0  # the new version takes over
    # OpenCV uses every core by default; the game needs them more than we do.
    cv2.setNumThreads(max(1, int(cfg["cpu_threads"])))
    if not C.list_maps() and not download_maps():
        return 2  # explained already: the launcher shows nothing more
    from tools import fetch_potservers
    outdated = C.outdated_maps()
    missing = C.missing_maps(fetch_potservers.MAPS)
    if outdated or missing:
        download_maps(outdated=outdated or None, missing=missing or None)
    # Screen positions are worked out for any resolution (C.apply_layout, in App).
    # --with-game (the "Path of Titans + Overlay" desktop shortcut): open the Alderon launcher,
    # wait for the game without capturing the screen, and quit when the game closes.
    app = App(qapp, with_game=with_game, guard=guard)  # noqa: F841 (keeps everything alive)
    return qapp.exec()
