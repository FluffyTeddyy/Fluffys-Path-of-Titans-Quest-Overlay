"""The exe edition (PoTQuestOverlay.exe) with the overlay's own settings: what the release zips
hold, finishing an update (your quests and files kept), the paths and shortcuts in exe mode, and
local-only files kept out of the build. Nothing is downloaded or started: processes are faked.

    python -m tests.test_exe_update

The updater itself is shared with other apps and tested in its own repository (appkit/SOURCE.txt):
small updates, swapping, rolling back, Retry/Cancel. tools/build_exe.py checks the real exe: it
runs PoTQuestOverlay.exe --selftest after each build.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

from appkit import exe_update as X
from potoverlay import config as C
from potoverlay.appinfo import APP

failures = 0
ROOT = Path(__file__).resolve().parent.parent


def check(name: str, ok: bool, detail: str = "") -> None:
    global failures
    print(("  ok    " if ok else "  FAIL  ") + name + ("" if ok or not detail else f"  ({detail})"))
    if not ok:
        failures += 1


def test_release_zips() -> None:
    print("release zips")
    from appkit import make_release as M
    from tools import make_release
    names = {p.relative_to(ROOT).as_posix() for p in make_release.files()}
    check("the Python zip is named ...-Python.zip", M.zip_path(APP, "1.2.0").name ==
          "PoT-Quest-Overlay-1.2.0-Python.zip")
    check("maintainer tools aren't in the Python zip", not {"tools/build_exe.py", "tools/make_release.py",
          "tools/publish_release.py", "tools/release_config.py", "appkit/build_exe.py"} & names)
    check("nor the exe's entry script", "packaging/exe_entry.py" not in names)
    check("the shared updater and setup are", {"appkit/__init__.py", "appkit/self_update.py", "appkit/fetch.py",
          "appkit/info.py", "appkit/exe_update.py", "appkit/setup_python.bat", "tools/self_update.py"} <= names)
    check("...and the overlay's settings for it", "potoverlay/appinfo.py" in names)


def make_app(folder: Path, version: str, exe_text: str = "exe") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / C.EXE_NAME).write_text(exe_text, encoding="utf-8")
    (folder / "_internal").mkdir(exist_ok=True)
    (folder / "_internal" / "lib.dll").write_text(exe_text, encoding="utf-8")
    (folder / "VERSION").write_text(version + "\n", encoding="utf-8")
    return folder


def test_finish_update() -> None:
    print("finishing an update (the new exe, started with --finish-update)")
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_exeupd_"))
    real = (X.app_dir, X._wait_for_exit, X.subprocess.Popen)
    started = []
    try:
        root = make_app(tmp / "pot-quest-overlay", "1.1.0", "old")
        (root / "config.json").write_text('{"mine": true}', encoding="utf-8")
        (root / "data" / "quests").mkdir(parents=True)
        (root / "data" / "maps").mkdir()
        (root / "data" / "maps" / "riparia.webp").write_text("map", encoding="utf-8")
        (root / "data" / "quest_log.txt").write_text("my log", encoding="utf-8")
        (root / "data" / "quests" / "riparia.json").write_text(json.dumps({"quests": [
            {"name": "My quest", "poi": "Here", "source": "editor"},
            {"name": "Old", "poi": "There", "source": "potservers"}]}), encoding="utf-8")
        (root / "data" / "gone.json").write_text("{}", encoding="utf-8")
        (root / "MANIFEST.txt").write_text("MANIFEST.txt\ndata/gone.json\ndata/quests/riparia.json\n",
                                           encoding="utf-8")

        new = make_app(root / "_update" / "pot-quest-overlay", "1.2.0", "new")
        (new / "data" / "quests").mkdir(parents=True)
        (new / "data" / "quests" / "riparia.json").write_text(json.dumps({"quests": [
            {"name": "New", "poi": "There", "source": "potservers"}]}), encoding="utf-8")
        (new / "config.json").write_text("{}", encoding="utf-8")  # a release never should, but just in case
        (new / "data" / "quest_log.txt").write_text("", encoding="utf-8")
        (new / "MANIFEST.txt").write_text("MANIFEST.txt\ndata/quests/riparia.json\n", encoding="utf-8")
        # where the running exe (this version and 1.2.x) puts the release notes
        (new / C.UPDATE_NOTES).write_text(json.dumps({"version": "v1.2.0", "notes": "New things"}),
                                          encoding="utf-8")

        X.app_dir = lambda: new
        X._wait_for_exit = lambda pid, timeout_s=60: None
        X.subprocess.Popen = lambda cmd, **kw: started.append((cmd, kw.get("cwd")))
        code = X.finish_update(APP, [str(root / C.EXE_NAME), "4242", "--with-game"])
        check("finished", code == 0)
        check("the new program is in place", (root / C.EXE_NAME).read_text() == "new"
              and (root / "VERSION").read_text().strip() == "1.2.0")
        quests = json.loads((root / "data" / "quests" / "riparia.json").read_text(encoding="utf-8"))["quests"]
        check("new quest data, your own quests kept", [q["name"] for q in quests] == ["My quest", "New"],
              str([q["name"] for q in quests]))
        check("config.json, quest log and map images untouched",
              json.loads((root / "config.json").read_text()) == {"mine": True}
              and (root / "data" / "quest_log.txt").read_text() == "my log"
              and (root / "data" / "maps" / "riparia.webp").read_text() == "map")
        check("a file the new version dropped is removed", not (root / "data" / "gone.json").exists())
        check("what changed is shown once it runs",
              json.loads((root / "data" / C.UPDATE_NOTES).read_text(encoding="utf-8"))["version"] == "v1.2.0")
        check("logged in data/overlay.log",
              "installed 1.2.0" in (root / "data" / "overlay.log").read_text(encoding="utf-8"))
        check("the updated overlay starts with the same arguments",
              started == [([str(root / C.EXE_NAME), "--with-game"], str(root))], str(started))
    finally:
        X.app_dir, X._wait_for_exit, X.subprocess.Popen = real
        shutil.rmtree(tmp, ignore_errors=True)


def test_failed_install_message() -> None:
    print("an update that can't be installed: what the message says")
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_exeupd_"))
    real = (X.app_dir, X._wait_for_exit, X.subprocess.Popen, X._message, X.swap)
    started, boxes = [], []
    try:
        root = make_app(tmp / "1.2.1", "1.2.1", "old")
        new = make_app(root / "_update" / "pot-quest-overlay", "9.0.0", "new")
        X.app_dir = lambda: new
        X._wait_for_exit = lambda pid, timeout_s=60: None
        X.subprocess.Popen = lambda cmd, **kw: started.append(cmd)
        X.swap = lambda app, new_dir, exe: (_ for _ in ()).throw(PermissionError("_internal is in use"))
        X._message = lambda app, text, flags: boxes.append(text) or 2  # IDCANCEL
        X.finish_update(APP, [str(root / C.EXE_NAME), "4242", "--with-game"])
        check("it points at the tray icon", len(boxes) == 1 and "icon in the tray" in boxes[0], str(boxes))
        check("cancelled: 1.2.1 starts with --skip-update",
              started == [[str(root / C.EXE_NAME), X.SKIP_FLAG, "--with-game"]], str(started))
        started.clear()
        root = make_app(tmp / "1.2.0", "1.2.0", "old")
        X.finish_update(APP, [str(root / C.EXE_NAME), "4242"])
        check("cancelled, old version 1.2.0: not restarted (no update loop)", started == [], str(started))
    finally:
        X.app_dir, X._wait_for_exit, X.subprocess.Popen, X._message, X.swap = real
        shutil.rmtree(tmp, ignore_errors=True)


def test_exe_mode() -> None:
    print("exe mode: tools and shortcuts")
    from potoverlay import gamelaunch
    prog, args = C.module_command("tools.calibrate")
    check("Python edition: python -m <tool>", prog == sys.executable and args == ["-u", "-m", "tools.calibrate"])
    check("Python edition shortcut: pythonw -m tools.launch",
          gamelaunch.shortcut_target(ROOT).name == "pythonw.exe"
          and gamelaunch._launch_args("--with-game") == "-m tools.launch --with-game")
    C.FROZEN = True
    try:
        prog, args = C.module_command("tools.fetch_potservers", "--refresh")
        check("exe edition: <exe> --run <tool>", args == ["--run", "tools.fetch_potservers", "--refresh"])
        check("exe edition shortcut: the exe itself, its own icon",
              gamelaunch.shortcut_target(ROOT) == ROOT / C.EXE_NAME
              and gamelaunch._launch_args("--with-game") == "--with-game" and gamelaunch._launch_args() == ""
              and gamelaunch.overlay_icon() == Path(sys.executable))
    finally:
        C.FROZEN = False
    sys.path.insert(0, str(ROOT / "packaging"))
    import exe_entry
    from tools.release_config import RELEASE, TOOLS
    check("--run only starts the overlay's own tools",
          set(exe_entry.TOOLS) == {"tools.calibrate", "tools.quest_editor", "tools.fetch_potservers"}
          and exe_entry.TOOLS == TOOLS)
    for mod in exe_entry.TOOLS:
        check(f"...{mod} is in the build", mod in RELEASE.hidden)


def test_local_only_kept_out() -> None:
    print("local-only files stay out of the exe")
    from appkit import build_exe
    from tools.release_config import RELEASE
    exclude = ROOT / ".git" / "info" / "exclude"
    lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
    local = [l.strip() for l in lines if l.strip().endswith(".py") and l.strip().startswith(("potoverlay/", "tools/"))]
    mods = [l[:-3].replace("/", ".") for l in local]
    missing = [m for m in mods if m not in RELEASE.local_only]
    check("every local-only module is excluded from the build", not missing, ", ".join(missing))
    check("...and the build stops if one gets in anyway", "check_local_only" in build_exe.build.__code__.co_names)


def test_appkit_in_sync() -> None:
    print("appkit/ is the canonical copy")
    canonical = ROOT.parent / "appkit"
    if not (canonical / "sync.py").exists():
        print("  (skipped: the appkit repository isn't next to this one)")
        return
    sys.path.insert(0, str(canonical))
    import sync
    diff = sync.differences(ROOT)
    check("appkit/ matches the appkit repository (edit it there, then run its sync.py)", not diff, ", ".join(diff))


if __name__ == "__main__":
    test_release_zips()
    test_finish_update()
    test_failed_install_message()
    test_exe_mode()
    test_local_only_kept_out()
    test_appkit_in_sync()
    print("\nALL PASSED" if failures == 0 else f"\n{failures} FAILED")
    sys.exit(1 if failures else 0)
