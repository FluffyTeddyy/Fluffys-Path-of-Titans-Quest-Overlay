"""Recognise the in-game map screen and place quest markers on it.

When the big map is open, the whole screen is matched against the full map image. That gives the
map screen's current pan and zoom, so markers can be drawn at the right screen positions.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .locator import Fix, MapLocator
from .markers import Marker


@dataclass
class MapView:
    fix: Fix               # screen pixels -> work-map pixels
    polygon: np.ndarray    # the map image's outline on screen (4x2), for clipping markers
    # The part of the screen showing the map (x0, y0, x1, y1). The in-game map is a window:
    # the map picture continues past its frame, so markers must be clipped to this.
    viewport: tuple[float, float, float, float] = (0, 0, 1e9, 1e9)


class MapScreenDetector:
    """Decides whether the screen shows the in-game map, and where.

    Guards against false positives:
      * the matched features must be spread over a large part of the screen (gameplay with the
        minimap visible only matches inside the small minimap),
      * at most a small share of them may lie inside the minimap's area,
      * the big map is never rotated.
    """

    def __init__(self, screen_w: int, screen_h: int, minimap_rect: tuple[int, int, int, int],
                 scale: float = 0.4, min_inliers: int = 40, max_features: int = 800,
                 min_spread: float = 0.25):
        self.w, self.h = screen_w, screen_h
        self.minimap_rect = minimap_rect
        self.scale = scale
        self.min_inliers = min_inliers
        self.max_features = max_features
        self.min_spread = min_spread
        self.reason = ""  # why the last detect() said no (for debugging)
        self._good = scale
        self._failed_once = False
        self._rot = 0
        self._viewport: tuple[float, float, float, float] | None = None
        self.viewport_margin = 12.0
        # State for fast frame-to-frame tracking (track()) between SIFT anchors.
        self._last_view: MapView | None = None
        self._last_gray: np.ndarray | None = None
        self._track_scale = 1.0
        self._track_origin = (0.0, 0.0)
        self.track_steps = 0      # consecutive fast-tracked frames since the last SIFT match
        self.last_motion_px = 0.0  # screen-px shift on the last track() step
        self.last_pan_px = (0.0, 0.0)  # (dx, dy) screen-px map pan at viewport centre on last track()
        self.last_scale_step = 1.0     # scale ratio on last track() (1.0 = pure pan)
        self.track_reason = ""         # why the last track() returned None (for timing log)

    @property
    def viewport(self) -> tuple[float, float, float, float] | None:
        return self._viewport

    def viewport_region(self, margin: int = 16) -> dict | None:
        """Screen capture box covering the map window (with a small margin), or None if unknown."""
        if self._viewport is None:
            return None
        vx0, vy0, vx1, vy1 = self._viewport
        x0 = max(0, int(vx0) - margin)
        y0 = max(0, int(vy0) - margin)
        x1 = min(self.w, int(vx1) + margin)
        y1 = min(self.h, int(vy1) + margin)
        if x1 - x0 < 32 or y1 - y0 < 32:
            return None
        return {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}

    def detect(self, locator: MapLocator, screen_bgr: np.ndarray,
               offset: tuple[int, int] = (0, 0)) -> MapView | None:
        # Zoomed far in, the screen is much blurrier than the stored map; shrinking the screenshot
        # brings them back to a similar detail level. Try the size that worked last time first.
        others = [s for s in (self.scale, 0.3, 0.2) if s != self._good]
        if self._failed_once:
            # Map probably not open: keep the per-frame cost down, cycling through the other sizes.
            sizes = [self._good, others[self._rot % len(others)]]
            self._rot += 1
        else:
            sizes = [self._good] + others
        for s in sizes:
            view = self._detect_at(locator, screen_bgr, s, offset)
            if view is not None:
                self._good = s
                self._failed_once = False
                self._remember_for_track(view, screen_bgr, offset)
                return view
        self._failed_once = True
        return None

    def _detect_at(self, locator: MapLocator, screen_bgr: np.ndarray, s: float,
                   offset: tuple[int, int] = (0, 0)) -> MapView | None:
        # While the map is open, only look inside its window (about half the screen): faster.
        ox, oy = offset
        img = screen_bgr
        if ox == 0 and oy == 0 and self._viewport is not None:
            vx0, vy0, vx1, vy1 = self._viewport
            ox, oy = max(0, int(vx0) - 16), max(0, int(vy0) - 16)
            x1, y1 = min(screen_bgr.shape[1], int(vx1) + 16), min(screen_bgr.shape[0], int(vy1) + 16)
            img = screen_bgr[oy:y1, ox:x1]
        small = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s != 1 else img
        # The first frame measures the map window from where features are found, so it uses more
        # of them (features reach closer to the window's edges); later frames can be lighter.
        n = self.max_features if self._viewport is not None else max(self.max_features, 1500)
        fix = locator.locate_view(small, n, self.min_inliers)
        if fix is None:
            self.reason = "no match"
            return None
        # Back to full screen pixels: crop = s * (screen - offset), work = A * crop + t.
        M = fix.M.copy()
        M[:, :2] *= s
        M[:, 2] -= M[:, :2] @ np.array([ox, oy], np.float64)
        src = fix.src / s + np.array([ox, oy], np.float32)
        x0, y0 = src.min(axis=0)
        x1, y1 = src.max(axis=0)
        if (x1 - x0) < self.min_spread * self.w or (y1 - y0) < self.min_spread * self.h:
            self.reason = f"matches only cover {x1 - x0:.0f}x{y1 - y0:.0f} px"
            return None
        mx, my, mw, mh = self.minimap_rect
        in_mm = ((src[:, 0] >= mx) & (src[:, 0] <= mx + mw) & (src[:, 1] >= my) & (src[:, 1] <= my + mh)).mean()
        if in_mm > 0.3:
            self.reason = f"{in_mm:.0%} of matches are on the minimap"
            return None
        angle = math.atan2(M[1, 0], M[0, 0])
        if abs(angle) > math.radians(3):
            self.reason = f"rotated {math.degrees(angle):.1f} deg"
            return None
        view_fix = Fix(M, fix.inliers, fix.matches, src)
        ww, wh = locator.work_size
        polygon = view_fix.apply_inverse([[0, 0], [ww, 0], [ww, wh], [0, wh]])
        # Matched features sit all over the visible map, so their extent (a little wider, and
        # remembered while the map stays open) is the map window's viewport.
        m = self.viewport_margin
        box = (x0 - m, y0 - m, x1 + m, y1 + m)
        if self._viewport is None and ox == 0 and oy == 0:  # first frame: find the window's real edges
            box = self._refine_viewport(locator, screen_bgr, view_fix, box)
        if self._viewport is not None:
            v = self._viewport
            box = (min(v[0], box[0]), min(v[1], box[1]), max(v[2], box[2]), max(v[3], box[3]))
        self._viewport = box
        self.reason = ""
        return MapView(view_fix, polygon, box)

    def _crop_track_gray(self, img_bgr: np.ndarray, offset: tuple[int, int]) -> tuple[np.ndarray, float, tuple[float, float]] | None:
        """Downscaled greyscale crop of the map viewport for fast optical-flow tracking."""
        if self._viewport is None:
            return None
        ox, oy = offset
        ih, iw = img_bgr.shape[:2]
        vx0, vy0, vx1, vy1 = self._viewport
        x0 = max(0, int(vx0) - ox)
        y0 = max(0, int(vy0) - oy)
        x1 = min(iw, int(vx1) - ox)
        y1 = min(ih, int(vy1) - oy)
        if x1 - x0 < 64 or y1 - y0 < 64:
            return None
        crop = img_bgr[y0:y1, x0:x1]
        k = min(1.0, 480.0 / max(crop.shape[1], crop.shape[0]))
        small = cv2.resize(crop, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1.0 else crop
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        return gray, k, (float(ox + x0), float(oy + y0))

    def _remember_for_track(self, view: MapView, img_bgr: np.ndarray, offset: tuple[int, int]) -> None:
        res = self._crop_track_gray(img_bgr, offset)
        if res is None:
            self._last_view = self._last_gray = None
            self.track_steps = 0
            return
        self._last_gray, self._track_scale, self._track_origin = res
        self._last_view = view
        self.track_steps = 0
        self.last_motion_px = 0.0
        self.last_pan_px = (0.0, 0.0)
        self.last_scale_step = 1.0

    def track(self, locator: MapLocator, img_bgr: np.ndarray,
              offset: tuple[int, int] = (0, 0)) -> MapView | None:
        """Fast (~2-4 ms) frame-to-frame pan/zoom tracking using pyramidal Lucas-Kanade optical flow.
        Returns None if tracking loses confidence so the caller can fall back to full SIFT detect()."""
        if self._last_view is None or self._last_gray is None or self._viewport is None:
            self.track_reason = "no anchor"
            return None
        res = self._crop_track_gray(img_bgr, offset)
        if res is None:
            self.track_reason = "bad crop"
            return None
        curr_gray, k, origin = res
        if curr_gray.shape != self._last_gray.shape or origin != self._track_origin:
            self.track_reason = f"shape {curr_gray.shape}!={self._last_gray.shape} or origin {origin}!={self._track_origin}"
            return None

        gh, gw = curr_gray.shape
        # Ignore a thin border strip so static window edges/scrollbars aren't tracked.
        bx, by = max(4, int(gw * 0.05)), max(4, int(gh * 0.05))
        mask = np.zeros((gh, gw), np.uint8)
        mask[by:gh - by, bx:gw - bx] = 255
        p0 = cv2.goodFeaturesToTrack(self._last_gray, maxCorners=80, qualityLevel=0.02,
                                     minDistance=14, mask=mask, blockSize=7)
        if p0 is None or len(p0) < 16:
            self.track_reason = f"few corners ({0 if p0 is None else len(p0)})"
            return None

        lk_params = dict(winSize=(17, 17), maxLevel=3,
                         criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 15, 0.03))
        p1, st1, _ = cv2.calcOpticalFlowPyrLK(self._last_gray, curr_gray, p0, None, **lk_params)
        if p1 is None or st1 is None:
            self.track_reason = "lk fwd failed"
            return None
        p0_back, st2, _ = cv2.calcOpticalFlowPyrLK(curr_gray, self._last_gray, p1, None, **lk_params)
        if p0_back is None or st2 is None:
            self.track_reason = "lk bwd failed"
            return None

        fb_err = np.linalg.norm((p0 - p0_back).reshape(-1, 2), axis=1)
        p1_xy = p1.reshape(-1, 2)
        ok = ((st1.ravel() == 1) & (st2.ravel() == 1) & (fb_err < 1.5)
              & (p1_xy[:, 0] >= 0) & (p1_xy[:, 0] < gw) & (p1_xy[:, 1] >= 0) & (p1_xy[:, 1] < gh))
        if int(ok.sum()) < 16:
            self.track_reason = f"few fb ({int(ok.sum())}/{len(p0)})"
            return None

        prev_pts = p0.reshape(-1, 2)[ok]
        curr_pts = p1_xy[ok]
        # Map curr -> prev so RANSAC rejects static UI elements (zoom buttons, player icon, etc.).
        M_step, inl = cv2.estimateAffinePartial2D(
            curr_pts, prev_pts, method=cv2.RANSAC, ransacReprojThreshold=2.0, maxIters=200, confidence=0.99
        )
        if M_step is None or inl is None:
            self.track_reason = "ransac none"
            return None
        inl_mask = inl.ravel().astype(bool)
        n_inl = int(inl_mask.sum())
        if n_inl < 12 or n_inl / len(curr_pts) < 0.35:
            self.track_reason = f"few inl ({n_inl}/{len(curr_pts)})"
            return None
        angle = math.atan2(M_step[1, 0], M_step[0, 0])
        if abs(angle) > math.radians(2.0):
            self.track_reason = f"rot {math.degrees(angle):.1f}deg"
            return None

        c_in, p_in = curr_pts[inl_mask], prev_pts[inl_mask]
        span = c_in.max(axis=0) - c_in.min(axis=0)
        if span[0] < gw * 0.25 or span[1] < gh * 0.25:
            self.track_reason = f"narrow span"
            return None

        # Zero-rotation least-squares refit: the in-game map never rotates, so clamp angle to 0.
        cm, pm = c_in.mean(axis=0), p_in.mean(axis=0)
        dc, dp = c_in - cm, p_in - pm
        denom = float((dc * dc).sum())
        s = float((dc * dp).sum() / denom) if denom > 1e-6 else 1.0
        if not (0.65 <= s <= 1.55):
            self.track_reason = f"scale {s:.2f}"
            return None
        if abs(s - 1.0) < 0.002:  # pure pan: avoid accumulating tiny scale drift
            s = 1.0
        t = pm - s * cm
        err = np.linalg.norm((c_in * s + t) - p_in, axis=1)
        if float(err.mean()) > 1.5:
            self.track_reason = f"err {float(err.mean()):.2f}"
            return None
        self.track_reason = ""

        # Convert curr_gray -> prev_gray into curr_screen -> prev_screen.
        ox, oy = origin
        tx_scr = (1.0 - s) * ox + float(t[0]) / k
        ty_scr = (1.0 - s) * oy + float(t[1]) / k
        T = np.array([[s, 0.0, tx_scr], [0.0, s, ty_scr], [0.0, 0.0, 1.0]], np.float64)
        new_M = self._last_view.fix.M @ T
        new_scale = math.hypot(new_M[0, 0], new_M[1, 0])
        if not (0.05 < new_scale < 20.0):
            return None

        # Screen-pixel shift at the viewport centre + corner shift from zoom.
        vx0, vy0, vx1, vy1 = self._viewport
        vcx, vcy = (vx0 + vx1) / 2.0, (vy0 + vy1) / 2.0
        pan_x = -((s - 1.0) * vcx + tx_scr)
        pan_y = -((s - 1.0) * vcy + ty_scr)
        shift_c = math.hypot(pan_x, pan_y)
        shift_z = abs(s - 1.0) * math.hypot(vx1 - vx0, vy1 - vy0) * 0.5
        self.last_motion_px = shift_c + shift_z
        self.last_pan_px = (pan_x, pan_y)
        self.last_scale_step = s

        new_fix = Fix(new_M, n_inl, len(curr_pts))
        ww, wh = locator.work_size
        polygon = new_fix.apply_inverse([[0, 0], [ww, 0], [ww, wh], [0, wh]])
        view = MapView(new_fix, polygon, self._viewport)
        self._last_gray = curr_gray
        self._last_view = view
        self.track_steps += 1
        return view

    @staticmethod
    def _refine_viewport(locator: MapLocator, screen_bgr: np.ndarray, fix: Fix,
                         box: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        """Matched features thin out near the window's edges, so their extent falls a bit short.
        Draw the map where we think it is, then push each edge outward while the screen still
        looks like that drawing; it stops at the window frame (or where the map picture ends)."""
        k = 0.5  # work at half resolution: plenty for finding an edge
        sh, sw = screen_bgr.shape[:2]
        W, H = int(sw * k), int(sh * k)
        S = np.array([[1 / k, 0, 0], [0, 1 / k, 0], [0, 0, 1]])  # small-screen px -> screen px
        M = np.vstack([fix.M, [0, 0, 1]]) @ S  # small-screen px -> work-map px
        drawn = cv2.warpAffine(locator.work_gray, M[:2], (W, H), flags=cv2.WARP_INVERSE_MAP | cv2.INTER_AREA,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=0).astype(np.float32)
        seen = cv2.cvtColor(cv2.resize(screen_bgr, (W, H), interpolation=cv2.INTER_AREA),
                            cv2.COLOR_BGR2GRAY).astype(np.float32)

        def agree(a: np.ndarray, b: np.ndarray) -> float:
            if a.size == 0 or float(b.std()) < 8:  # flat (the window's dark frame): not map
                return 0.0
            a, b = a - a.mean(), b - b.mean()
            d = float(np.sqrt((a * a).sum() * (b * b).sum()))
            return float((a * b).sum() / d) if d > 1e-3 else 0.0

        x0, y0, x1, y1 = (int(max(0, box[0] * k)), int(max(0, box[1] * k)),
                          int(min(W, box[2] * k)), int(min(H, box[3] * k)))
        step, ok = 3, 0.35
        while x0 - step >= 0 and agree(drawn[y0:y1, x0 - step:x0], seen[y0:y1, x0 - step:x0]) > ok:
            x0 -= step
        while x1 + step <= W and agree(drawn[y0:y1, x1:x1 + step], seen[y0:y1, x1:x1 + step]) > ok:
            x1 += step
        while y0 - step >= 0 and agree(drawn[y0 - step:y0, x0:x1], seen[y0 - step:y0, x0:x1]) > ok:
            y0 -= step
        while y1 + step <= H and agree(drawn[y1:y1 + step, x0:x1], seen[y1:y1 + step, x0:x1]) > ok:
            y1 += step
        return (x0 / k, y0 / k, x1 / k, y1 / k)

    def reset_viewport(self) -> None:
        """Call when the map screen closes (it may open at a different size next time)."""
        self._viewport = None
        self._last_view = None
        self._last_gray = None
        self.track_steps = 0
        self.last_motion_px = 0.0
        self.last_pan_px = (0.0, 0.0)
        self.last_scale_step = 1.0


class MapWindowProbe:
    """A cheap "is the map window open?" check (~1 ms instead of ~60 ms for a full match).

    The first time the map screen is found, a strip of the window's frame just above the map
    (where the "Map" title is) is remembered and saved, per screen size. After that each frame
    only compares that small strip. If it ever stops matching a map screen that was found the
    slow way (UI changed), it's learned again."""

    OPEN = 0.75   # similarity at/above this: the map window is there
    CLOSED = 0.45  # below this while in map mode: it's gone

    def __init__(self, path: Path):
        self.path = path
        self.meta_path = path.with_suffix(".json")
        self.region: dict | None = None
        self.template: np.ndarray | None = None
        try:
            if path.exists() and self.meta_path.exists():
                self.region = json.loads(self.meta_path.read_text(encoding="utf-8"))
                data = np.fromfile(str(path), np.uint8)
                self.template = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
        except Exception:
            self.region = self.template = None

    @property
    def ready(self) -> bool:
        return self.template is not None and self.region is not None

    def score(self, grab) -> float | None:
        if not self.ready:
            return None
        return self.score_image(grab.grab(self.region))

    def score_image(self, strip_bgr: np.ndarray | None) -> float | None:
        """Same, for the strip already captured (from a bigger capture, see ScreenGrabber.grab_many)."""
        if not self.ready or strip_bgr is None:
            return None
        img = cv2.cvtColor(strip_bgr, cv2.COLOR_BGR2GRAY)
        if img.shape != self.template.shape:
            return None
        return float(cv2.matchTemplate(img, self.template, cv2.TM_CCOEFF_NORMED)[0, 0])

    def crop(self, screen_bgr: np.ndarray) -> np.ndarray | None:
        """The strip out of a full-screen capture."""
        if not self.ready:
            return None
        r = self.region
        return screen_bgr[int(r["y"]):int(r["y"]) + int(r["h"]), int(r["x"]):int(r["x"]) + int(r["w"])]

    def learn(self, screen_bgr: np.ndarray, viewport: tuple[float, float, float, float]) -> bool:
        vx0, vy0, vx1, _ = viewport
        sh, sw = screen_bgr.shape[:2]
        cx = (vx0 + vx1) / 2
        x, y, w, h = int(cx - 160), int(vy0 - 80), 320, 50
        if x < 0 or y < 0 or x + w > sw or y + h > sh:
            return False
        strip = cv2.cvtColor(screen_bgr[y:y + h, x:x + w], cv2.COLOR_BGR2GRAY)
        if float(strip.std()) < 12:  # flat area: nothing distinctive to recognise
            return False
        self.region, self.template = {"x": x, "y": y, "w": w, "h": h}, strip
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            cv2.imencode(".png", strip)[1].tofile(str(self.path))
            self.meta_path.write_text(json.dumps(self.region), encoding="utf-8")
        except OSError:
            pass  # still works for this session
        return True


def shift_view(view: MapView, locator: MapLocator, dx: float, dy: float) -> MapView:
    """Return a copy of `view` shifted by (dx, dy) screen pixels (used to cancel 1-frame DWM
    vblank lag during steady panning without mutating the tracker's anchor)."""
    M = view.fix.M.copy()
    M[:, 2] -= M[:, :2] @ np.array([dx, dy], np.float64)
    fix = Fix(M, view.fix.inliers, view.fix.matches)
    ww, wh = locator.work_size
    polygon = fix.apply_inverse([[0, 0], [ww, 0], [ww, wh], [0, wh]])
    return MapView(fix, polygon, view.viewport)


def layout_view_layer(view: MapView, locator: MapLocator, points, screen_w: int, screen_h: int,
                      label: str, color: str, style: str, margin: float = 4, cell: float = 7.0,
                      names=()) -> list[Marker]:
    """Food layer (e.g. fish spawns) on the map screen: the points in the map window. Zoomed out,
    spots of one kind pile on top of each other; only one per `cell` px is drawn (drawing thousands
    of overlapping markers costs a lot and shows nothing more). Zoomed in, every spot is drawn.
    `names`: one label per point (places), else every marker gets `label`."""
    pts = np.asarray(points, np.float64).reshape(-1, 2)
    if len(pts) == 0:
        return []
    scr = locator.full_to_minimap(view.fix, pts)
    vx0, vy0, vx1, vy1 = view.viewport
    x0, y0 = max(vx0, margin), max(vy0, margin)
    x1, y1 = min(vx1, screen_w - margin), min(vy1, screen_h - margin)
    idx = np.flatnonzero((scr[:, 0] >= x0) & (scr[:, 0] <= x1) & (scr[:, 1] >= y0) & (scr[:, 1] <= y1))
    if len(idx) and cell > 0:
        _, first = np.unique(np.floor(scr[idx] / cell).astype(np.int64), axis=0, return_index=True)
        idx = idx[np.sort(first)]
    return [Marker(float(scr[i, 0]), float(scr[i, 1]), color, names[i] if names else label, True, style=style)
            for i in idx]


def layout_view_markers(view: MapView, locator: MapLocator, quests: list[tuple],
                        screen_w: int, screen_h: int, margin: float = 4) -> list[Marker]:
    """quests: (name, colour, full-map points, full-map targets). Returns screen-space markers for the
    points that are on the visible part of the map."""
    poly = view.polygon.astype(np.float32).reshape(-1, 1, 2)
    vx0, vy0, vx1, vy1 = view.viewport
    out: list[Marker] = []
    for name, color, pts, tgts in quests:
        for arr, ring in ((pts, False), (tgts, True)):
            if arr is None or len(arr) == 0:
                continue
            scr = locator.full_to_minimap(view.fix, arr)  # full map -> screen (same maths as the minimap)
            for x, y in scr:
                if not (margin <= x <= screen_w - margin and margin <= y <= screen_h - margin):
                    continue
                if not (vx0 <= x <= vx1 and vy0 <= y <= vy1):
                    continue
                if cv2.pointPolygonTest(poly, (float(x), float(y)), False) < 0:
                    continue
                out.append(Marker(float(x), float(y), color, name, True, ring=ring))
    return out
