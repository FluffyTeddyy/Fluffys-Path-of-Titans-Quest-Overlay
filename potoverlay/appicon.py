"""The overlay's icon (green disc with a yellow marker) and its own identity on the Windows taskbar.

Without an identity of its own, Windows files every window of the overlay under python.exe and
shows Python's icon on the taskbar. With one, the taskbar and title bars use this icon, for the
control panel, its dialogs and the tools (quest editor, calibration). Shortcuts need it as a file:
potoverlay/assets/icon.ico (made by `python -m potoverlay.appicon`).
"""
from __future__ import annotations

import ctypes
import logging
import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap

log = logging.getLogger(__name__)
APP_ID = "FluffyTeddyy.PathOfTitansQuestOverlay"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)  # drawn at each size Windows asks for: crisp everywhere
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
ICO_PATH = Path(__file__).resolve().parent / "assets" / "icon.ico"


def _draw(size: int) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    k = size / 64.0
    p.setPen(QPen(QColor(20, 20, 20), max(1.0, 4 * k)))
    p.setBrush(QColor(60, 110, 70))
    p.drawEllipse(QRectF(4 * k, 4 * k, 56 * k, 56 * k))
    p.setBrush(QColor("#ffd23f"))
    p.drawEllipse(QRectF(36 * k, 14 * k, 16 * k, 16 * k))
    p.end()
    return img


def make_icon() -> QIcon:
    icon = QIcon()
    for s in SIZES:
        icon.addPixmap(QPixmap.fromImage(_draw(s)))
    return icon


def ico_bytes() -> bytes:
    """A Windows .ico with every size (PNG images inside, as Windows Vista and later read them)."""
    pngs = []
    for s in ICO_SIZES:
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        _draw(s).save(buf, "PNG")
        pngs.append((s, bytes(buf.data())))
    out = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    for s, data in pngs:
        out += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return out + b"".join(d for _, d in pngs)


def ico_path() -> Path:
    """The icon file for shortcuts (shipped; made again if it's missing)."""
    if not ICO_PATH.exists():
        try:
            ICO_PATH.parent.mkdir(parents=True, exist_ok=True)
            ICO_PATH.write_bytes(ico_bytes())
        except OSError:
            log.debug("Couldn't write %s", ICO_PATH, exc_info=True)
    return ICO_PATH


def set_app_id() -> None:
    """Call before any window is created."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(APP_ID))
    except (AttributeError, OSError):  # not on Windows, or a very old one: Python's icon then
        log.debug("Couldn't set the taskbar identity", exc_info=True)


def apply(qapp) -> None:
    """Every window of this process (and its taskbar button) gets the overlay's icon."""
    qapp.setWindowIcon(make_icon())


if __name__ == "__main__":
    ICO_PATH.parent.mkdir(parents=True, exist_ok=True)
    ICO_PATH.write_bytes(ico_bytes())
    print(f"wrote {ICO_PATH} ({ICO_PATH.stat().st_size} bytes)")
