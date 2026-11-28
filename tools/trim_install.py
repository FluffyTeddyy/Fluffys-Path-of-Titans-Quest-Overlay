"""Remove the parts of the installed packages the overlay never uses: about 180 MB off .venv.

    python -m tools.trim_install

PySide6-Essentials brings Qt's QML/Quick engine, Designer and other tools, translations, a
software OpenGL driver and header files; the overlay only uses QtCore, QtGui and QtWidgets.
OpenCV brings an FFmpeg video library; the overlay reads no video. setup.bat runs this after
installing packages and tools.self_update runs it on every start (it only deletes what's there,
so it's quick and safe to repeat; a package reinstalled by pip gets trimmed again).

The packages are located without importing them, so none of their DLLs is in use meanwhile.
"""
from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

# Relative to the PySide6 package folder. Kept: Qt6Core/Gui/Widgets (+ what they load), the
# platform, style, image format and icon plugins.
QT_DIRS = ["qml", "translations", "metatypes", "typesystems", "include", "glue", "scripts", "doc",
           "resources",  # icudtl.dat, for the web engine
           "plugins/qmltooling", "plugins/designer", "plugins/sqldrivers", "plugins/tls",
           "plugins/networkinformation", "plugins/vectorimageformats"]
QT_FILES = ["opengl32sw.dll", "*.exe", "Qt6Quick*.dll", "Qt6Qml*.dll", "Qt6Labs*.dll",
            "Qt6Designer*.dll", "Qt6UiTools*.dll", "QtQuick*.pyd", "QtQml*.pyd", "QtDesigner.pyd",
            "QtUiTools.pyd", "*.pyi"]
CV2_FILES = ["opencv_videoio_ffmpeg*.dll"]


def package_dir(name: str) -> Path | None:
    spec = importlib.util.find_spec(name)
    locs = list(spec.submodule_search_locations or []) if spec else []
    return Path(locs[0]) if locs else None


def _size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def trim(verbose: bool = True) -> int:
    """Delete the unused parts; returns the bytes freed."""
    targets: list[Path] = []
    qt = package_dir("PySide6")
    if qt is not None:
        targets += [qt / d for d in QT_DIRS if (qt / d).exists()]
        targets += [f for pat in QT_FILES for f in qt.glob(pat)]
    cv = package_dir("cv2")
    if cv is not None:
        targets += [f for pat in CV2_FILES for f in cv.glob(pat)]
    freed = 0
    for t in targets:
        try:
            n = _size(t)
            if t.is_dir():
                shutil.rmtree(t)
            else:
                t.unlink()
            freed += n
        except OSError:  # in use or read-only: leave it, try again next time
            pass
    if verbose and freed:
        print(f"Removed {freed / 1e6:.0f} MB of unused package files.", flush=True)
    return freed


def main() -> int:
    trim(verbose=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
