"""The control panel: everything the overlay can do, in one window (tray icon: click it).

Every switch calls the same App method the tray menu used to, so behaviour is the same; the panel
only shows the state (App calls `sync` whenever something changes) and adds a live status.
"""
from __future__ import annotations

import logging

import cv2
from PySide6.QtCore import QObject, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QApplication, QButtonGroup, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
                               QVBoxLayout, QWidget)

from . import applog
from . import config as C
from . import fishbuffs
from .layers import FOOD_GROUPS, available_kinds
from .locator import imread_any
from .markers import Marker, item_color
from .overlay import draw_marker
from .updates import local_data_date

log = logging.getLogger(__name__)

PROJECT_URL = "https://github.com/FluffyTeddyy/Fluffys-Path-of-Titans-Quest-Overlay"
BG, SIDE, CARD, LINE = "#121418", "#0c0e11", "#1a1d23", "#2a2e36"
TEXT, MUTED, ACCENT = "#ebe8e0", "#9aa0a9", "#d9b978"
GOOD, WARN = "#6fcf7f", "#e8b04a"

STYLE = f"""
QWidget#panel {{ background: {BG}; }}
QWidget {{ color: {TEXT}; font-family: "Segoe UI"; font-size: 10pt; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QFrame#sidebar {{ background: {SIDE}; border-right: 1px solid {LINE}; }}
QLabel#brand {{ font-size: 13pt; font-weight: 700; }}
QLabel#brandsub {{ color: {ACCENT}; font-size: 8pt; font-weight: 600; letter-spacing: 2px; }}
QLabel#version {{ color: {MUTED}; font-size: 8.5pt; }}
QPushButton#nav {{ text-align: left; padding: 9px 14px; border: none; border-radius: 8px; color: {MUTED};
                  font-size: 10.5pt; background: transparent; }}
QPushButton#nav:hover {{ background: #171a1f; color: {TEXT}; }}
QPushButton#nav:checked {{ background: #1d2026; color: {TEXT}; border-left: 3px solid {ACCENT}; }}
QLabel#title {{ font-size: 18pt; font-weight: 700; }}
QLabel#subtitle {{ color: {MUTED}; }}
QLabel#h2 {{ font-size: 11.5pt; font-weight: 700; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#small {{ color: {MUTED}; font-size: 9pt; }}
QFrame#card {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 12px; }}
QFrame#row {{ background: transparent; border: none; border-radius: 8px; }}
QFrame#row:hover {{ background: #20242b; }}
QFrame#sep {{ background: {LINE}; max-height: 1px; min-height: 1px; border: none; }}
QPushButton {{ background: #262a32; border: 1px solid #343944; border-radius: 8px; padding: 7px 14px; }}
QPushButton:hover {{ background: #2e333c; border-color: #434956; }}
QPushButton:pressed {{ background: #23272e; }}
QPushButton:disabled {{ color: #5d626b; background: #1d2026; border-color: #282c33; }}
QPushButton#primary {{ background: {ACCENT}; color: #16140f; border: none; font-weight: 700; }}
QPushButton#primary:hover {{ background: #e6c88b; }}
QPushButton#link {{ background: transparent; border: none; color: {ACCENT}; padding: 2px 0; text-align: left; }}
QPushButton#link:hover {{ color: #f0d79e; text-decoration: underline; }}
QPushButton#chip {{ background: #20242b; border: 1px solid #343944; border-radius: 15px; padding: 5px 12px 5px 8px;
                   color: {MUTED}; text-align: left; }}
QPushButton#chip:hover {{ border-color: #4a505c; color: {TEXT}; }}
QPushButton#chip:checked {{ background: #2d2a20; border: 1px solid {ACCENT}; color: {TEXT}; }}
QPushButton#chip:disabled {{ color: #4f545c; border-color: #262a31; background: #1a1d22; }}
QPushButton#seg {{ border-radius: 0; padding: 9px 10px; background: #20242b; border: 1px solid #343944; color: {MUTED}; }}
QPushButton#seg[pos="first"] {{ border-top-left-radius: 8px; border-bottom-left-radius: 8px; }}
QPushButton#seg[pos="last"] {{ border-top-right-radius: 8px; border-bottom-right-radius: 8px; }}
QPushButton#seg:checked {{ background: #2d2a20; border-color: {ACCENT}; color: {TEXT}; font-weight: 600; }}
QPushButton#mapcard {{ background: #20242b; border: 2px solid #2d3139; border-radius: 12px; padding: 0; }}
QPushButton#mapcard:hover {{ border-color: #4a505c; }}
QPushButton#mapcard:checked {{ border-color: {ACCENT}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 4px; }}
QScrollBar::handle:vertical {{ background: #343944; border-radius: 3px; min-height: 30px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QPlainTextEdit#log {{ background: #0d0f12; border: 1px solid {LINE}; border-radius: 10px; padding: 8px;
                      font-family: Consolas, "Cascadia Mono", monospace; font-size: 9pt; color: #c9cdd3;
                      selection-background-color: #4a4230; }}
QToolTip {{ background: #23272e; color: {TEXT}; border: 1px solid #3a3f49; padding: 4px; }}
"""


# ---------- small building blocks ----------
class Toggle(QAbstractButton):
    """An on/off switch."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(44, 24)

    def sizeHint(self) -> QSize:
        return QSize(44, 24)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on, enabled = self.isChecked(), self.isEnabled()
        track = QColor(ACCENT if on else "#3a3f48")
        if not enabled:
            track.setAlpha(90)
        p.setPen(Qt.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(0, 2, 44, 20), 10, 10)
        knob = QColor("#16140f" if on else "#cfd3d9")
        if not enabled:
            knob.setAlpha(120)
        p.setBrush(knob)
        p.drawEllipse(QPointF(33 if on else 11, 12), 7.5, 7.5)


def label(text: str, name: str = "", wrap: bool = False) -> QLabel:
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    w.setWordWrap(wrap)
    w.setTextInteractionFlags(Qt.NoTextInteraction)
    return w


def card() -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(18, 16, 18, 16)
    lay.setSpacing(6)
    return f, lay


def separator() -> QFrame:
    f = QFrame()
    f.setObjectName("sep")
    return f


class OptionRow(QFrame):
    """Title, a line explaining it, and a switch. Clicking anywhere on the row flips the switch."""

    def __init__(self, title: str, desc: str, on_change, icon: QPixmap | None = None):
        super().__init__()
        self.setObjectName("row")
        self.setCursor(Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(12)
        if icon is not None:
            ic = QLabel()
            ic.setPixmap(icon)
            ic.setFixedWidth(22)
            lay.addWidget(ic, 0, Qt.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(1)
        self.title = label(title, "h3")
        self.title.setStyleSheet("font-weight: 600;")
        text.addWidget(self.title)
        if desc:
            text.addWidget(label(desc, "small", wrap=True))
        lay.addLayout(text, 1)
        self.toggle = Toggle()
        self.toggle.toggled.connect(on_change)
        lay.addWidget(self.toggle, 0, Qt.AlignVCenter)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.toggle.isEnabled():
            self.toggle.toggle()

    def set(self, on: bool, enabled: bool = True) -> None:
        self.toggle.blockSignals(True)
        self.toggle.setChecked(bool(on))
        self.toggle.blockSignals(False)
        self.toggle.setEnabled(enabled)
        self.toggle.update()


def marker_icon(style: str, color: str, size: int = 20) -> QPixmap:
    """The overlay's own marker shape, for chips and legends."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    if style == "zone":
        p.setPen(QPen(QColor(120, 190, 255, 230), 1.5))
        p.setBrush(QColor(63, 169, 255, 120))
        p.drawRoundedRect(QRectF(2, 5, size - 4, size - 10), 5, 5)
    else:
        draw_marker(p, size / 2 - (2 if style == "fish" else 0), size / 2, Marker(0, 0, color, "", True, style=style),
                    size * 0.42, color, False)
    p.end()
    return pm


def dot_icon(color: str, size: int = 14) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(0, 0, 0, 200), 1.5))
    p.setBrush(QColor(color))
    p.drawEllipse(QRectF(1.5, 1.5, size - 3, size - 3))
    p.end()
    return pm


def page(title: str, subtitle: str) -> tuple[QScrollArea, QVBoxLayout]:
    body = QWidget()
    lay = QVBoxLayout(body)
    lay.setContentsMargins(28, 24, 28, 24)
    lay.setSpacing(14)
    lay.addWidget(label(title, "title"))
    if subtitle:
        lay.addWidget(label(subtitle, "subtitle", wrap=True))
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setWidget(body)
    return scroll, lay


def map_thumb(name: str, size: int = 220) -> QPixmap | None:
    """A small picture of the map (cached: decoding the 4096 px image takes a moment)."""
    src = C.map_image_path(name)
    if src is None:
        return None
    cache = C.CACHE_DIR / "map_thumbs" / f"{name}_{size}_{int(src.stat().st_mtime)}.png"
    if not cache.exists():
        img = imread_any(src)
        if img is None:
            return None
        cache.parent.mkdir(parents=True, exist_ok=True)
        for old in cache.parent.glob(f"{name}_{size}_*.png"):
            old.unlink(missing_ok=True)
        cv2.imencode(".png", cv2.resize(img, (size, size), interpolation=cv2.INTER_AREA))[1].tofile(str(cache))
    pm = QPixmap(str(cache))
    return None if pm.isNull() else pm


def rounded(pm: QPixmap, radius: float) -> QPixmap:
    out = QPixmap(pm.size())
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, pm.width(), pm.height()), radius, radius)
    p.setClipPath(path)
    p.drawPixmap(0, 0, pm)
    p.end()
    return out


def flow(widgets: list[QWidget], columns: int) -> QGridLayout:
    g = QGridLayout()
    g.setHorizontalSpacing(8)
    g.setVerticalSpacing(8)
    for i, w in enumerate(widgets):
        g.addWidget(w, i // columns, i % columns)
    for c in range(columns):
        g.setColumnStretch(c, 1)
    return g


class _LogBridge(QObject):
    """Log lines come from any thread; this hands them to the window's own thread."""
    line = Signal(str)


# ---------- the window ----------
class ControlPanel(QWidget):
    PAGES = ["Home", "Quests", "Food & water", "Fish buffs", "Map", "Settings", "Log", "About"]

    def __init__(self, app):
        super().__init__(None, Qt.Window)
        self.app = app
        self.setObjectName("panel")
        self.setWindowTitle("Path of Titans Quest Overlay")
        self.setWindowIcon(app.tray.icon())
        self.setStyleSheet(STYLE)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.resize(940, 680)
        self.setMinimumSize(800, 560)
        self._data_date = ("", 0.0)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._sidebar())
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        for build in (self._home, self._quests, self._food, self._buffs, self._maps, self._settings, self._log,
                      self._about):
            self.stack.addWidget(build())
        self.nav_buttons[0].setChecked(True)

        self.timer = QTimer(self)  # live status while the window is open
        self.timer.timeout.connect(self.sync_live)
        self.sync()

    # ----- navigation -----
    def _sidebar(self) -> QFrame:
        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(210)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(14, 20, 14, 16)
        lay.setSpacing(4)
        lay.addWidget(label("PATH OF TITANS", "brandsub"))
        lay.addWidget(label("Quest Overlay", "brand"))
        lay.addSpacing(16)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons = []
        for i, name in enumerate(self.PAGES):
            b = QPushButton(name.replace("&", "&&"))
            b.setObjectName("nav")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, i=i: self.stack.setCurrentIndex(i))
            self.nav_group.addButton(b, i)
            self.nav_buttons.append(b)
            lay.addWidget(b)
        lay.addStretch(1)
        self.side_status = label("", "small", wrap=True)
        lay.addWidget(self.side_status)
        lay.addWidget(label(f"Version {self.app_version()}", "version"))
        return side

    def show_page(self, name: str) -> None:
        i = self.PAGES.index(name)
        self.nav_buttons[i].setChecked(True)
        self.stack.setCurrentIndex(i)

    @staticmethod
    def app_version() -> str:
        try:
            return (C.ROOT / "VERSION").read_text(encoding="utf-8").strip()
        except OSError:
            return "?"

    def _keys(self) -> tuple[str, str]:
        cfg = self.app.cfg
        return (cfg.get("toggle_hotkey") or "no hotkey"), (cfg.get("refresh_hotkey") or "no hotkey")

    # ----- pages -----
    def _home(self) -> QWidget:
        f8, f9 = self._keys()
        scroll, lay = page("Home", "")
        status, sl = card()
        top = QHBoxLayout()
        self.status_dot = QLabel()
        top.addWidget(self.status_dot, 0, Qt.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.status_title = label("", "h2")
        self.status_title.setStyleSheet("font-size: 15pt; font-weight: 700;")
        self.status_text = label("", "muted", wrap=True)
        texts.addWidget(self.status_title)
        texts.addWidget(self.status_text)
        top.addLayout(texts, 1)
        sl.addLayout(top)
        btns = QHBoxLayout()
        self.refresh_btn = QPushButton(f"Refresh quests and map  ({f9})")
        self.refresh_btn.setObjectName("primary")
        self.refresh_btn.clicked.connect(self.app.refresh_quests)
        btns.addWidget(self.refresh_btn)
        b = QPushButton("What did it read?")
        b.clicked.connect(self.app.show_last_text)
        btns.addWidget(b)
        btns.addStretch(1)
        sl.addSpacing(6)
        sl.addLayout(btns)
        lay.addWidget(status)

        cols = QHBoxLayout()
        cols.setSpacing(14)
        quests, ql = card()
        ql.addWidget(label("Your active quests", "h2"))
        ql.addWidget(label("Read from the quest list in game. Each item gets its own marker colour.", "small", wrap=True))
        ql.addSpacing(4)
        self.quest_list = QVBoxLayout()
        self.quest_list.setSpacing(6)
        ql.addLayout(self.quest_list)
        ql.addStretch(1)
        cols.addWidget(quests, 3)

        quick, kl = card()
        kl.addWidget(label("Quick switches", "h2"))
        self.row_show = OptionRow(f"Show markers ({f8})", "Hide them for a clean screenshot.",
                                  lambda on: self.app.act_show.setChecked(on))
        self.row_map = OptionRow("On the in-game map too", "Markers on the big map while it's open.",
                                 self.app.set_map_screen_mode)
        self.row_nest_q = OptionRow("Nesting mode", "Every nest material on the map.", self.app.set_nesting_mode)
        self.row_water_q = OptionRow("Fresh water", "Lakes and rivers you can drink from.", self.app.set_fresh_water)
        for r in (self.row_show, self.row_map, self.row_nest_q, self.row_water_q):
            kl.addWidget(r)
        kl.addStretch(1)
        cols.addWidget(quick, 2)
        lay.addLayout(cols)

        data, dl = card()
        row = QHBoxLayout()
        txt = QVBoxLayout()
        txt.setSpacing(2)
        txt.addWidget(label("Quest data", "h2"))
        self.data_text = label("", "muted", wrap=True)
        txt.addWidget(self.data_text)
        row.addLayout(txt, 1)
        self.data_btn = QPushButton("Update now")
        self.data_btn.clicked.connect(lambda: self.app.run_data_update())
        row.addWidget(self.data_btn, 0, Qt.AlignVCenter)
        dl.addLayout(row)
        lay.addWidget(data)
        lay.addStretch(1)
        return scroll

    def _quests(self) -> QWidget:
        scroll, lay = page("Quests", "How quest markers are picked and shown.")
        c, cl = card()
        self.row_show_all = OptionRow("Show all quests", "Ignore the quest list in game and show every quest on the map. "
                                      "For browsing, or if your quest list can't be read.", self.app.set_show_all)
        self.row_underwater = OptionRow("Hide underwater items", "For dinosaurs that can't dive: leaves out items more "
                                        "than 2.5 m below the surface. Floating and shallow ones stay.",
                                        self.app.set_hide_underwater)
        self.row_nest = OptionRow("Nesting mode", "Every spawn of the seven nest materials, each with its own colour and "
                                  "shape. Turns on by itself while 'Finish Nest Construction' is in your quest list.",
                                  self.app.set_nesting_mode)
        self.row_all_spawns = OptionRow("In-game map: every spawn of items I still need", "Off: the big map shows the same "
                                        "as the minimap. On: every spawn anywhere, for planning a route (can be a lot "
                                        "of dots).", self.app.set_map_all_item_spawns)
        for i, r in enumerate((self.row_show_all, self.row_underwater, self.row_nest, self.row_all_spawns)):
            if i:
                cl.addWidget(separator())
            cl.addWidget(r)
        lay.addWidget(c)

        t, tl = card()
        tl.addWidget(label("Tools", "h2"))
        tl.addWidget(label("Check what was read, or add your own quest markers.", "small", wrap=True))
        row = QHBoxLayout()
        for text, fn in (("What did it read?", self.app.show_last_text),
                         ("Open quest log", lambda: QDesktopServices.openUrl(
                             QUrl.fromLocalFile(str(C.DATA_DIR / "quest_log.txt")))),
                         ("Quest editor", lambda: self.app.run_tool("tools.quest_editor"))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        tl.addLayout(row)
        lay.addWidget(t)
        lay.addStretch(1)
        return scroll

    def _food(self) -> QWidget:
        scroll, lay = page("Food & water", "Show where food and drinking water are, on the minimap and the in-game map, "
                           "whatever your quests. Each group has its own marker shape.")
        top, tl = card()
        self.row_water = OptionRow("Fresh water", "Every lake, pond and river you can drink from, as blue areas. Water "
                                   "joined to the sea is left out (salt water).", self.app.set_fresh_water,
                                   icon=marker_icon("zone", "#3fa9ff"))
        tl.addWidget(self.row_water)
        lay.addWidget(top)

        head = QHBoxLayout()
        head.addWidget(label("Food", "h2"))
        head.addStretch(1)
        self.food_count = label("", "small")
        head.addWidget(self.food_count)
        self.hide_food_btn = QPushButton("Hide all food")
        self.hide_food_btn.clicked.connect(lambda: self.app.set_layers(sorted(self.app.cfg.get("layers") or []), False))
        head.addWidget(self.hide_food_btn)
        lay.addLayout(head)

        self.food_chips: dict[str, QPushButton] = {}
        self.group_all: dict[str, OptionRow] = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)
        for i, g in enumerate(FOOD_GROUPS):
            c, cl = card()
            ids = [kid for kid, _ in g.items]
            row = OptionRow(g.name, "", lambda on, k=ids: self.app.set_layers(k, on), icon=marker_icon(g.style, g.color))
            row.title.setStyleSheet("font-weight: 700; font-size: 11pt;")
            self.group_all[g.name] = row
            cl.addWidget(row)
            chips = []
            for kid, text in g.items:
                chip = QPushButton(text.replace("&", "&&"))
                chip.setObjectName("chip")
                chip.setCheckable(True)
                chip.setCursor(Qt.PointingHandCursor)
                chip.setIcon(QIcon(marker_icon(g.style, item_color(kid) or g.color, 18)))
                chip.setIconSize(QSize(18, 18))
                chip.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
                chip.toggled.connect(lambda on, k=kid: self.app.set_layers([k], on))
                self.food_chips[kid] = chip
                chips.append(chip)
            cl.addLayout(flow(chips, 2))
            cl.addStretch(1)
            grid.addWidget(c, i // 2, i % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        lay.addStretch(1)
        return scroll

    def _buffs(self) -> QWidget:
        scroll, lay = page("Fish buffs", "Tick a fish and a reminder of its buff shows left of the minimap (and in the "
                           "in-game map's legend), e.g. \"Pike - Stamina recovery up\".")
        c, self.buff_lay = card()
        lay.addWidget(c)
        self.buff_rows: dict[str, OptionRow] = {}
        self._buff_ids: tuple = ()
        row = QHBoxLayout()
        self.hide_buffs_btn = QPushButton("Hide all fish buffs")
        self.hide_buffs_btn.clicked.connect(lambda: self.app.set_fish_buffs([]))
        row.addWidget(self.hide_buffs_btn)
        b = QPushButton("Edit buff values...")
        b.clicked.connect(self.app.edit_fish_buffs)
        row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addWidget(label("Only some numbers are known (from pathoftitans.wiki). 'Edit buff values' opens a file "
                            "where you can fill in the rest; then Settings > Reload.", "small", wrap=True))
        lay.addStretch(1)
        return scroll

    def _fill_buffs(self) -> None:
        buffs = fishbuffs.load()
        ids = tuple((b.id, b.text()) for b in buffs)
        if ids == self._buff_ids:
            return
        self._buff_ids = ids
        while self.buff_lay.count():
            item = self.buff_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.buff_rows = {}
        for i, b in enumerate(buffs):
            if i:
                self.buff_lay.addWidget(separator())
            what = b.text().split(" - ", 1)[-1]
            r = OptionRow(b.fish, what, lambda on, k=b.id: self.app.set_fish_buff(k, on),
                          icon=marker_icon("fish", "#4fc3ff"))
            self.buff_rows[b.id] = r
            self.buff_lay.addWidget(r)

    def _maps(self) -> QWidget:
        f9 = self._keys()[1]
        scroll, lay = page("Map", f"The overlay finds which map you're on by itself. Changed server? Press {f9}.")
        c, cl = card()
        self.row_auto = OptionRow("Detect the map automatically", "At start, and when you press "
                                  f"{f9}, it checks your minimap against all maps.", self.app.set_auto_detect)
        cl.addWidget(self.row_auto)
        lay.addWidget(c)
        lay.addWidget(label("Or pick one", "h2"))
        self.map_buttons: dict[str, QPushButton] = {}
        row = QHBoxLayout()
        row.setSpacing(14)
        self.map_group = QButtonGroup(self)
        self.map_group.setExclusive(True)
        maps = C.list_maps()
        for name in maps:
            b = QPushButton()
            b.setObjectName("mapcard")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumHeight(250)
            bl = QVBoxLayout(b)
            bl.setContentsMargins(10, 10, 10, 12)
            pic = QLabel()
            pic.setAlignment(Qt.AlignCenter)
            pic.setAttribute(Qt.WA_TransparentForMouseEvents)
            try:
                pm = map_thumb(name)
            except Exception:
                log.debug("map thumbnail failed", exc_info=True)
                pm = None
            if pm is not None:
                pic.setPixmap(rounded(pm.scaled(200, 200, Qt.KeepAspectRatio, Qt.SmoothTransformation), 8))
            bl.addWidget(pic)
            t = label(name.title(), "h2")
            t.setAlignment(Qt.AlignCenter)
            t.setAttribute(Qt.WA_TransparentForMouseEvents)
            bl.addWidget(t)
            b.clicked.connect(lambda _=False, n=name: self.pick_map(n))
            self.map_group.addButton(b)
            self.map_buttons[name] = b
            row.addWidget(b, 1)
        if not maps:
            row.addWidget(label("No map images yet: start the overlay again to download them.", "muted"))
        lay.addLayout(row)
        lay.addStretch(1)
        return scroll

    def pick_map(self, name: str) -> None:
        self.app.set_map(name)
        self.sync()

    def _settings(self) -> QWidget:
        f8, f9 = self._keys()
        scroll, lay = page("Settings", "")
        c, cl = card()
        cl.addWidget(label("Overlay", "h2"))
        self.row_map2 = OptionRow("Markers on the in-game map too", "Open the big map and your quest markers follow "
                                  "it as you pan and zoom.", self.app.set_map_screen_mode)
        self.row_stay = OptionRow("Stay on when I click another window", "As long as the game is still in view (e.g. "
                                  "you clicked something on another screen and went back to the game with a "
                                  "controller).", self.app.set_stay_when_game_visible)
        self.row_open_start = OptionRow("Open this panel when the overlay starts", "Off: it waits in the tray "
                                        "(bottom right) until you click its icon.", self.app.set_open_panel_at_start)
        cl.addWidget(self.row_map2)
        cl.addWidget(separator())
        cl.addWidget(self.row_stay)
        cl.addWidget(separator())
        cl.addWidget(self.row_open_start)
        lay.addWidget(c)

        s, sl = card()
        sl.addWidget(label("Update speed", "h2"))
        sl.addWidget(label("How often markers follow you. Faster is smoother and uses more CPU.", "small", wrap=True))
        seg = QHBoxLayout()
        seg.setSpacing(0)
        self.speed_buttons: dict[str, QPushButton] = {}
        self.speed_group = QButtonGroup(self)
        self.speed_group.setExclusive(True)
        for name, mm_fps, map_fps, note in C.SPEED_PRESETS:
            b = QPushButton(f"{name}\n{mm_fps}/s")
            b.setObjectName("seg")
            b.setProperty("pos", "first" if name == C.SPEED_PRESETS[0][0] else "last" if name == C.SPEED_PRESETS[-1][0] else "")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(f"Minimap {mm_fps} times a second, in-game map {map_fps} ({note})")
            b.clicked.connect(lambda _=False, a=mm_fps, m=map_fps: self.app.set_speed(a, m))
            self.speed_group.addButton(b)
            self.speed_buttons[name] = b
            seg.addWidget(b)
        sl.addLayout(seg)
        self.speed_note = label("", "small", wrap=True)
        sl.addWidget(self.speed_note)
        lay.addWidget(s)

        g, gl = card()
        gl.addWidget(label("Setup", "h2"))
        for i, (title, desc, text, fn) in enumerate((
            ("Desktop shortcut", "Opens the Alderon launcher and the overlay together; the overlay closes with the game.",
             "Make shortcut", self.app.make_game_shortcut),
            ("Start menu shortcut", "Starts the overlay on its own, with its icon (search \"PoT\" in the Start menu).",
             "Add to Start", self.app.make_start_menu_shortcut),
            ("Screen positions", "Only if markers look off (unusual HUD settings): mark the minimap and quest list once.",
             "Calibrate...", lambda: self.app.run_tool("tools.calibrate")),
            ("config.json", "Every setting, with comments. Changes apply after Reload.", "Edit...", self.app.edit_config),
            ("Reload", "Re-reads config.json, fish buff values and the quest data.", "Reload", self.app.restart),
        )):
            if i:
                gl.addWidget(separator())
            r = QHBoxLayout()
            r.setContentsMargins(0, 6, 0, 6)
            t = QVBoxLayout()
            t.setSpacing(1)
            tt = label(title)
            tt.setStyleSheet("font-weight: 600;")
            t.addWidget(tt)
            t.addWidget(label(desc, "small", wrap=True))
            r.addLayout(t, 1)
            b = QPushButton(text)
            b.clicked.connect(fn)
            r.addWidget(b, 0, Qt.AlignVCenter)
            gl.addLayout(r)
        lay.addWidget(g)
        lay.addWidget(label(f"Hotkeys: {f8} shows or hides the markers, {f9} re-reads your quests and checks the map. "
                            "Change them in config.json (toggle_hotkey, refresh_hotkey).", "small", wrap=True))
        lay.addStretch(1)
        return scroll

    def _log(self) -> QWidget:
        """What the console window used to show: the overlay's messages, live."""
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(12)
        lay.addWidget(label("Log", "title"))
        lay.addWidget(label("What the overlay is doing: updates, map found, quests read, problems. Saved in "
                            "data\\overlay.log; copy it into a problem report if something goes wrong.",
                            "subtitle", wrap=True))
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("log")
        self.log_view.setReadOnly(True)
        self.log_view.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.log_view.setMaximumBlockCount(3000)
        self.log_view.setPlainText("\n".join(applog.tail(400)))
        self.log_view.moveCursor(self.log_view.textCursor().MoveOperation.End)
        lay.addWidget(self.log_view, 1)
        row = QHBoxLayout()
        b = QPushButton("Copy all")
        b.clicked.connect(lambda: QApplication.clipboard().setText(self.log_view.toPlainText()))
        row.addWidget(b)
        b = QPushButton("Open log file")
        b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(applog.path()))))
        row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self._bridge = _LogBridge(self)
        self._bridge.line.connect(self._append_log)
        self._log_listener = self._bridge.line.emit
        applog.add_listener(self._log_listener)
        return body

    def _append_log(self, line: str) -> None:
        bar = self.log_view.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        self.log_view.appendPlainText(line)
        if at_end:
            bar.setValue(bar.maximum())

    def dispose(self) -> None:
        """Before the window is destroyed (the app is quitting): stop getting log lines and ticks."""
        applog.remove_listener(self._log_listener)
        self.timer.stop()

    def _about(self) -> QWidget:
        scroll, lay = page("About", "")
        c, cl = card()
        cl.addWidget(label(f"Path of Titans Quest Overlay {self.app_version()}", "h2"))
        cl.addWidget(label("Free and open source (MIT license). Updates itself each time it starts.", "muted", wrap=True))
        for text, url in (("Project page, downloads and help", PROJECT_URL),
                          ("Report a problem", PROJECT_URL + "/issues")):
            b = QPushButton(text + "  ↗")
            b.setObjectName("link")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
            cl.addWidget(b, 0, Qt.AlignLeft)
        lay.addWidget(c)
        d, dl = card()
        dl.addWidget(label("Data", "h2"))
        for text, url in (("Map and quest data from Potservers (potservers.net)", "https://potservers.net"),
                          ("Fresh water from VulnonaMAP by Coco.N (vulnona.com/game/map)", "https://vulnona.com/game/map/")):
            b = QPushButton(text + "  ↗")
            b.setObjectName("link")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
            dl.addWidget(b, 0, Qt.AlignLeft)
        dl.addWidget(label("Unofficial fan tool, not affiliated with or endorsed by Alderon Games. Path of Titans and "
                           "its game data and art belong to Alderon Games.", "small", wrap=True))
        lay.addWidget(d)
        lay.addStretch(1)
        return scroll

    # ----- state -----
    def sync(self) -> None:
        """Show the app's current settings (no signals: nothing is changed back)."""
        app, cfg = self.app, self.app.cfg
        on = set(cfg.get("layers") or [])
        self.row_show.set(not app.overlay.user_hidden)
        for r in (self.row_map, self.row_map2):
            r.set(cfg.get("map_screen_mode"))
        for r in (self.row_nest, self.row_nest_q):
            r.set(cfg.get("nesting_mode"))
        for r in (self.row_water, self.row_water_q):
            r.set(cfg.get("fresh_water"))
        self.row_show_all.set(cfg.get("show_all_quests"))
        self.row_underwater.set(cfg.get("hide_underwater"))
        self.row_all_spawns.set(cfg.get("map_all_item_spawns"))
        self.row_stay.set(cfg.get("stay_when_game_visible", True))
        self.row_open_start.set(cfg.get("open_panel_at_start", True))
        self.row_auto.set(cfg.get("auto_detect_map"))

        here = available_kinds(cfg.get("active_map", ""))
        for g in FOOD_GROUPS:
            ids = [kid for kid, _ in g.items]
            self.group_all[g.name].set(all(k in on for k in ids))
            for kid in ids:
                chip = self.food_chips[kid]
                chip.blockSignals(True)
                chip.setChecked(kid in on)
                chip.blockSignals(False)
                missing = bool(here) and kid not in here and kid not in on
                chip.setEnabled(not missing)
                chip.setToolTip("Not on this map" if missing else "")
        n = len(on)
        self.food_count.setText(f"{n} shown" if n else "")
        self.hide_food_btn.setEnabled(bool(on))

        self._fill_buffs()
        chosen = set(cfg.get("fish_buffs") or [])
        for k, r in self.buff_rows.items():
            r.set(k in chosen)
        self.hide_buffs_btn.setEnabled(bool(chosen))

        for name, b in self.map_buttons.items():
            b.setChecked(name == cfg.get("active_map"))

        current = C.speed_preset_name(cfg)
        self.speed_group.setExclusive(False)
        for name, b in self.speed_buttons.items():
            b.setChecked(name == current)
        self.speed_group.setExclusive(True)
        self.speed_note.setText(
            f"Custom from config.json: minimap {cfg['tracking_fps']:g}/s, in-game map {cfg['map_screen_fps']:g}/s."
            if current is None else
            f"Minimap {cfg['tracking_fps']:g} times a second, in-game map {cfg['map_screen_fps']:g}.")
        self.sync_live()

    def sync_live(self) -> None:
        """Status, active quests and quest data: things that change while you play."""
        app = self.app
        state = getattr(app.overlay, "state", None)
        mapname = (app.cfg.get("active_map") or "").title()
        f8, f9 = self._keys()
        if app.waiting_for_game:
            color, title, text = WARN, "Waiting for Path of Titans", "Click Play in the launcher: tracking starts by itself."
        elif app.tracker is None:
            color, title, text = WARN, "Not tracking", "Settings > Reload starts it again."
        elif app.overlay.user_hidden:
            color, title, text = MUTED, "Markers hidden", f"Press {f8} or the switch below to show them."
        elif getattr(app, "map_screen_open", False):
            color, title, text = GOOD, f"In-game map open ({mapname})", "Your markers are on the big map."
        elif state is not None and state.visible and state.tracking:
            color, title, text = GOOD, f"Tracking you on {mapname}", (state.status or "").capitalize()
        elif state is not None and state.visible:
            color, title, text = WARN, "Looking for your minimap", (state.status or "").capitalize() + \
                f". Changed server? Press {f9}."
        else:
            color, title, text = MUTED, "Waiting for the game window", "Markers show while Path of Titans is in view."
        self.status_dot.setPixmap(dot_icon(color, 16))
        self.status_title.setText(title)
        self.status_text.setText(text)
        self.side_status.setText(f"● {title}")
        self.side_status.setStyleSheet(f"color: {color};")

        legend = [it for it in (state.legend if state is not None and state.visible else []) if len(it) == 2]
        names = [(n, c) for n, c in legend] or [(n, "#d9d6cc") for n in app.active_names()]
        key = tuple(names)
        if key != getattr(self, "_quest_key", None):
            self._quest_key = key
            while self.quest_list.count():
                item = self.quest_list.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            if not names:
                self.quest_list.addWidget(label("None yet. Take a quest in game, or press "
                                                f"{f9} if one is missing.", "muted", wrap=True))
            for n, col in names:
                row = QWidget()
                rl = QHBoxLayout(row)
                rl.setContentsMargins(0, 0, 0, 0)
                rl.setSpacing(10)
                ic = QLabel()
                ic.setPixmap(dot_icon(col, 14))
                rl.addWidget(ic)
                rl.addWidget(label(n), 1)
                self.quest_list.addWidget(row)

        running = getattr(app, "_update_proc", None) is not None
        new = getattr(app, "data_update", "")
        if running:
            self.data_text.setText(f"Updating in the background: {app._update_progress or 'starting'}. Keep playing.")
            self.data_btn.setEnabled(False)
            self.data_btn.setText("Updating...")
        else:
            have = self._local_date()
            if new:
                self.data_text.setText(f"New quest data from {new[:10]} is out (yours: {have[:10] or 'unknown'}).")
                self.data_btn.setText("Update now")
                self.data_btn.setObjectName("primary")
            else:
                self.data_text.setText(f"From {have[:10]}. New data after game patches downloads by itself."
                                       if have else "New data after game patches downloads by itself.")
                self.data_btn.setText("Update now")
                self.data_btn.setObjectName("")
            self.data_btn.setEnabled(True)
            self.data_btn.style().unpolish(self.data_btn)
            self.data_btn.style().polish(self.data_btn)

    def _local_date(self) -> str:
        """The quest data's date (read again only when the quest files change)."""
        try:
            stamp = max((p.stat().st_mtime for p in C.QUESTS_DIR.glob("*.json")), default=0.0)
        except OSError:
            stamp = 0.0
        if stamp != self._data_date[1]:
            self._data_date = (local_data_date(), stamp)
        return self._data_date[0]

    # ----- window -----
    def showEvent(self, e):
        self.sync()
        self.timer.start(700)
        super().showEvent(e)

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)

    def closeEvent(self, e):
        if e.spontaneous():  # you clicked the window's X: just hide it, the overlay keeps running
            e.ignore()
            self.hide()
        else:  # the app is quitting (Qt closes every window first; refusing would cancel the quit)
            self.timer.stop()
            e.accept()

    def bring_up(self, page_name: str | None = None) -> None:
        if page_name:
            self.show_page(page_name)
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()
