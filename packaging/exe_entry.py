"""PyInstaller's entry script for PoTQuestOverlay.exe (tools/build_exe.py).

    PoTQuestOverlay.exe [--with-game]                  the overlay, like `python -m potoverlay`
    PoTQuestOverlay.exe --run tools.calibrate [args]   one of its tools, like `python -m <tool>`
    PoTQuestOverlay.exe --finish-update ...            a new version installing itself (appkit.exe_update)
    PoTQuestOverlay.exe --selftest                     checks the build (tools/build_exe.py runs it)

The dispatch is shared with other apps (appkit/exe_entry.py); the selftest is the overlay's own.
"""
import sys

from appkit import exe_entry
from potoverlay.appinfo import APP

# The tools the overlay starts as their own process (C.module_command); nothing else runs.
TOOLS = ("tools.calibrate", "tools.quest_editor", "tools.fetch_potservers")


def selftest() -> int:
    """The parts that only fail inside an exe (a DLL or module left out), checked without the game."""
    import cv2
    import numpy as np
    from PySide6.QtCore import QCoreApplication

    from potoverlay.ocr import WindowsOcr
    QCoreApplication([])
    problems = exe_entry.qt_image_problems(("webp", "png", "jpg", "ico"))
    try:
        cv2.SIFT_create()
    except Exception as e:
        problems.append(f"SIFT: {e}")
    img = np.zeros((90, 760, 3), np.uint8)
    cv2.putText(img, "Collect Cicada Molts", (20, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (235, 235, 235), 3)
    try:
        text = " ".join(WindowsOcr().read_lines(img)).lower()
        if "cicada" not in text:
            problems.append(f"OCR read {text!r}")
    except Exception as e:
        problems.append(f"OCR: {e!r}")
    return exe_entry.report(problems)


def main() -> int:
    from potoverlay.app import main as overlay
    return overlay()


if __name__ == "__main__":
    sys.exit(exe_entry.run(APP, main, selftest, TOOLS))
