"""Transparent, click-through, always-on-top windows: one over the minimap, one over the in-game map."""
from __future__ import annotations

import math
import time

import numpy as np

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from . import config as C
from .markers import Marker, OverlayState
from .winutil import exclude_from_capture

PAD = 48  # space around the minimap for edge arrows, labels and status text
LEGEND_W = 200  # extra space on the left for the quest legend

_FLAGS = (Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
          | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)


_TEXT_CACHE: dict[tuple, tuple[QImage, float, float]] = {}
_MARKER_CACHE: dict[tuple, tuple[QImage, float]] = {}
_CACHE_MAX = 512


def draw_text(p: QPainter, pos: QPointF, text: str, color: QColor) -> None:
    if not text:
        return
    f = p.font()
    key = (text, color.rgba(), f.family(), f.pointSize(), f.weight())
    hit = _TEXT_CACHE.get(key)
    if hit is None:
        path = QPainterPath()
        path.addText(QPointF(0.0, 0.0), f, text)
        br = path.boundingRect()
        pad = 3
        x0 = math.floor(br.left()) - pad
        y0 = math.floor(br.top()) - pad
        w = max(1, math.ceil(br.right()) + pad - x0)
        h = max(1, math.ceil(br.bottom()) + pad - y0)
        img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
        img.fill(0)
        ip = QPainter(img)
        ip.setRenderHint(QPainter.Antialiasing)
        ip.translate(-x0, -y0)
        ip.strokePath(path, QPen(QColor(0, 0, 0, 220), 3))
        ip.fillPath(path, color)
        ip.end()
        if len(_TEXT_CACHE) >= _CACHE_MAX:
            _TEXT_CACHE.clear()
        hit = (img, float(x0), float(y0))
        _TEXT_CACHE[key] = hit
    img, ox, oy = hit
    p.drawImage(QPointF(pos.x() + ox, pos.y() + oy), img)


def _draw_marker_shape(p: QPainter, x: float, y: float, style: str, ring: bool, r: float,
                       col: QColor, alpha: int) -> None:
    p.setPen(QPen(QColor(0, 0, 0, min(230, alpha)), 2))
    p.setBrush(col)
    if style == "fish":
        # A little fish: oval body, tail to the right. Never mistaken for a quest dot.
        p.setPen(QPen(QColor(0, 0, 0, min(230, alpha)), 1.5))
        p.drawEllipse(QPointF(x - r * 0.25, y), r * 0.9, r * 0.55)
        p.drawPolygon(QPolygonF([QPointF(x + r * 0.45, y), QPointF(x + r * 1.15, y - r * 0.55),
                                 QPointF(x + r * 1.15, y + r * 0.55)]))
        return
    if style:  # food layers: a small shape per food group, outlined thinly
        p.setPen(QPen(QColor(0, 0, 0, min(230, alpha)), 1.5))
        s = r * 0.8
        if style == "diamond":
            p.drawPolygon(QPolygonF([QPointF(x, y - s), QPointF(x + s, y), QPointF(x, y + s), QPointF(x - s, y)]))
        elif style == "triangle":
            p.drawPolygon(QPolygonF([QPointF(x, y - s), QPointF(x + s, y + s * 0.8), QPointF(x - s, y + s * 0.8)]))
        elif style == "square":
            p.drawRect(QRectF(x - s * 0.75, y - s * 0.75, s * 1.5, s * 1.5))
        elif style == "mushroom":
            path = QPainterPath()  # cap (half disc) on a short stem
            path.moveTo(x - s, y)
            path.arcTo(QRectF(x - s, y - s, 2 * s, 2 * s), 180, -180)
            path.closeSubpath()
            p.drawRect(QRectF(x - s * 0.3, y, s * 0.6, s * 0.7))
            p.drawPath(path)
        elif style == "leaf":
            path = QPainterPath()
            path.moveTo(x - s, y + s * 0.6)
            path.quadTo(x - s * 0.6, y - s, x + s, y - s * 0.6)
            path.quadTo(x + s * 0.6, y + s, x - s, y + s * 0.6)
            p.drawPath(path)
        elif style in ("star", "smallstar"):  # points of interest, landmarks
            outer = s * (1.35 if style == "star" else 1.05)
            p.drawPolygon(QPolygonF([QPointF(x + math.sin(i * math.pi / 5) * (outer if i % 2 == 0 else outer * 0.45),
                                             y - math.cos(i * math.pi / 5) * (outer if i % 2 == 0 else outer * 0.45))
                                     for i in range(10)]))
        elif style == "eye":  # lookouts: an eye with a dark pupil
            path = QPainterPath()
            path.moveTo(x - s * 1.2, y)
            path.quadTo(x, y - s * 1.3, x + s * 1.2, y)
            path.quadTo(x, y + s * 1.3, x - s * 1.2, y)
            p.drawPath(path)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(20, 30, 30, alpha))
            p.drawEllipse(QPointF(x, y), s * 0.36, s * 0.36)
        elif style == "player":  # party member: bold white ring + coloured fill, unmistakable
            p.setPen(QPen(QColor(0, 0, 0, min(230, alpha)), 2.5))
            p.setBrush(QColor(255, 255, 255, alpha))
            p.drawEllipse(QPointF(x, y), r * 1.15, r * 1.15)
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(x, y), r * 0.75, r * 0.75)
        else:  # "dot"
            p.drawEllipse(QPointF(x, y), s * 0.7, s * 0.7)
        return
    if ring:
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(x, y), r * 1.7, r * 1.7)
        p.setPen(QPen(col, 2.5))
        p.drawEllipse(QPointF(x, y), r * 1.7, r * 1.7)
    else:
        p.drawEllipse(QPointF(x, y), r, r)


def draw_marker(p: QPainter, x: float, y: float, m: Marker, r: float, default_color: str, label: bool,
                alpha: int = 255) -> None:
    col = QColor(m.color) if QColor.isValidColorName(m.color) else QColor(default_color)
    col.setAlpha(alpha)
    if m.inside:
        key = (m.style, bool(m.ring and not m.style), round(r, 2), col.rgba())
        hit = _MARKER_CACHE.get(key)
        if hit is None:
            half = math.ceil(r * 2.2) + 3
            size = half * 2
            img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
            img.fill(0)
            ip = QPainter(img)
            ip.setRenderHint(QPainter.Antialiasing)
            _draw_marker_shape(ip, float(half), float(half), m.style, bool(m.ring and not m.style), r, col, alpha)
            ip.end()
            if len(_MARKER_CACHE) >= _CACHE_MAX:
                _MARKER_CACHE.clear()
            hit = (img, float(half))
            _MARKER_CACHE[key] = hit
        img, half = hit
        p.drawImage(QPointF(x - half, y - half), img)
        if label and not m.style:
            draw_text(p, QPointF(x + r + 3, y + 4), m.label, col)
        return
    # Offscreen edge arrow (rotated per marker). Player arrows get a white halo so they stand out
    # from quest arrows even before reading the legend.
    ca, sa = math.cos(m.angle), math.sin(m.angle)
    scale = 1.15 if m.style == "player" else 1.0
    tip = QPointF(x + ca * r * 1.8 * scale, y + sa * r * 1.8 * scale)
    left = QPointF(x - sa * r * scale, y + ca * r * scale)
    right = QPointF(x + sa * r * scale, y - ca * r * scale)
    poly = QPolygonF([tip, left, right])
    if m.style == "player":
        p.setPen(QPen(QColor(0, 0, 0, min(230, alpha)), 4))
        p.setBrush(Qt.NoBrush)
        p.drawPolygon(poly)
        p.setPen(QPen(QColor(255, 255, 255, min(245, alpha)), 2))
        p.setBrush(col)
        p.drawPolygon(poly)
    else:
        p.setPen(QPen(QColor(0, 0, 0, min(230, alpha)), 2))
        p.setBrush(col)
        p.drawPolygon(poly)


NAMED_STYLES = ("star", "smallstar", "player")  # places & party members whose name is written next to them


def draw_names(p: QPainter, markers: list, dx: float, dy: float, r: float) -> list[str]:
    """Names of party members, points of interest and landmarks, right of their icon. A name that
    would overlap one already written is left out (zoomed out, they crowd together); party members
    go first, then points of interest, then landmarks. Returns the names written."""
    fm = p.fontMetrics()
    taken: list[QRectF] = []
    written: list[str] = []
    named = [m for m in markers if m.style in NAMED_STYLES and m.inside and m.label]
    right_edge = p.device().width() - 2 if p.device() else 1e9
    order = {"player": 0, "star": 1, "smallstar": 2}
    for m in sorted(named, key=lambda m: order.get(m.style, 3)):
        tw = fm.horizontalAdvance(m.label)
        x = m.x + dx + r * 1.2 + 3
        if x + tw > right_edge:  # no room on the right (screen or window edge): left of the star
            x = m.x + dx - r * 1.2 - 3 - tw
        pos = QPointF(x, m.y + dy + fm.ascent() / 2 - 1)
        box = QRectF(pos.x() - 2, pos.y() - fm.ascent() - 1, tw + 4, fm.height() + 2)
        if any(box.intersects(t) for t in taken):
            continue
        taken.append(box)
        col = QColor(m.color) if QColor.isValidColorName(m.color) else QColor(235, 235, 235)
        draw_text(p, pos, m.label, col)
        written.append(m.label)
    return written


ZONE_FILL = QColor(40, 150, 255, 85)
ZONE_EDGE = QColor(130, 210, 255, 190)


def draw_zones(p: QPainter, zones: list, dx: float = 0.0, dy: float = 0.0, clip: QPainterPath | None = None) -> None:
    """Fresh water: translucent blue areas with a light edge, under everything else."""
    if not zones:
        return
    path = QPainterPath()
    path.setFillRule(Qt.OddEvenFill)  # islands in a lake stay unfilled
    for z in zones:
        path.addPolygon(QPolygonF([QPointF(float(x) + dx, float(y) + dy) for x, y in z]))
        path.closeSubpath()
    p.save()
    if clip is not None:
        p.setClipPath(clip)
    p.setPen(QPen(ZONE_EDGE, 1.2))
    p.setBrush(ZONE_FILL)
    p.drawPath(path)
    p.restore()


def legend_icon(p: QPainter, x: float, y: float, entry: tuple, r: float) -> None:
    """Legend entries are (name, colour) for quests or (name, colour, style) for layers."""
    style = entry[2] if len(entry) > 2 else ""
    if style == "zone":  # a little patch of fresh water
        p.setPen(QPen(ZONE_EDGE, 1.2))
        p.setBrush(QColor(40, 150, 255, 150))
        p.drawRoundedRect(QRectF(x - r, y - r * 0.7, 2 * r, 1.4 * r), 3, 3)
        return
    draw_marker(p, x, y, Marker(x, y, entry[1], entry[0], True, style=style), r, entry[1], False)


class _ClickThroughWindow(QWidget):
    def __init__(self):
        super().__init__(None, _FLAGS)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)

    def showEvent(self, event):
        super().showEvent(event)
        # Hide our markers from screen capture, so they never confuse the matcher (or show in OBS).
        exclude_from_capture(int(self.winId()))


class Overlay(_ClickThroughWindow):
    """Sits over the minimap."""

    def __init__(self, cfg: dict, monitor: dict):
        super().__init__()
        self.cfg = cfg
        self.state = OverlayState()
        self.user_hidden = False
        self.notes: list[tuple] = []  # fish buff lines, under the legend
        self._legend_rows = 0
        self.apply_geometry(cfg, monitor)

    def _left_width(self) -> int:
        """Room left of the minimap: the legend's column, wider if a fish buff line needs it."""
        w = LEGEND_W if self.cfg.get("show_legend") else 0
        if self.notes:
            fm = QFontMetrics(QFont("Segoe UI", 9, QFont.DemiBold))
            w = max(w, max(fm.horizontalAdvance(n[0]) for n in self.notes) + 40)
        return w

    def apply_geometry(self, cfg: dict, monitor: dict) -> None:
        self.cfg, self.monitor = cfg, monitor
        mm = cfg["minimap"]
        self.mm_w, self.mm_h = int(mm["w"]), int(mm["h"])
        left = self._left_width()
        # (ox, oy): where the minimap's top-left corner is inside this window.
        self.ox, self.oy = PAD + left, PAD
        rows = self._legend_rows + len(self.notes)
        self.setGeometry(
            monitor["left"] + int(mm["x"]) - self.ox,
            monitor["top"] + int(mm["y"]) - self.oy,
            self.mm_w + 2 * PAD + left,
            max(self.mm_h + 2 * PAD + 24, self.oy + 18 * (rows + 1) + 16),  # taller for a long list
        )
        self.update()

    def set_notes(self, notes: list[tuple]) -> None:
        """Fish buff lines: (text, colour, style)."""
        self.notes = list(notes)
        self.apply_geometry(self.cfg, self.monitor)
        self.update()

    def set_state(self, state: OverlayState) -> None:
        self.state = state
        rows = len(state.legend) if self.cfg.get("show_legend") else 0
        if rows != self._legend_rows:
            self._legend_rows = rows
            self.apply_geometry(self.cfg, self.monitor)
            self._painted = None
        # Repaint only when something visible changed (a marker moved half a pixel or more, an
        # arrow turned, text changed): standing still, that's most frames.
        key = (state.visible, state.tracking, state.status, tuple(state.legend),
               tuple((m.color, m.style, m.ring, m.inside, m.label) for m in state.markers),
               tuple(len(z) for z in state.zones))
        pos = np.array([(m.x, m.y) for m in state.markers] + [(m.angle * 40, 0) for m in state.markers]
                       + [tuple(z[0]) for z in state.zones] + [tuple(z[len(z) // 2]) for z in state.zones],
                       np.float64).reshape(-1, 2)
        last = getattr(self, "_painted", None)
        if (last is None or last[0] != key or last[1].shape != pos.shape
                or (len(pos) and float(np.max(np.abs(last[1] - pos))) >= 0.5)):
            self._painted = (key, pos)
            self.update()

    def flash(self, text: str, ms: int = 3000) -> None:
        """Show a short message under the minimap (e.g. "quests refreshed") for a few seconds."""
        self._flash = (text, time.monotonic() + ms / 1000)
        self.update()
        QTimer.singleShot(ms + 50, self.update)

    def paintEvent(self, event):
        st = self.state
        flash = getattr(self, "_flash", None)
        has_flash = bool(flash and time.monotonic() < flash[1])
        if self.user_hidden or (not st.visible and not has_flash):
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = float(self.cfg["marker_radius"])
        p.setFont(QFont("Segoe UI", 8, QFont.DemiBold))

        if st.visible:
            if st.zones:  # fresh water, kept inside the round minimap
                clip = QPainterPath()
                if self.cfg["minimap"].get("shape", "circle") == "circle":
                    clip.addEllipse(QRectF(self.ox, self.oy, self.mm_w, self.mm_h))
                else:
                    clip.addRect(QRectF(self.ox, self.oy, self.mm_w, self.mm_h))
                draw_zones(p, st.zones, self.ox, self.oy, clip)

            # Always-on layers (fish...) underneath, a bit smaller, so quest & party markers stay on top.
            for m in st.markers:
                if m.style and m.style != "player":
                    draw_marker(p, m.x + self.ox, m.y + self.oy, m, r * 0.9, self.cfg["default_marker_color"],
                                False, alpha=225)
            draw_names(p, st.markers, self.ox, self.oy, r * 0.9)
            for m in st.markers:
                if not m.style:
                    draw_marker(p, m.x + self.ox, m.y + self.oy, m, r, self.cfg["default_marker_color"],
                                self.cfg["show_labels"])
            for m in st.markers:
                if m.style == "player":
                    draw_marker(p, m.x + self.ox, m.y + self.oy, m, r * 1.05, self.cfg["default_marker_color"],
                                False, alpha=255)

        if has_flash:
            draw_text(p, QPointF(self.ox, self.oy + self.mm_h + 16), flash[0], QColor(255, 220, 90))
        elif st.visible and self.cfg["show_status"] and st.status:
            colr = QColor(120, 230, 120) if st.tracking else QColor(200, 200, 200)
            draw_text(p, QPointF(self.ox, self.oy + self.mm_h + 16), st.status, colr)

        legend = list(st.legend) if st.visible and self.cfg.get("show_legend") else []
        if st.visible and (legend or self.notes):
            p.setFont(QFont("Segoe UI", 9, QFont.DemiBold))
            fm = p.fontMetrics()
            right = self.ox - 10  # right-aligned against the minimap's left edge
            y = self.oy + 18
            for entry in legend:
                text = fm.elidedText(entry[0], Qt.ElideRight, LEGEND_W - 30)
                tw = fm.horizontalAdvance(text)
                draw_text(p, QPointF(right - tw, y + 4), text, QColor(235, 235, 235))
                legend_icon(p, right - tw - 10, y, entry, r * 0.9)
                y += 18
            if legend and self.notes:
                y += 6
            for entry in self.notes:  # fish buffs: "Pike - Stamina recovery up"
                text = fm.elidedText(entry[0], Qt.ElideRight, self.ox - PAD - 30)
                tw = fm.horizontalAdvance(text)
                draw_text(p, QPointF(right - tw, y + 4), text, QColor(170, 225, 255))
                legend_icon(p, right - tw - 14, y, entry, r * 0.75)
                y += 18
        p.end()


class MapScreenOverlay(_ClickThroughWindow):
    """Covers the in-game map window while it is open. Hidden the rest of the time, so an overlay
    window never sits over the game during normal play."""

    def __init__(self, cfg: dict, monitor: dict):
        super().__init__()
        self.cfg = cfg
        self.monitor = monitor
        self.state = OverlayState()
        self.user_hidden = False
        self.notes: list[tuple] = []  # fish buff lines, added to the legend box
        self._ox = 0
        self._oy = 0
        self._win_rect: tuple[int, int, int, int] | None = None
        self._map_opacity = 1.0
        self._fade_target = 1.0
        self._fade_t = 0.0
        self._fade_timer = QTimer(self)
        self._fade_timer.setInterval(16)
        self._fade_timer.timeout.connect(self._on_fade_tick)
        self.apply_geometry(cfg, monitor)

    def apply_geometry(self, cfg: dict, monitor: dict) -> None:
        self.cfg, self.monitor = cfg, monitor
        self._ox = self._oy = 0
        self._win_rect = (monitor["left"], monitor["top"], monitor["width"], monitor["height"])
        self.setGeometry(*self._win_rect)

    def _fit_viewport(self, clip: tuple[float, float, float, float] | None) -> bool:
        """Size this window to the map viewport (with a small pad for edge markers) instead of the
        whole monitor, cutting Windows layered-window upload cost roughly in half."""
        m = self.monitor
        ox = oy = 0
        rect = (m["left"], m["top"], m["width"], m["height"])
        if clip is not None:
            pad = 16
            cx0 = max(0, int(math.floor(clip[0])) - pad)
            cy0 = max(0, int(math.floor(clip[1])) - pad)
            cx1 = min(m["width"], int(math.ceil(clip[2])) + pad)
            cy1 = min(m["height"], int(math.ceil(clip[3])) + pad)
            if cx1 - cx0 > 32 and cy1 - cy0 > 32:
                ox, oy = cx0, cy0
                rect = (m["left"] + ox, m["top"] + oy, cx1 - ox, cy1 - oy)
        if rect == self._win_rect:
            return False
        self._ox, self._oy, self._win_rect = ox, oy, rect
        self.setGeometry(*rect)
        return True

    def set_notes(self, notes: list[tuple]) -> None:
        self.notes = list(notes)
        if self.isVisible():
            self.update()

    def _on_fade_tick(self) -> None:
        now = time.monotonic()
        dt_ms = max(1.0, (now - self._fade_t) * 1000.0)
        self._fade_t = now
        out_ms, in_ms = C.fade_speed_ms(self.cfg.get("map_fade_speed"))
        fading_out = self._fade_target < self._map_opacity
        dur = out_ms if fading_out else in_ms
        if dur <= 0:
            self._map_opacity = self._fade_target
            self._fade_timer.stop()
        else:
            step = dt_ms / dur
            nxt = self._map_opacity - step if fading_out else self._map_opacity + step
            if (fading_out and nxt <= self._fade_target) or (not fading_out and nxt >= self._fade_target):
                self._map_opacity = self._fade_target
                self._fade_timer.stop()
            else:
                self._map_opacity = nxt
        self.update()

    def sync_fade_cfg(self) -> None:
        """Apply live changes to map_fade_on_move / map_fade_speed."""
        if not self.cfg.get("map_fade_on_move", True):
            self._fade_timer.stop()
            if self._map_opacity != 1.0 or self._fade_target != 1.0:
                self._map_opacity = self._fade_target = 1.0
                if self.isVisible():
                    self.update()

    def set_state(self, state: OverlayState) -> None:
        # The map often sits still while it's open: if no marker moved a pixel or more since the
        # last repaint, skip repainting. With lots of food shown that's thousands of shapes saved.
        kinds = (state.visible, state.map_moving, tuple(state.legend),
                 tuple((m.color, m.style, m.ring, m.label if m.style in NAMED_STYLES else "") for m in state.markers),
                 tuple(len(z) for z in state.zones), state.clip is None)
        # Zones move with the map as a whole: one corner of each tells whether they moved.
        pos = np.array([(m.x, m.y) for m in state.markers] + [tuple(z[0]) for z in state.zones]
                       + [state.legend_pos or (0, 0)]
                       + ([tuple(state.clip[:2]), tuple(state.clip[2:])] if state.clip else [(0, 0), (0, 0)]),
                       np.float64)
        last = getattr(self, "_painted", None)
        changed = (last is None or last[0] != kinds or last[1].shape != pos.shape
                   or float(np.max(np.abs(last[1] - pos))) >= 1.0)
        if state.visible and self._fit_viewport(state.clip):
            changed = True
        if changed:
            self._painted = (kinds, pos)
        self.state = state
        show = state.visible and not self.user_hidden
        fade_on = bool(self.cfg.get("map_fade_on_move", True))
        if show and fade_on:
            target = 0.0 if state.map_moving else 1.0
            self._fade_target = target
            out_ms, in_ms = C.fade_speed_ms(self.cfg.get("map_fade_speed"))
            dur = out_ms if target < self._map_opacity else in_ms
            if dur <= 0:
                self._fade_timer.stop()
                if self._map_opacity != target:
                    self._map_opacity = target
                    changed = True
            elif abs(self._map_opacity - target) > 0.01 and not self._fade_timer.isActive():
                self._fade_t = time.monotonic()
                self._fade_timer.start()
        else:
            self._fade_timer.stop()
            if self._map_opacity != 1.0 or self._fade_target != 1.0:
                self._map_opacity = self._fade_target = 1.0
                changed = True
        if show and not self.isVisible():
            self.show()
        elif not show and self.isVisible():
            self.hide()
        if changed:
            self.update()

    def paintEvent(self, event):
        st = self.state
        if self.user_hidden or not st.visible:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = float(self.cfg["marker_radius"]) + 1
        p.setFont(QFont("Segoe UI", 9, QFont.DemiBold))
        dx, dy = -float(self._ox), -float(self._oy)
        if self._map_opacity > 0.01:
            clip = None
            if st.clip:
                clip = QPainterPath()
                x0, y0, x1, y1 = st.clip
                clip.addRect(QRectF(x0 + dx, y0 + dy, x1 - x0, y1 - y0))
            p.save()
            if self._map_opacity < 0.99:
                p.setOpacity(self._map_opacity)
            if st.zones:  # fresh water, kept inside the map window
                draw_zones(p, st.zones, dx, dy, clip=clip)
            if clip is not None:
                p.setClipPath(clip)
            # Always-on layers (fish...) first, smaller and fainter: there can be hundreds on the big map.
            for m in st.markers:
                if m.style and m.style != "player":
                    draw_marker(p, m.x + dx, m.y + dy, m, r * 0.8, self.cfg["default_marker_color"], False, alpha=175)
            draw_names(p, st.markers, dx, dy, r * 0.8)
            for m in st.markers:
                if not m.style:
                    draw_marker(p, m.x + dx, m.y + dy, m, r, self.cfg["default_marker_color"], self.cfg["show_labels"])
            for m in st.markers:
                if m.style == "player":
                    draw_marker(p, m.x + dx, m.y + dy, m, r * 1.1, self.cfg["default_marker_color"], False, alpha=255)
            p.restore()
        legend = list(st.legend) if self.cfg.get("show_legend") else []
        if legend or self.notes:
            # Small boxed legend in the map window's top-left corner; fish buffs at the bottom.
            fm = p.fontMetrics()
            gap = 6 if legend and self.notes else 0
            box_w = max(fm.horizontalAdvance(e[0]) for e in legend + self.notes) + 44
            box_h = 18 * (len(legend) + len(self.notes)) + 12 + gap
            if st.legend_pos:
                x0, y0 = st.legend_pos[0] + dx, st.legend_pos[1] + dy
            else:
                x0, y0 = 24.0, self.height() - box_h - 24.0
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawRoundedRect(QRectF(x0, y0, box_w, box_h), 6, 6)
            y = y0 + 16
            for entry in legend:
                legend_icon(p, x0 + 14, y - 4, entry, r * 0.8)
                draw_text(p, QPointF(x0 + 26, y), entry[0], QColor(235, 235, 235))
                y += 18
            y += gap
            for entry in self.notes:
                legend_icon(p, x0 + 12, y - 4, entry, r * 0.7)
                draw_text(p, QPointF(x0 + 26, y), entry[0], QColor(170, 225, 255))
                y += 18
        p.end()
