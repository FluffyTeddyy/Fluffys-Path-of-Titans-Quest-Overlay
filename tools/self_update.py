"""Update the overlay itself from GitHub releases. run.bat (and tools.launch) run this before every start.

    python -m tools.self_update            # check, and update if a newer release is out
    python -m tools.self_update --check    # only say whether one is out

One small request to GitHub (about a second; skipped quietly when offline). If the latest release
is newer than the VERSION file here, its Python zip is downloaded and copied over this folder.
Your own files are never touched: config.json, the .venv, the map images and downloaded data, the
quest log, your fish buff values, and quests you made in the quest editor. Anything going wrong
leaves the current version in place. A git checkout isn't updated (git does that).
Then unused package files are removed (tools.trim_install; quick when there's nothing to do).
Skipped while the overlay is running (potoverlay.instance): starting it again only opens its panel.

The updater itself is shared with other apps: appkit/self_update.py (see appkit/SOURCE.txt).
Turn it off with "check_for_app_updates": false in config.json.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> int:
    from appkit import self_update
    from potoverlay import instance
    from potoverlay.appinfo import APP
    if "--check" not in sys.argv[1:] and instance.running():
        # Its files are in use, and starting again only opens its control panel: update next time.
        print("The overlay is already running: not updating now", flush=True)
        return 0
    code = self_update.main(APP)
    if "--check" not in sys.argv[1:]:
        trim()
    return code


def trim() -> None:
    """Remove package files the overlay never uses (after an update too: imported only now)."""
    try:
        from tools import trim_install
        trim_install.trim(verbose=True)
    except Exception as e:  # never stop the overlay from starting
        print(f"(Couldn't remove unused package files: {e})", flush=True)


if __name__ == "__main__":
    sys.exit(main())
