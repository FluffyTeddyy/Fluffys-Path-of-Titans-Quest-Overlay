"""What goes into a release (maintainer only): the Python zip's files (make_release) and the exe
build's settings (build_exe). The shared code that uses it is in appkit/ (see appkit/SOURCE.txt)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from appkit import ReleaseInfo  # noqa: E402
from appkit.build_exe import WINRT_OCR  # noqa: E402
from potoverlay.appinfo import APP  # noqa: E402
from tools import trim_install  # noqa: E402

INCLUDE = (
    "potoverlay/*.py",
    "potoverlay/assets/*.ico",  # the icon for shortcuts
    "tools/*.py",
    "setup.bat", "run.bat", "calibrate.bat", "quest-editor.bat", "test-match.bat", "update-data.bat",
    # No config.json: yours holds your own choices (and calibrations); friends start from the
    # defaults in potoverlay/config.py and the layout for their screen is worked out on their PC.
    "requirements.txt", "README.md", "LICENSE", "VERSION",
    "docs/*.md",  # the full guide (the README's pictures stay on GitHub)
    "data/quests/*.json",
    "data/freshwater/*.json",
    "data/item_colors.json",
    "data/removed_spawns.json",
    "data/underwater/*.json",
    "data/maps/PUT_MAPS_HERE.txt",
)
# The tools the overlay starts as their own process (C.module_command); packaging/exe_entry.py
# runs only these with --run.
TOOLS = ("tools.calibrate", "tools.quest_editor", "tools.fetch_potservers")

RELEASE = ReleaseInfo(
    include=INCLUDE,
    required=("potoverlay/app.py", "setup.bat", "run.bat", "data/quests/riparia.json"),
    product_name="Fluffy's Path of Titans Quest Overlay",
    icon="potoverlay/assets/icon.ico",
    add_data=(("potoverlay/assets", "potoverlay/assets"),),
    # Next to the exe (not in _internal): what the Python zip ships besides the code.
    shipped=tuple(p for p in INCLUDE if p.startswith("data/")) + ("README.md", "LICENSE", "docs/*.md"),
    exe_required=("_internal/PySide6/plugins/imageformats/qico.dll", "_internal/PySide6/plugins/imageformats/qwebp.dll",
                  "_internal/potoverlay/assets/icon.ico", "_internal/cv2", "_internal/winrt",
                  "data/quests/riparia.json", "LICENSE"),
    hidden=WINRT_OCR + TOOLS + ("tools.build_quests", "tools.self_update"),
    # Local-only extras (.git/info/exclude): they'd be picked up from this folder otherwise.
    local_only=("potoverlay.local_extras", "potoverlay.reports", "tools.analyze_reports"),
    # The same unused Qt and OpenCV parts tools/trim_install.py deletes from the .venv.
    trim=tuple(f"PySide6/{d}" for d in trim_install.QT_DIRS) + tuple(f"PySide6/{f}" for f in trim_install.QT_FILES)
    + tuple(f"cv2/{f}" for f in trim_install.CV2_FILES),
)
