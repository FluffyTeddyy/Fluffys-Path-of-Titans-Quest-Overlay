"""What the shared update code (appkit/, see appkit/SOURCE.txt) needs to know about the overlay.
No Qt: tools.self_update imports this before Qt is loaded."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from appkit import AppInfo

from . import config as C


def _own_quests(path: Path) -> list[dict]:
    """Quests made in the quest editor (not from Potservers) in a quest file."""
    try:
        return [q for q in json.loads(path.read_text(encoding="utf-8"))["quests"]
                if q.get("source") != "potservers"]
    except (OSError, ValueError, KeyError):
        return []


def copy_keeping_own_quests(rel: str, src: Path, dst: Path) -> None:
    """Copies one release file over the install; a quest file keeps the quests made in the quest
    editor (the release's copy only has Potservers' quests)."""
    mine = _own_quests(dst) if rel.startswith("data/quests/") else []
    shutil.copy2(src, dst)
    if mine:
        data = json.loads(dst.read_text(encoding="utf-8"))
        have = {(q.get("name"), q.get("poi")) for q in data["quests"]}
        data["quests"] = [q for q in mine if (q.get("name"), q.get("poi")) not in have] + data["quests"]
        dst.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


# The tools the overlay starts as their own process (C.module_command): the exe runs only these
# with --run (packaging/exe_entry.py), and the exe build bundles them (tools/release_config.py).
TOOLS = ("tools.calibrate", "tools.quest_editor", "tools.fetch_potservers")

APP = AppInfo(
    name="PoT Quest Overlay",
    package="potoverlay",
    repo=C.UPDATE_REPO,
    root=C.ROOT,
    exe_name=C.EXE_NAME,
    zip_top="pot-quest-overlay",
    zip_stem="PoT-Quest-Overlay",
    # Never overwritten or removed by an update: settings, the .venv, map images and downloaded
    # data, the quest log, fish buff values, logs. (Quests made in the quest editor live in
    # data/quests and are kept by copy_keeping_own_quests.)
    keep=("config.json", ".venv/", ".cache/", "data/maps/", "data/potservers/", "data/vulnona/",
          "data/quest_log.txt", "data/fish_buffs.json", "data/overlay.log", "data/overlay-crash.log",
          f"data/{C.UPDATE_NOTES}", "dist/", ".git/"),
    log_file="data/overlay.log",
    still_running="Is the overlay still running somewhere (its icon in the tray, bottom right)? Quit it there",
    files_stay="your settings in config.json stay",
    notes_file=f"data/{C.UPDATE_NOTES}",
    first_zip_before="1.2.0",
    skip_flag_after="1.2.0",
    copy_file=copy_keeping_own_quests,
)
