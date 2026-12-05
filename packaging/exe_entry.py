"""PyInstaller's entry script for PoTQuestOverlay.exe (tools/build_exe.py).

    PoTQuestOverlay.exe [--with-game]                  the overlay, like `python -m potoverlay`
    PoTQuestOverlay.exe --run tools.calibrate [args]   one of its tools, like `python -m <tool>`
    PoTQuestOverlay.exe --finish-update ...            a new version installing itself (exe_update)
    PoTQuestOverlay.exe --selftest                     checks the build (tools/build_exe.py runs it)
"""
import sys

# The tools the overlay starts as their own process (C.module_command); nothing else runs.
TOOLS = ("tools.calibrate", "tools.quest_editor", "tools.fetch_potservers")


def _pipes_as_stdout() -> None:
    """The exe has no console, so Python starts without sys.stdout. When the overlay runs a tool with
    its output piped back (the quest data update shows its progress), write to that pipe."""
    import ctypes
    import msvcrt
    import os
    k32 = ctypes.windll.kernel32
    k32.GetStdHandle.restype = ctypes.c_void_p
    invalid = ctypes.c_void_p(-1).value
    for name, which in (("stdout", -11), ("stderr", -12)):
        if getattr(sys, name) is not None:
            continue
        h = k32.GetStdHandle(which)
        if not h or h == invalid:
            continue
        try:
            fd = msvcrt.open_osfhandle(h, os.O_WRONLY)
            setattr(sys, name, open(fd, "w", encoding="utf-8", errors="replace", buffering=1))
        except OSError:
            pass


def selftest() -> int:
    """tools/build_exe.py runs `PoTQuestOverlay.exe --selftest` on every build: the parts that only
    fail inside an exe (a DLL or module left out) are checked without the game."""
    import cv2
    import numpy as np
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtGui import QImageReader

    from potoverlay.ocr import WindowsOcr
    problems = []
    QCoreApplication([])
    formats = {bytes(f).decode() for f in QImageReader.supportedImageFormats()}
    problems += [f"Qt can't read {f}" for f in ("webp", "png", "jpg", "ico") if f not in formats]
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
    print("selftest: " + ("; ".join(problems) if problems else "ok"), flush=True)
    return 1 if problems else 0


def main() -> int:
    args = sys.argv[1:]
    if args[:1] == ["--selftest"]:
        _pipes_as_stdout()
        return selftest()
    if args[:1] == ["--finish-update"]:
        from potoverlay.exe_update import finish_update
        return finish_update(args[1:])
    if args[:1] == ["--run"]:
        if len(args) < 2 or args[1] not in TOOLS:
            return 2
        import runpy
        _pipes_as_stdout()
        sys.argv = [args[1], *args[2:]]
        runpy.run_module(args[1], run_name="__main__", alter_sys=True)
        return 0
    from potoverlay.app import main as overlay
    return overlay()


if __name__ == "__main__":
    sys.exit(main())
