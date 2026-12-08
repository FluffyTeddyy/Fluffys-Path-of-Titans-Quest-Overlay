"""The launch-time updater (tools.self_update -> appkit.self_update) with the overlay's settings,
against a fake GitHub release (no network): your config, maps and own quests are kept.

    python -m tests.test_self_update
"""
from __future__ import annotations

import dataclasses
import io
import json
import shutil
import sys
import tempfile
import zipfile
from contextlib import redirect_stdout
from pathlib import Path

from appkit import fetch
from appkit import self_update as U
from potoverlay.appinfo import APP

failures = 0


def check(name, cond, detail=""):
    global failures
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({detail})" if detail else ""))
    failures += not cond


def make_install(root: Path) -> None:
    """A tiny installed copy of version 1.0.0."""
    (root / "potoverlay").mkdir(parents=True)
    (root / "potoverlay" / "__main__.py").write_text("old app\n", encoding="utf-8")
    (root / "tools").mkdir()
    (root / "tools" / "gone.py").write_text("dropped in the new version\n", encoding="utf-8")
    (root / "data" / "quests").mkdir(parents=True)
    (root / "data" / "maps").mkdir(parents=True)
    (root / "data" / "maps" / "riparia.webp").write_bytes(b"map image")
    (root / "data" / "fish_buffs.json").write_text('{"mine": 1}', encoding="utf-8")
    (root / "VERSION").write_text("1.0.0\n", encoding="utf-8")
    (root / "requirements.txt").write_bytes(b"numpy\n")  # same as the release: no package update
    (root / "config.json").write_text(json.dumps({"monitor": 2}), encoding="utf-8")
    quests = {"map": "riparia", "quests": [
        {"name": "My Own Spot", "poi": "Home", "source": "", "points": [[1, 2]]},
        {"name": "Old Potservers Quest", "poi": "X", "source": "potservers", "points": []}]}
    (root / "data" / "quests" / "riparia.json").write_text(json.dumps(quests), encoding="utf-8")
    (root / "MANIFEST.txt").write_text("\n".join(["VERSION", "potoverlay/__main__.py", "tools/gone.py",
                                                  "data/quests/riparia.json", "requirements.txt",
                                                  "MANIFEST.txt"]) + "\n", encoding="utf-8")


def make_release_zip(path: Path, version: str) -> None:
    files = {
        "VERSION": version + "\n",
        "potoverlay/__main__.py": "new app\n",
        "potoverlay/app.py": "new app\n",
        "requirements.txt": "numpy\n",
        "data/quests/riparia.json": json.dumps({"map": "riparia", "quests": [
            {"name": "New Potservers Quest", "poi": "Y", "source": "potservers", "points": []}]}),
        "config.json": json.dumps({"monitor": 1}),  # must never overwrite the friend's own
        "data/fish_buffs.json": "{}",
    }
    files["MANIFEST.txt"] = "\n".join(sorted(files)) + "\n"
    with zipfile.ZipFile(path, "w") as z:
        for rel, text in files.items():
            z.writestr(f"pot-quest-overlay/{rel}", text)


def run(app, *argv) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        U.main(app, list(argv))
    return buf.getvalue()


def test_update() -> None:
    print("update from a fake release")
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_selfupdate_"))
    real = fetch.latest
    try:
        root = tmp / "install"
        make_install(root)
        app = dataclasses.replace(APP, root=root)
        zpath = tmp / "PoT-Quest-Overlay-1.1.0-Python.zip"
        make_release_zip(zpath, "1.1.0")
        fetch.latest = lambda a: {"version": "v1.1.0", "zip_url": zpath.as_uri(), "notes": "Fresh water!"}
        out = run(app)
        print("     " + out.strip().replace("\n", "\n     "))
        check("new version installed", (root / "VERSION").read_text().strip() == "1.1.0"
              and (root / "potoverlay" / "app.py").read_text() == "new app\n")
        check("your config.json and fish buffs untouched",
              json.loads((root / "config.json").read_text()) == {"monitor": 2}
              and (root / "data" / "fish_buffs.json").read_text() == '{"mine": 1}')
        check("map images untouched", (root / "data" / "maps" / "riparia.webp").read_bytes() == b"map image")
        q = [x["name"] for x in json.loads((root / "data" / "quests" / "riparia.json").read_text())["quests"]]
        check("quest data replaced, your own quests kept", q == ["My Own Spot", "New Potservers Quest"], str(q))
        check("file dropped by the new version removed", not (root / "tools" / "gone.py").exists())
        check("notes shown, and kept for the overlay to show", "Fresh water!" in out and json.loads(
            (root / "data" / "update_notes.json").read_text())["notes"] == "Fresh water!")
        check("next start: up to date", "up to date" in run(app))
        (root / ".git").mkdir()
        fetch.latest = lambda a: {"version": "v9.0.0", "zip_url": zpath.as_uri(), "notes": ""}
        check("a git checkout isn't updated over the top", run(app) == ""
              and (root / "VERSION").read_text().strip() == "1.1.0")
    finally:
        fetch.latest = real
        shutil.rmtree(tmp, ignore_errors=True)


def test_wrapper() -> None:
    print("tools.self_update (run.bat runs it)")
    from tools import self_update
    check("uses the overlay's settings", APP.repo == "FluffyTeddyy/Fluffys-Path-of-Titans-Quest-Overlay"
          and callable(self_update.main) and callable(self_update.trim))


if __name__ == "__main__":
    test_update()
    test_wrapper()
    print("\nALL PASSED" if failures == 0 else f"\n{failures} FAILED")
    sys.exit(1 if failures else 0)
