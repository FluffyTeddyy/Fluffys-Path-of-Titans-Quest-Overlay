"""The control panel: everything the overlay can do, in one window (tray icon: click it).

Every switch calls the same App method the tray menu used to, so behaviour is the same; the panel
only shows the state (App calls `sync` whenever something changes) and adds a live status.
"""
from __future__ import annotations

import logging
import time
from functools import lru_cache

import cv2
from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QApplication, QButtonGroup, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy,
                               QStackedWidget, QVBoxLayout, QWidget)

from . import applog
from . import config as C
from . import fishbuffs, updates
from .layers import FOOD_GROUPS, LOOKOUT_KIND, POI_KIND, available_kinds, place_counts
from .locator import imread_any
from .markers import Marker, item_color
from .overlay import draw_marker
from .updates import local_data_date

log = logging.getLogger(__name__)

PROJECT_URL = "https://github.com/FluffyTeddyy/Fluffys-Path-of-Titans-Quest-Overlay"
# About page: what "Check for updates" found (updates.app_version_state).
VERSION_TEXT = {
    "start": "Restart the overlay to install a new version now instead of at the next start. "
             "You can keep the game running; the markers are back in a few seconds.",
    "checking": "Checking GitHub for a new version…",
    "new": "Version {new} is out (you have {mine}). Click Restart and update to install it now. "
           "You can keep the game running; the markers are back in a few seconds.",
    "current": "You have the newest version ({mine}).",
    "off": "Version {new} is out (you have {mine}), but updates are turned off "
           "(\"check_for_app_updates\" in config.json), so a restart won't install it.",
    "git": "Version {new} is out (you have {mine}). This copy is a git checkout: update it with git pull.",
    "no_zip": "Version {new} is out (you have {mine}), but not for this edition yet. Try again later.",
    "error": "Couldn't reach GitHub ({error}). Check your internet connection and try again.",
}
BG, SIDE, CARD, LINE = "#121418", "#0c0e11", "#1a1d23", "#2a2e36"
TEXT, MUTED, ACCENT = "#ebe8e0", "#9aa0a9", "#d9b978"
GOOD, WARN = "#6fcf7f", "#e8b04a"
# Headings in Bahnschrift (comes with Windows 10 and 11): square, sign-like letters for a game tool.
# Body text stays Segoe UI. Sizes: 22 pt titles, 16 brand, 13 headings, 10 body, 9 small print.
DISPLAY = '"Bahnschrift SemiBold", "Segoe UI"'

STYLE = f"""
QWidget#panel {{ background: {BG}; }}
QWidget {{ color: {TEXT}; font-family: "Segoe UI"; font-size: 10pt; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QFrame#sidebar {{ background: {SIDE}; border-right: 1px solid {LINE}; }}
QLabel#brand {{ font-family: {DISPLAY}; font-size: 16pt; }}
QLabel#version {{ color: {MUTED}; font-size: 9pt; }}
QPushButton#nav {{ text-align: left; padding: 9px 14px; border: none; border-radius: 6px; color: {MUTED};
                  font-size: 10.5pt; background: transparent; }}
QPushButton#nav:hover {{ background: #171a1f; color: {TEXT}; }}
QPushButton#nav:checked {{ background: #1d2026; color: {TEXT}; border-left: 3px solid {ACCENT}; }}
QLabel#title {{ font-family: {DISPLAY}; font-size: 22pt; }}
QLabel#subtitle {{ color: {MUTED}; }}
QLabel#h2 {{ font-family: {DISPLAY}; font-size: 13pt; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#small {{ color: {MUTED}; font-size: 9pt; }}
QFrame#card {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 10px; }}
QFrame#section {{ background: transparent; border: none; border-top: 1px solid {LINE}; }}
QFrame#row {{ background: transparent; border: none; border-radius: 6px; }}
QFrame#row:hover {{ background: #1b1e24; }}
QFrame#sep {{ background: #20242b; max-height: 1px; min-height: 1px; border: none; }}
QPushButton {{ background: #262a32; border: 1px solid #343944; border-radius: 6px; padding: 7px 14px; }}
QPushButton:hover {{ background: #2e333c; border-color: #434956; }}
QPushButton:pressed {{ background: #23272e; }}
QPushButton:disabled {{ color: #5d626b; background: #1d2026; border-color: #282c33; }}
QPushButton#primary {{ background: {ACCENT}; color: #16140f; border: none; font-weight: 700; }}
QPushButton#primary:hover {{ background: #e6c88b; }}
QPushButton#link {{ background: transparent; border: none; color: {ACCENT}; padding: 2px 0; text-align: left; }}
QPushButton#link:hover {{ color: #f0d79e; text-decoration: underline; }}
QPushButton#chip {{ background: #20242b; border: 1px solid #343944; border-radius: 15px; padding: 5px 10px 5px 8px;
                   color: {MUTED}; text-align: left; }}
QPushButton#chip:hover {{ border-color: #4a505c; color: {TEXT}; }}
QPushButton#chip:checked {{ background: #2d2a20; border: 1px solid {ACCENT}; color: {TEXT}; }}
QPushButton#chip:disabled {{ color: #4f545c; border-color: #262a31; background: #1a1d22; }}
QPushButton#seg {{ border-radius: 0; padding: 9px 10px; background: #20242b; border: 1px solid #343944; color: {MUTED}; }}
QPushButton#seg[pos="first"] {{ border-top-left-radius: 6px; border-bottom-left-radius: 6px; }}
QPushButton#seg[pos="last"] {{ border-top-right-radius: 6px; border-bottom-right-radius: 6px; }}
QPushButton#seg:checked {{ background: #2d2a20; border-color: {ACCENT}; color: {TEXT}; font-weight: 600; }}
QPushButton#mapcard {{ background: #20242b; border: 2px solid #2d3139; border-radius: 10px; padding: 0; }}
QPushButton#mapcard:hover {{ border-color: #4a505c; }}
QPushButton#mapcard:checked {{ border-color: {ACCENT}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 4px; }}
QScrollBar::handle:vertical {{ background: #343944; border-radius: 3px; min-height: 30px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 4px; }}
QScrollBar::handle:horizontal {{ background: #343944; border-radius: 3px; min-width: 30px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QAbstractScrollArea::corner {{ background: transparent; }}
QPlainTextEdit#log {{ background: #0d0f12; border: 1px solid {LINE}; border-radius: 8px; padding: 8px;
                      font-family: Consolas, "Cascadia Mono", monospace; font-size: 9pt; color: #c9cdd3;
                      selection-background-color: #4a4230; }}
QLineEdit {{ background: #0d0f12; border: 1px solid {LINE}; border-radius: 8px; padding: 6px 10px;
             color: {TEXT}; selection-background-color: #4a4230; }}
QLineEdit:focus {{ border-color: {ACCENT}; }}
QToolTip {{ background: #23272e; color: {TEXT}; border: 1px solid #3a3f49; padding: 4px; }}
QPushButton:focus, QPushButton#nav:focus, QPushButton#chip:focus, QPushButton#seg:focus,
QPushButton#mapcard:focus {{ border: 1px solid {ACCENT}; }}
QPushButton#primary:focus {{ border: 2px solid #f6e7c4; }}
QPushButton#link:focus {{ color: #f0d79e; text-decoration: underline; }}
"""
# (Buttons take focus from Tab only, not from clicks: the outline shows where the keyboard is.)


# ---------- small building blocks ----------
class Toggle(QAbstractButton):
    """An on/off switch."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setFixedSize(48, 28)  # the switch, and room for the keyboard-focus ring around it

    def sizeHint(self) -> QSize:
        return QSize(48, 28)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on, enabled = self.isChecked(), self.isEnabled()
        track = QColor(ACCENT if on else "#3a3f48")
        if not enabled:
            track.setAlpha(90)
        p.setPen(Qt.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(2, 4, 44, 20), 10, 10)
        knob = QColor("#16140f" if on else "#cfd3d9")
        if not enabled:
            knob.setAlpha(120)
        p.setBrush(knob)
        p.drawEllipse(QPointF(35 if on else 13, 14), 7.5, 7.5)
        if self.hasFocus():
            p.setPen(QPen(QColor("#f6e7c4"), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(0.75, 2.75, 46.5, 22.5), 11.25, 11.25)


def sentence(text: str | None) -> str:
    """A status line as a sentence: first letter up (the rest as it is), one full stop at the end,
    e.g. "loading map riparia..." -> "Loading map riparia..." (no fourth dot)."""
    text = (text or "").strip()
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else text + "."


def label(text: str, name: str = "", wrap: bool = False) -> QLabel:
    w = QLabel(text)
    w.setTextFormat(Qt.PlainText)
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


def section(title: str = "", note: str = "") -> tuple[QFrame, QVBoxLayout]:
    """A group of settings on the page itself: a rule above, a heading, then its rows (no box)."""
    f = QFrame()
    f.setObjectName("section")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(0, 14, 0, 2)
    lay.setSpacing(4)
    if title:
        lay.addWidget(label(title, "h2"))
    if note:
        lay.addWidget(label(note, "small", wrap=True))
    if title or note:
        lay.addSpacing(4)
    return f, lay


def add_rows(lay: QVBoxLayout, widgets) -> None:
    """Widgets one under another, a thin line between each."""
    for i, w in enumerate(widgets):
        if i:
            lay.addWidget(separator())
        lay.addWidget(w)


def clear(lay) -> None:
    while lay.count():
        item = lay.takeAt(0)
        if item.widget():
            item.widget().hide()  # gone now, not only once Qt gets round to deleting it
            item.widget().deleteLater()


def link_button(text: str, url: str) -> QPushButton:
    b = QPushButton(text + "  \u2197")
    b.setObjectName("link")
    b.setCursor(Qt.PointingHandCursor)
    b.clicked.connect(lambda _=False: QDesktopServices.openUrl(QUrl(url)))
    return b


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
        self.desc = label(desc, "small", wrap=True) if desc else None
        if self.desc is not None:
            text.addWidget(self.desc)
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


def page(title: str, subtitle: str) -> tuple[QScrollArea, QVBoxLayout]:
    body = QWidget()
    lay = QVBoxLayout(body)
    lay.setContentsMargins(28, 24, 28, 24)
    lay.setSpacing(14)
    if title:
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
    if not C.is_safe_map_name(name):
        return None
    src = C.map_image_path(name)
    if src is None:
        return None
    cache = C.CACHE_DIR / "map_thumbs" / f"{name}_{size}_{src.parent.name}_{int(src.stat().st_mtime)}.png"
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


@lru_cache(maxsize=16)
def status_map(name: str, color: str, live: bool, size: int = 124) -> QPixmap:
    """Home's status picture: the current map, framed in the status colour. In full colour while it
    tracks you; grey and dimmed while it waits or searches."""
    out = QPixmap(size, size)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    inner = QRectF(2, 2, size - 4, size - 4)
    path = QPainterPath()
    path.addRoundedRect(inner, 9, 9)
    p.fillPath(path, QColor(CARD))
    try:
        pm = map_thumb(name) if name else None
    except Exception:
        log.debug("map thumbnail failed", exc_info=True)
        pm = None
    if pm is not None:
        img = pm.toImage()
        if not live:
            img = img.convertToFormat(QImage.Format_Grayscale8)
        p.setClipPath(path)
        p.drawImage(inner, img)
        if not live:
            p.fillRect(inner, QColor(12, 14, 17, 120))
        p.setClipping(False)
    p.setPen(QPen(QColor(color), 2))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(QRectF(1, 1, size - 2, size - 2), 10, 10)
    p.end()
    return out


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
    PAGES = ["Home", "Quests", "Food & water", "Places", "Fish buffs", "Map", "Party", "Settings", "Log", "About"]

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
        self._quest_key = None
        self._party_key = None
        self._party_notice: tuple[str, float] | None = None

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._sidebar())
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        for build in (self._home, self._quests, self._food, self._places, self._buffs, self._maps, self._party,
                      self._settings, self._log, self._about):
            self.stack.addWidget(build())
        self.nav_buttons[0].setChecked(True)
        for b in self.findChildren(QPushButton):
            b.setFocusPolicy(Qt.TabFocus)  # a click doesn't leave a focus outline behind; Tab does
        self.setFocusPolicy(Qt.ClickFocus)
        self.setFocus()  # the window holds focus when it opens, so no outline shows before Tab is pressed

        self.timer = QTimer(self)  # live status while the window is open
        self.timer.timeout.connect(self.sync_live)

    # ----- navigation -----
    def _sidebar(self) -> QFrame:
        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(210)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(14, 20, 14, 16)
        lay.setSpacing(4)
        lay.addWidget(label("Quest Overlay", "brand"))
        lay.addWidget(label("for Path of Titans", "small"))
        lay.addSpacing(18)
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
        lay.addWidget(label(f"Version {C.app_version()}", "version"))
        return side

    def show_page(self, name: str) -> None:
        i = self.PAGES.index(name)
        self.nav_buttons[i].setChecked(True)
        self.stack.setCurrentIndex(i)

    def _keys(self) -> tuple[str, str]:
        cfg = self.app.cfg
        return (cfg.get("toggle_hotkey") or "no hotkey"), (cfg.get("refresh_hotkey") or "no hotkey")

    # ----- pages -----
    def _home(self) -> QWidget:
        f8, f9 = self._keys()
        scroll, lay = page("", "")
        # The status leads, with the map it's on: in colour while it tracks you, dimmed while it waits.
        hero = QHBoxLayout()
        hero.setSpacing(22)
        self.status_map = QLabel()
        self.status_map.setFixedSize(124, 124)
        hero.addWidget(self.status_map, 0, Qt.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(4)
        self.status_title = label("", "title", wrap=True)
        self.status_text = label("", "muted", wrap=True)
        texts.addWidget(self.status_title)
        texts.addWidget(self.status_text)
        texts.addSpacing(10)
        btns = QHBoxLayout()
        self.refresh_btn = QPushButton(f"Refresh quests and map  ({f9})")
        self.refresh_btn.setObjectName("primary")
        self.refresh_btn.clicked.connect(self.app.refresh_quests)
        btns.addWidget(self.refresh_btn)
        b = QPushButton("What did it read?")
        b.clicked.connect(self.app.show_last_text)
        btns.addWidget(b)
        btns.addStretch(1)
        texts.addLayout(btns)
        texts.addStretch(1)
        hero.addLayout(texts, 1)
        lay.addLayout(hero)
        lay.addSpacing(6)

        cols = QHBoxLayout()
        cols.setSpacing(28)
        quests, ql = section("Your quests", "Read from the quest list in game, in their marker colours.")
        self.quest_list = QVBoxLayout()
        self.quest_list.setSpacing(8)
        ql.addLayout(self.quest_list)
        ql.addStretch(1)
        cols.addWidget(quests, 3)

        quick, kl = section("Quick switches")
        self.row_show = OptionRow(f"Show markers ({f8})", "Hide them for a clean screenshot.",
                                  lambda on: self.app.act_show.setChecked(on))
        self.row_map = OptionRow("On the in-game map too", "Markers on the big map while it's open.",
                                 self.app.set_map_screen_mode)
        self.row_nest_q = OptionRow("Nesting mode", "Every nest material on the map.", self.app.set_nesting_mode)
        self.row_water_q = OptionRow("Fresh water", "Lakes and rivers you can drink from.", self.app.set_fresh_water)
        self.row_poi_q = OptionRow("Points of interest", "Named places, with their names.",
                                   self.app.set_points_of_interest)
        self.row_lookout_q = OptionRow("Lookouts", "Lookout trees to climb.", self.app.set_lookouts)
        add_rows(kl, (self.row_show, self.row_map, self.row_nest_q, self.row_water_q, self.row_poi_q,
                      self.row_lookout_q))
        kl.addStretch(1)
        cols.addWidget(quick, 2)
        lay.addLayout(cols)

        data, dl = section()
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
        c, cl = section("Markers")
        self.row_show_all = OptionRow("Show all quests", "Ignore the quest list in game and show every quest on the map. "
                                      "For browsing, or if your quest list can't be read.", self.app.set_show_all)
        self.row_underwater = OptionRow("Hide underwater items", "For dinosaurs that can't dive: leaves out items more "
                                        "than 2.5 m below the surface. Floating and shallow ones stay.",
                                        self.app.set_hide_underwater)
        self.row_nest = OptionRow("Nesting mode", "Every spawn of the seven nest materials, each with its own colour and "
                                  "shape. Turns on by itself while 'Finish Nest Construction' is in your quest list.",
                                  self.app.set_nesting_mode)
        self.row_all_spawns = OptionRow("Every spawn on the in-game map", "Off: the big map shows what the minimap "
                                        "shows. On: every spawn of the items you still need, anywhere on the map, for "
                                        "planning a route (can be a lot of dots).", self.app.set_map_all_item_spawns)
        add_rows(cl, (self.row_show_all, self.row_underwater, self.row_nest, self.row_all_spawns))
        lay.addWidget(c)

        t, tl = section("Tools", "Check what was read, or add your own quest markers.")
        row = QHBoxLayout()
        for text, fn in (("What did it read?", self.app.show_last_text),
                         ("Open quest log", self._open_quest_log),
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
        top, tl = section("Water")
        self.row_water = OptionRow("Fresh water", "Every lake, pond and river you can drink from, as blue areas. Water "
                                   "joined to the sea is left out (salt water).", self.app.set_fresh_water,
                                   icon=marker_icon("zone", "#3fa9ff"))
        tl.addWidget(self.row_water)
        lay.addWidget(top)

        food, fl = section()
        head = QHBoxLayout()
        head.addWidget(label("Food", "h2"))
        head.addStretch(1)
        self.food_count = label("", "small")
        head.addWidget(self.food_count)
        self.hide_food_btn = QPushButton("Hide all food")
        self.hide_food_btn.clicked.connect(lambda: self.app.set_layers(sorted(self.app.cfg.get("layers") or []), False))
        head.addWidget(self.hide_food_btn)
        fl.addLayout(head)
        lay.addWidget(food)

        self.food_chips: dict[str, QPushButton] = {}
        self.group_all: dict[str, OptionRow] = {}
        self._food_cards: list[QFrame] = []
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)
        for g in FOOD_GROUPS:
            c, cl = card()
            cl.setContentsMargins(14, 16, 14, 16)  # a little narrower: two side by side at the usual size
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
            self._food_cards.append(c)
        lay.addLayout(grid)
        lay.addStretch(1)
        self._food_grid, self._food_scroll, self._food_cols = grid, scroll, 0
        self._place_food_cards(2)
        scroll.viewport().installEventFilter(self)  # narrow window: one column of food cards
        return scroll

    def _place_food_cards(self, cols: int) -> None:
        if cols == self._food_cols:
            return
        self._food_cols = cols
        for c in self._food_cards:
            self._food_grid.removeWidget(c)
        for i, c in enumerate(self._food_cards):
            self._food_grid.addWidget(c, i // cols, i % cols)
        self._food_grid.setColumnStretch(0, 1)
        self._food_grid.setColumnStretch(1, 1 if cols == 2 else 0)

    def _fit_food_cards(self) -> None:
        """Two columns of food cards when they fit side by side, else one (no sideways scrolling)."""
        m = self._food_scroll.widget().layout().contentsMargins()
        def widest(cards):
            return max((c.minimumSizeHint().width() for c in cards), default=0)
        need = (widest(self._food_cards[0::2]) + widest(self._food_cards[1::2])
                + self._food_grid.horizontalSpacing() + m.left() + m.right())
        self._place_food_cards(2 if self._food_scroll.viewport().width() >= need else 1)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize and hasattr(self, "_food_scroll") and obj is self._food_scroll.viewport():
            self._fit_food_cards()
        return super().eventFilter(obj, event)

    def _places(self) -> QWidget:
        scroll, lay = page("Places", "Named places and lookouts, on the minimap and the in-game map. From Potservers' "
                           "map data, which comes with the quest data.")
        c, cl = section("Show")
        self.row_poi = OptionRow("Points of interest", "A gold star with the name of each named area, and a small star "
                                 "with the name of each landmark you can discover inside them. Names that would "
                                 "overlap another one are left out.", self.app.set_points_of_interest,
                                 icon=marker_icon(POI_KIND.style, POI_KIND.color))
        self.row_lookout = OptionRow("Lookouts", "An eye on every lookout tree you can climb.", self.app.set_lookouts,
                                     icon=marker_icon(LOOKOUT_KIND.style, LOOKOUT_KIND.color))
        add_rows(cl, (self.row_poi, self.row_lookout))
        self.places_count = label("", "small", wrap=True)
        cl.addWidget(self.places_count)
        lay.addWidget(c)
        lay.addStretch(1)
        return scroll

    def _buffs(self) -> QWidget:
        scroll, lay = page("Fish buffs", "Switch a fish on and a reminder of its buff shows left of the minimap (and in the "
                           "in-game map's legend), e.g. \"Pike - Stamina recovery up\".")
        c, self.buff_lay = section()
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
        clear(self.buff_lay)
        self.buff_rows = {b.id: OptionRow(b.fish, b.text().split(" - ", 1)[-1],
                                          lambda on, k=b.id: self.app.set_fish_buff(k, on),
                                          icon=marker_icon("fish", "#4fc3ff")) for b in buffs}
        add_rows(self.buff_lay, self.buff_rows.values())

    def _open_quest_log(self) -> None:
        p = C.DATA_DIR / "quest_log.txt"
        if not p.exists():
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("# Quest log — OCR quest changes appear here while Path of Titans is running.\n",
                             encoding="utf-8")
            except OSError as e:
                self.app._warn("PoT Quest Overlay", f"Could not create {p.name}:\n{e}")
                return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))

    def _maps(self) -> QWidget:
        f9 = self._keys()[1]
        scroll, lay = page("Map", "")
        self.map_subtitle = label(f"The overlay finds which map you're on by itself. Changed server? Press {f9}.",
                                  "subtitle", wrap=True)
        lay.addWidget(self.map_subtitle)
        c, cl = section()
        self.row_auto = OptionRow("Detect the map automatically", "At start, and when you press "
                                  f"{f9}, it checks your minimap against all maps.", self.app.set_auto_detect)
        cl.addWidget(self.row_auto)
        lay.addWidget(c)
        pick, pl = section("Or pick one")
        lay.addWidget(pick)
        self.map_buttons: dict[str, QPushButton] = {}
        self.map_group = QButtonGroup(self)
        self.map_group.setExclusive(True)
        maps = C.list_maps()
        cards: list[QWidget] = []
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
            t = label(C.map_display_name(name), "h2")
            t.setAlignment(Qt.AlignCenter)
            t.setAttribute(Qt.WA_TransparentForMouseEvents)
            bl.addWidget(t)
            b.clicked.connect(lambda _=False, n=name: self.pick_map(n))
            self.map_group.addButton(b)
            self.map_buttons[name] = b
            cards.append(b)
        if cards:
            grid = flow(cards, 2 if len(cards) > 3 else len(cards))
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(14)
            lay.addLayout(grid)
        else:
            lay.addWidget(label("No map images yet: start the overlay again to download them.", "muted"))
        lay.addStretch(1)
        return scroll

    def pick_map(self, name: str) -> None:
        self.app.set_map(name)  # the panel syncs when the tray menu is rebuilt

    def _party(self) -> QWidget:
        scroll, lay = page("Party", "Share your live map position with friends using a short room code. "
                           "Friends on the same map show on your minimap and in-game map.")
        c, cl = section("Room")
        name_row = QHBoxLayout()
        name_row.setSpacing(10)
        name_row.addWidget(label("Your name", "small"))
        self.party_name_edit = QLineEdit()
        self.party_name_edit.setPlaceholderText("Player")
        self.party_name_edit.setMaxLength(24)
        self.party_name_edit.editingFinished.connect(lambda: self.app.set_party_name(self.party_name_edit.text()))
        name_row.addWidget(self.party_name_edit, 1)
        cl.addLayout(name_row)

        code_row = QHBoxLayout()
        code_row.setSpacing(8)
        code_row.addWidget(label("Room code", "small"))
        self.party_code_edit = QLineEdit()
        self.party_code_edit.setPlaceholderText("e.g. REX-K7M4P2")
        self.party_code_edit.setMaxLength(24)
        self.party_code_edit.returnPressed.connect(self._join_party_clicked)
        code_row.addWidget(self.party_code_edit, 1)
        self.party_join_btn = QPushButton("Join")
        self.party_join_btn.setObjectName("primary")
        self.party_join_btn.clicked.connect(self._join_party_clicked)
        self.party_create_btn = QPushButton("Create room")
        self.party_create_btn.clicked.connect(self._create_party_clicked)
        self.party_copy_btn = QPushButton("Copy code")
        self.party_copy_btn.clicked.connect(self._copy_party_code)
        self.party_leave_btn = QPushButton("Leave")
        self.party_leave_btn.clicked.connect(self.app.leave_party)
        for b in (self.party_join_btn, self.party_create_btn, self.party_copy_btn, self.party_leave_btn):
            b.setCursor(Qt.PointingHandCursor)
            code_row.addWidget(b)
        cl.addLayout(code_row)

        self.party_status_lbl = label("Not in a party", "small", wrap=True)
        cl.addWidget(self.party_status_lbl)
        lay.addWidget(c)

        m, ml = section("Friends in room", "Only players on the same map are drawn on your overlay.")
        self.party_list = QVBoxLayout()
        self.party_list.setSpacing(6)
        ml.addLayout(self.party_list)
        lay.addWidget(m)
        lay.addStretch(1)
        return scroll

    def _create_party_clicked(self) -> None:
        code = self.app.create_party(self.party_name_edit.text())
        self.party_code_edit.setText(code)
        QApplication.clipboard().setText(code)
        msg = f"Room {code} created (code copied to clipboard)"
        self._party_notice = (msg, time.monotonic() + 2.5)
        self.party_status_lbl.setText(msg)

    def _join_party_clicked(self) -> None:
        self._party_notice = None
        self.app.join_party(self.party_code_edit.text(), self.party_name_edit.text())

    def _copy_party_code(self) -> None:
        code = self.app.party_code or self.party_code_edit.text().strip()
        if code:
            QApplication.clipboard().setText(code)
            msg = f"Copied {code} to clipboard"
            self._party_notice = (msg, time.monotonic() + 2.5)
            self.party_status_lbl.setText(msg)

    def _settings(self) -> QWidget:
        f8, f9 = self._keys()
        scroll, lay = page("Settings", "")
        c, cl = section("Overlay")
        self.row_map2 = OptionRow("Markers on the in-game map too", "Open the big map and your quest markers follow "
                                  "it as you pan and zoom.", self.app.set_map_screen_mode)
        self.row_map_fade = OptionRow("Fade markers while moving the map", "Hides markers on the in-game map while "
                                      "you drag or zoom, then fades them back in when the map stops.",
                                      self.app.set_map_fade_on_move)
        self.row_stay = OptionRow("Stay on when I click another window", "As long as the game is still in view (e.g. "
                                  "you clicked something on another screen and went back to the game with a "
                                  "controller).", self.app.set_stay_when_game_visible)
        self.row_open_start = OptionRow("Open this panel when the overlay starts", "Off: it waits in the tray "
                                        "(bottom right) until you click its icon.", self.app.set_open_panel_at_start)
        self.row_quit_tray = OptionRow("Quit to tray", "Closing this panel keeps the overlay running in the tray "
                                       "(bottom right); right-click its icon and pick Quit to stop it. Off: "
                                       "closing this panel quits the overlay.", self.app.set_quit_to_tray)
        add_rows(cl, (self.row_map2, self.row_map_fade))
        fade_row = QHBoxLayout()
        fade_row.setContentsMargins(10, 4, 10, 8)
        fade_lbl = label("Fade speed", "small")
        fade_row.addWidget(fade_lbl)
        fade_row.addSpacing(12)
        fade_seg = QHBoxLayout()
        fade_seg.setSpacing(0)
        self.fade_buttons: dict[str, QPushButton] = {}
        self.fade_group = QButtonGroup(self)
        self.fade_group.setExclusive(True)
        last_fade = len(C.FADE_SPEED_PRESETS) - 1
        for i, (pid, pname, out_ms, in_ms) in enumerate(C.FADE_SPEED_PRESETS):
            b = QPushButton(pname)
            b.setObjectName("seg")
            b.setProperty("pos", "first" if i == 0 else "last" if i == last_fade else "")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip("Switch immediately with no fade" if out_ms == 0
                         else f"Fade out {out_ms} ms, fade in {in_ms} ms")
            b.clicked.connect(lambda _=False, s=pid: self.app.set_map_fade_speed(s))
            self.fade_group.addButton(b)
            self.fade_buttons[pid] = b
            fade_seg.addWidget(b)
        fade_row.addLayout(fade_seg, 1)
        cl.addLayout(fade_row)
        cl.addWidget(separator())
        add_rows(cl, (self.row_stay, self.row_open_start, self.row_quit_tray))
        lay.addWidget(c)

        s, sl = section("Update speed", "How often markers follow you. Faster is smoother and uses more CPU.")
        seg = QHBoxLayout()
        seg.setSpacing(0)
        self.speed_buttons: dict[str, QPushButton] = {}
        self.speed_group = QButtonGroup(self)
        self.speed_group.setExclusive(True)
        last = len(C.SPEED_PRESETS) - 1
        for i, (name, mm_fps, map_fps, note) in enumerate(C.SPEED_PRESETS):
            b = QPushButton(f"{name}\n{mm_fps}/s")
            b.setObjectName("seg")
            b.setProperty("pos", "first" if i == 0 else "last" if i == last else "")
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

        g, gl = section("Setup")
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
            r.setContentsMargins(10, 6, 10, 6)  # lined up with the switch rows above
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
        self.settings_hotkeys_lbl = label(
            f"Hotkeys: {f8} shows or hides the markers, {f9} re-reads your quests and checks the map. "
            "Change them in config.json (toggle_hotkey, refresh_hotkey).", "small", wrap=True)
        lay.addWidget(self.settings_hotkeys_lbl)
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
        c, cl = section(f"Path of Titans Quest Overlay {C.app_version()}")
        cl.addWidget(label("Free and open source (MIT license). Updates itself each time it starts.", "muted", wrap=True))
        for text, url in (("Project page, downloads and help", PROJECT_URL),
                          ("Report a problem", PROJECT_URL + "/issues")):
            cl.addWidget(link_button(text, url), 0, Qt.AlignLeft)
        cl.addWidget(separator())
        r = QHBoxLayout()
        self.version_status = label(VERSION_TEXT["start"], "small", wrap=True)
        r.addWidget(self.version_status, 1)
        self.check_button = QPushButton("Check for updates")
        self.check_button.clicked.connect(self._check_version)
        r.addWidget(self.check_button, 0, Qt.AlignVCenter)
        self.restart_button = QPushButton("Restart")
        self.restart_button.setToolTip("Close the overlay and start it again (a new version installs on the way)")
        self.restart_button.clicked.connect(self.app.restart_app)
        r.addWidget(self.restart_button, 0, Qt.AlignVCenter)
        cl.addLayout(r)
        self._version_checker = updates.AppVersionChecker(self)
        self._version_checker.done.connect(self._version_checked)
        lay.addWidget(c)
        d, dl = section("Data")
        for text, url in (("Map and quest data from Potservers (potservers.net)", "https://potservers.net"),
                          ("Fresh water from VulnonaMAP by Coco.N (vulnona.com/game/map)", "https://vulnona.com/game/map/")):
            dl.addWidget(link_button(text, url), 0, Qt.AlignLeft)
        dl.addWidget(label("Unofficial fan tool, not affiliated with or endorsed by Alderon Games. Path of Titans and "
                           "its game data and art belong to Alderon Games.", "small", wrap=True))
        lay.addWidget(d)
        lay.addStretch(1)
        return scroll

    def _check_version(self) -> None:
        self.check_button.setEnabled(False)
        self.version_status.setText(VERSION_TEXT["checking"])
        self._version_checker.check(self.app.cfg)

    def _version_checked(self, state: str, newest: str, error: str) -> None:
        self.check_button.setEnabled(True)
        newest = newest.lstrip("v")
        self.version_status.setText(VERSION_TEXT[state].format(new=newest, mine=C.app_version(), error=error))
        self.restart_button.setText("Restart and update" if state == "new" else "Restart")

    # ----- state -----
    def sync(self) -> None:
        """Show the app's current settings (no signals: nothing is changed back)."""
        app, cfg = self.app, self.app.cfg
        on = set(cfg.get("layers") or [])
        self.row_show.set(not app.overlay.user_hidden)
        for r in (self.row_map, self.row_map2):
            r.set(cfg.get("map_screen_mode"))
        map_on = bool(cfg.get("map_screen_mode", True))
        fade_on = bool(cfg.get("map_fade_on_move", True))
        self.row_map_fade.set(fade_on, enabled=map_on)
        fade_speed = str(cfg.get("map_fade_speed") or "normal").strip().lower()
        self.fade_group.setExclusive(False)
        for pid, b in self.fade_buttons.items():
            b.setChecked(pid == fade_speed)
            b.setEnabled(map_on and fade_on)
        self.fade_group.setExclusive(True)
        for r in (self.row_nest, self.row_nest_q):
            r.set(cfg.get("nesting_mode"))
        for r in (self.row_water, self.row_water_q):
            r.set(cfg.get("fresh_water"))
        for r in (self.row_poi, self.row_poi_q):
            r.set(cfg.get("points_of_interest"))
        for r in (self.row_lookout, self.row_lookout_q):
            r.set(cfg.get("lookouts"))
        self.places_count.setText(self._places_text(cfg.get("active_map", "")))
        self.row_show_all.set(cfg.get("show_all_quests"))
        self.row_underwater.set(cfg.get("hide_underwater"))
        self.row_all_spawns.set(cfg.get("map_all_item_spawns"))
        self.row_stay.set(cfg.get("stay_when_game_visible", True))
        self.row_open_start.set(cfg.get("open_panel_at_start", True))
        self.row_quit_tray.set(cfg.get("quit_to_tray", False))
        self.row_auto.set(cfg.get("auto_detect_map"))
        f8, f9 = self._keys()
        self.refresh_btn.setText(f"Refresh quests and map  ({f9})")
        self.row_show.title.setText(f"Show markers ({f8})")
        self.map_subtitle.setText(f"The overlay finds which map you're on by itself. Changed server? Press {f9}.")
        if self.row_auto.desc is not None:
            self.row_auto.desc.setText(f"At start, and when you press {f9}, it checks your minimap against all maps.")
        self.settings_hotkeys_lbl.setText(
            f"Hotkeys: {f8} shows or hides the markers, {f9} re-reads your quests and checks the map. "
            "Change them in config.json (toggle_hotkey, refresh_hotkey).")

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

        if not self.party_name_edit.hasFocus():
            self.party_name_edit.setText(str(cfg.get("party_name") or ""))
        in_party = bool(app.party_code)
        if in_party and not self.party_code_edit.hasFocus():
            self.party_code_edit.setText(app.party_code)
        self.party_copy_btn.setEnabled(in_party)
        self.party_leave_btn.setEnabled(in_party)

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

    @staticmethod
    def _places_text(map_name: str) -> str:
        """How many places the active map has, so an empty layer isn't a mystery."""
        if not map_name:
            return ""
        label_name = C.map_display_name(map_name)
        n = place_counts(map_name)
        if not any(n.values()):
            return f"No places for {label_name} yet: they come with the next quest data update."
        text = (f"On {label_name}: {n.get('poi', 0)} points of interest, {n.get('landmark', 0)} landmarks "
                f"and {n.get('lookout_tree', 0)} lookouts.")
        if not n.get("lookout_tree"):
            text += " Potservers lists no lookouts on this map yet."
        return text

    def sync_live(self) -> None:
        """Status, active quests and quest data: things that change while you play."""
        app = self.app
        state = app.overlay.state
        mapname = C.map_display_name(app.cfg.get("active_map") or "")
        f8, f9 = self._keys()
        if app.waiting_for_game:
            color, title, text = WARN, "Waiting for Path of Titans", "Click Play in the launcher: tracking starts by itself."
        elif app.tracker is None:
            color, title, text = WARN, "Not tracking", "Settings > Reload starts it again."
        elif app.overlay.user_hidden:
            color, title, text = MUTED, "Markers hidden", f"Press {f8} or the switch below to show them."
        elif app.map_screen_open:
            color, title, text = GOOD, f"In-game map open ({mapname})", "Your markers are on the big map."
        elif state.visible and state.tracking:
            color, title, text = GOOD, f"Tracking you on {mapname}", sentence(state.status)
        elif state.visible:
            color, title, text = WARN, "Looking for your minimap", \
                " ".join(filter(None, (sentence(state.status), f"Changed server? Press {f9}.")))
        else:
            color, title, text = MUTED, "Waiting for the game window", "Markers show while Path of Titans is in view."
        self.status_map.setPixmap(status_map(app.cfg.get("active_map") or "", color, color == GOOD))
        self.status_title.setText(title)
        self.status_text.setText(text)
        self.side_status.setText(f"● {title}")
        self.side_status.setStyleSheet(f"color: {color};")

        legend = [it for it in (state.legend if state.visible else []) if len(it) == 2]
        names = [(n, c) for n, c in legend] or [(n, "#d9d6cc") for n in app.active_names()]
        key = tuple(names)
        if key != self._quest_key:
            self._quest_key = key
            clear(self.quest_list)
            if not names:
                self.quest_list.addWidget(label("None yet. Take a quest in game, or press "
                                                f"{f9} if one is missing.", "muted", wrap=True))
            for n, col in names:
                row = QWidget()
                rl = QHBoxLayout(row)
                rl.setContentsMargins(0, 0, 0, 0)
                rl.setSpacing(10)
                ic = QLabel()
                ic.setPixmap(marker_icon("", col, 16))
                rl.addWidget(ic)
                rl.addWidget(label(n), 1)
                self.quest_list.addWidget(row)

        if self._party_notice and time.monotonic() < self._party_notice[1]:
            self.party_status_lbl.setText(self._party_notice[0])
        else:
            self._party_notice = None
            self.party_status_lbl.setText(app.party_status)
        pkey = (bool(app.party_code), tuple((m.id, m.name, m.map, m.color, m.x is not None) for m in app.party_members))
        if pkey != self._party_key:
            self._party_key = pkey
            clear(self.party_list)
            if not app.party_members:
                msg = ("Waiting for friends to join with your room code." if app.party_code
                       else "Create a room or enter a friend's room code above.")
                self.party_list.addWidget(label(msg, "muted", wrap=True))
            for m in app.party_members:
                row = QWidget()
                rl = QHBoxLayout(row)
                rl.setContentsMargins(0, 0, 0, 0)
                rl.setSpacing(10)
                ic = QLabel()
                ic.setPixmap(marker_icon("player", m.color, 18))
                rl.addWidget(ic)
                where = C.map_display_name(m.map) if m.map else "in menu / loading"
                rl.addWidget(label(m.name), 1)
                rl.addWidget(label(where, "small"))
                self.party_list.addWidget(row)

        new = app.data_update
        if app._update_proc is not None:
            self.data_text.setText(f"Updating in the background: {app._update_progress or 'starting'}. Keep playing.")
            self.data_btn.setEnabled(False)
            self.data_btn.setText("Updating...")
        else:
            have = self._local_date()
            if new:
                self.data_text.setText(f"New quest data from {new[:10]} is out (yours: {have[:10] or 'unknown'}).")
            else:
                self.data_text.setText(f"From {have[:10]}. New data after game patches downloads by itself."
                                       if have else "New data after game patches downloads by itself.")
            self.data_btn.setText("Update now")
            self.data_btn.setEnabled(True)
            look = "primary" if new else ""
            if self.data_btn.objectName() != look:  # restyle only when it changes (this runs every 0.7 s)
                self.data_btn.setObjectName(look)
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
        if e.spontaneous():  # you clicked the window's X
            e.ignore()
            self.closed_by_user()
        else:  # the app is quitting (Qt closes every window first; refusing would cancel the quit)
            self.timer.stop()
            e.accept()

    def closed_by_user(self) -> None:
        """The window's X: hide the panel, and quit the overlay unless "Quit to tray" is on."""
        self.hide()
        if not self.app.cfg.get("quit_to_tray", False):
            # Queued, not from inside closeEvent: the quit closes every window again (not spontaneous).
            QTimer.singleShot(0, self.app.quit)

    def bring_up(self, page_name: str | None = None) -> None:
        if page_name:
            self.show_page(page_name)
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()
