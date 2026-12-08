"""Build the Python edition's release zip (maintainer tool; tools.publish_release runs it).

    python -m tools.make_release        # -> dist/PoT-Quest-Overlay-<version>-Python.zip

What goes in: INCLUDE in tools/release_config.py, minus every file git ignores (so local-only
extras in .git/info/exclude never ship) and the maintainer tools. Left out: .venv, .cache, map
images, raw Potservers data (rebuilt by setup.bat on the other PC), tests, debug images and your
config.json. The code is shared with other apps: appkit/make_release.py.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from appkit import make_release  # noqa: E402
from tools.release_config import APP, RELEASE  # noqa: E402


def files() -> list[Path]:
    return make_release.files(APP, RELEASE)


def build(out_dir: Path | None = None) -> Path:
    return make_release.build(APP, RELEASE, out_dir)


if __name__ == "__main__":
    sys.exit(make_release.main(APP, RELEASE))
