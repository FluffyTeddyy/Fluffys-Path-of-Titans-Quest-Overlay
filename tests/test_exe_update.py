"""The exe edition (PoTQuestOverlay.exe): how releases' two zips are told apart, the exe updater
(potoverlay/exe_update.py) unpacking, swapping and finishing an update, and the paths and shortcuts
in exe mode. Nothing is downloaded or started: GitHub and processes are faked.

    python -m tests.test_exe_update

(tools/build_exe.py checks the real exe: it runs PoTQuestOverlay.exe --selftest after each build.)
"""
from __future__ import annotations

import io
import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

from potoverlay import config as C
from potoverlay import exe_update as X
from tools import self_update as U

failures = 0
ROOT = Path(__file__).resolve().parent.parent


def check(name: str, ok: bool, detail: str = "") -> None:
    global failures
    print(("  ok    " if ok else "  FAIL  ") + name + ("" if ok or not detail else f"  ({detail})"))
    if not ok:
        failures += 1


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_release(names: list[str]) -> dict:
    return {"tag_name": "v1.2.0", "body": "New things",
            "assets": [{"name": n, "browser_download_url": f"https://example.invalid/{n}", "size": 1234}
                       for n in names]}


def test_release_zips() -> None:
    print("release zips")
    real = U.urllib.request.urlopen
    try:
        def serve(names):
            U.urllib.request.urlopen = lambda *a, **k: FakeResponse(json.dumps(fake_release(names)).encode())
            return U.latest("x/y")
        both = serve(["PoT-Quest-Overlay-1.2.0-Python.zip", "PoT-Quest-Overlay-1.2.0-Windows.zip"])
        check("Python edition takes the -Python zip", both["zip_url"].endswith("-Python.zip"))
        check("exe edition takes the -Windows zip", both["exe_zip_url"].endswith("-Windows.zip")
              and both["exe_zip_size"] == 1234)
        swapped = serve(["PoT-Quest-Overlay-1.2.0-Windows.zip", "PoT-Quest-Overlay-1.2.0-Python.zip"])
        check("...whatever their order", swapped["zip_url"].endswith("-Python.zip"))
        old = serve(["PoT-Quest-Overlay-1.1.11.zip"])
        check("an old release (one zip) is the Python edition's", old["zip_url"].endswith("1.1.11.zip")
              and old["exe_zip_url"] == "")
        only_exe = serve(["PoT-Quest-Overlay-1.2.0-Windows.zip"])
        check("an exe-only release has nothing for the Python edition", only_exe["zip_url"] == "")
        full = serve(["PoT-Quest-Overlay-1.2.0-Python.zip", "PoT-Quest-Overlay-1.2.0-Windows.zip",
                      "PoT-Quest-Overlay-1.2.0-Windows-update.zip", "PoT-Quest-Overlay-1.2.0-Windows-files.json"])
        check("all four files told apart", full["zip_url"].endswith("-Python.zip")
              and full["exe_zip_url"].endswith("-Windows.zip") and full["patch_zip_url"].endswith("-update.zip")
              and full["files_url"].endswith("-files.json"), str(full))
    finally:
        U.urllib.request.urlopen = real

    from tools import make_release
    names = {p.name for p in make_release.files()}
    check("the Python zip is named ...-Python.zip", make_release.zip_path("1.2.0").name ==
          "PoT-Quest-Overlay-1.2.0-Python.zip")
    check("build_exe.py (a maintainer tool) isn't in the Python zip", "build_exe.py" not in names)
    check("nor the exe's entry script", "exe_entry.py" not in names)


def make_app(folder: Path, version: str, exe_text: str = "exe") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / C.EXE_NAME).write_text(exe_text, encoding="utf-8")
    (folder / "_internal").mkdir(exist_ok=True)
    (folder / "_internal" / "lib.dll").write_text(exe_text, encoding="utf-8")
    (folder / "VERSION").write_text(version + "\n", encoding="utf-8")
    return folder


def test_unpack() -> None:
    print("unpacking an update")
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_exeupd_"))
    try:
        src = make_app(tmp / "build" / "pot-quest-overlay", "1.2.0")
        good = tmp / "good.zip"
        with zipfile.ZipFile(good, "w") as z:
            for p in src.rglob("*"):
                if p.is_file():
                    z.write(p, p.relative_to(src.parent).as_posix())
        root = tmp / "installed"
        root.mkdir()
        new_dir = X.unpack(good, root)
        check("unpacked into _update", new_dir == root / "_update" / "pot-quest-overlay"
              and (new_dir / C.EXE_NAME).is_file())
        bad = tmp / "bad.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("../evil.txt", "x")
        try:
            X.unpack(bad, root)
            check("a zip with ../ paths is refused", False)
        except ValueError:
            check("a zip with ../ paths is refused", not (tmp / "evil.txt").exists())
        other = tmp / "other.zip"
        with zipfile.ZipFile(other, "w") as z:
            z.writestr("pot-quest-overlay/potoverlay/app.py", "")
        try:
            X.unpack(other, root)
            check("the Python zip isn't taken for the exe", False)
        except ValueError:
            check("the Python zip isn't taken for the exe", True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_swap_rollback() -> None:
    print("swapping the program")
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_exeupd_"))
    try:
        cur = make_app(tmp / "app", "1.1.0", "old")
        new = make_app(tmp / "new", "1.2.0", "new")
        X.swap(new, cur / C.EXE_NAME)
        check("exe, _internal and VERSION replaced", (cur / C.EXE_NAME).read_text() == "new"
              and (cur / "_internal" / "lib.dll").read_text() == "new"
              and (cur / "VERSION").read_text().strip() == "1.2.0")
        check("old copies set aside for clean-up", (cur / (C.EXE_NAME + ".old")).exists())
        X.clean_up(cur).join(10)
        check("clean_up removes them", X.leftovers(cur) == [])

        cur2 = make_app(tmp / "app2", "1.1.0", "old")
        broken = make_app(tmp / "broken", "1.2.0", "new")
        shutil.rmtree(broken / "_internal")
        try:
            X.swap(broken, cur2 / C.EXE_NAME)
            check("a broken update is refused", False)
        except FileNotFoundError:
            check("a broken update is refused, nothing touched", (cur2 / C.EXE_NAME).read_text() == "old"
                  and (cur2 / "_internal" / "lib.dll").read_text() == "old")
        real_copytree = X.shutil.copytree
        X.shutil.copytree = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
        try:
            X.swap(new, cur2 / C.EXE_NAME)
            check("a failed copy puts the old version back", False)
        except OSError:
            check("a failed copy puts the old version back", (cur2 / C.EXE_NAME).read_text() == "old"
                  and (cur2 / "_internal" / "lib.dll").read_text() == "old"
                  and (cur2 / "VERSION").read_text().strip() == "1.1.0")
        finally:
            X.shutil.copytree = real_copytree
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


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
        (new / "MANIFEST.txt").write_text("MANIFEST.txt\ndata/quests/riparia.json\n", encoding="utf-8")
        (new / X.NOTES).write_text(json.dumps({"version": "v1.2.0", "notes": "New things"}), encoding="utf-8")

        X.app_dir = lambda: new
        X._wait_for_exit = lambda pid, timeout_s=60: None
        X.subprocess.Popen = lambda cmd, **kw: started.append((cmd, kw.get("cwd")))
        code = X.finish_update([str(root / C.EXE_NAME), "4242", "--with-game"])
        check("finished", code == 0)
        check("the new program is in place", (root / C.EXE_NAME).read_text() == "new"
              and (root / "VERSION").read_text().strip() == "1.2.0")
        quests = json.loads((root / "data" / "quests" / "riparia.json").read_text(encoding="utf-8"))["quests"]
        check("new quest data, your own quests kept", [q["name"] for q in quests] == ["My quest", "New"],
              str([q["name"] for q in quests]))
        check("config.json and map images untouched",
              json.loads((root / "config.json").read_text()) == {"mine": True}
              and (root / "data" / "maps" / "riparia.webp").read_text() == "map")
        check("a file the new version dropped is removed", not (root / "data" / "gone.json").exists())
        check("what changed is shown once it runs",
              json.loads((root / "data" / X.NOTES).read_text(encoding="utf-8"))["version"] == "v1.2.0")
        check("logged", "installed 1.2.0" in (root / "data" / "overlay.log").read_text(encoding="utf-8"))
        check("the updated overlay starts with the same arguments",
              started == [([str(root / C.EXE_NAME), "--with-game"], str(root))], str(started))
        check("its leftovers are known for clean-up", root / "_update" in X.leftovers(root))
    finally:
        X.app_dir, X._wait_for_exit, X.subprocess.Popen = real
        shutil.rmtree(tmp, ignore_errors=True)


def test_failed_install() -> None:
    print("an update that can't be installed (e.g. another copy still running)")
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_exeupd_"))
    real = (X.app_dir, X._wait_for_exit, X.subprocess.Popen, X._message, X.swap)
    started, boxes = [], []
    try:
        X._wait_for_exit = lambda pid, timeout_s=60: None
        X.subprocess.Popen = lambda cmd, **kw: started.append(cmd)

        def setup(old_version: str) -> tuple[Path, Path]:
            root = make_app(tmp / old_version, old_version, "old")
            new = make_app(root / "_update" / "pot-quest-overlay", "9.0.0", "new")
            X.app_dir = lambda: new
            return root, new

        def locked(new_dir, exe):
            raise PermissionError("_internal is in use")

        # Cancel, from a version that knows --skip-update: it starts without checking again
        root, _ = setup("1.2.1")
        X.swap = locked
        X._message = lambda text, flags: boxes.append(text) or 2  # IDCANCEL
        code = X.finish_update([str(root / C.EXE_NAME), "4242", "--with-game"])
        check("cancelled: the current version starts with --skip-update",
              code == 1 and started == [[str(root / C.EXE_NAME), X.SKIP_FLAG, "--with-game"]], str(started))
        check("...after a message that says how to fix it", len(boxes) == 1 and "Retry" in boxes[0])

        # Cancel, from 1.2.0 (it would download the same update again at once): not restarted
        started.clear()
        root, _ = setup("1.2.0")
        X.finish_update([str(root / C.EXE_NAME), "4242"])
        check("cancelled, old version 1.2.0: not restarted (no update loop)", started == [], str(started))

        # Retry after closing the other copy: installed
        started.clear()
        root, new = setup("1.2.2")
        tries = []

        def locked_once(new_dir, exe):
            tries.append(1)
            if len(tries) == 1:
                raise PermissionError("_internal is in use")
            real[4](new_dir, exe)
        X.swap = locked_once
        X._message = lambda text, flags: X.IDRETRY
        code = X.finish_update([str(root / C.EXE_NAME), "4242"])
        check("retry: installed and started normally", code == 0 and len(tries) == 2
              and (root / C.EXE_NAME).read_text() == "new" and started == [[str(root / C.EXE_NAME)]], str(started))

        # A rollback that couldn't put the exe back: it comes back from its .old copy
        root = make_app(tmp / "repair", "1.2.1", "old")
        (root / C.EXE_NAME).rename(root / (C.EXE_NAME + ".old"))
        X._repair(root / C.EXE_NAME)
        check("a missing exe is put back from its .old copy", (root / C.EXE_NAME).read_text() == "old")

        # Starting fails (the exe is gone): a message, not a crash
        boxes.clear()
        X._message = lambda text, flags: boxes.append(text) or 1

        def no_exe(cmd, **kw):
            raise FileNotFoundError(cmd[0])
        X.subprocess.Popen = no_exe
        X._start(tmp / "nowhere" / C.EXE_NAME, [], tmp)
        check("an exe that can't be started: a message instead of a crash",
              len(boxes) == 1 and "Couldn't start" in boxes[0])
    finally:
        X.app_dir, X._wait_for_exit, X.subprocess.Popen, X._message, X.swap = real
        shutil.rmtree(tmp, ignore_errors=True)


def test_update_waits_for_clean_up() -> None:
    print("a new update waits for the last one's clean-up")
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_exeupd_"))
    try:
        (tmp / "_update" / "pot-quest-overlay").mkdir(parents=True)
        (tmp / "_update.zip").write_text("old", encoding="utf-8")
        X.clean_up(tmp)
        check("wait_for_clean_up returns once it's done", X.wait_for_clean_up(15) and X.leftovers(tmp) == [])
        X._cleanup = None
        check("...and right away when there was nothing to clean", X.wait_for_clean_up(0))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def make_build(folder: Path, version: str, libs: dict[str, str], quests: str) -> Path:
    """A fake exe build: exe, VERSION, _internal libraries, data."""
    make_app(folder, version, f"exe {version}")
    for name, text in libs.items():
        (folder / "_internal" / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / "_internal" / name).write_text(text, encoding="utf-8")
    (folder / "data" / "quests").mkdir(parents=True, exist_ok=True)
    (folder / "data" / "quests" / "riparia.json").write_text(quests, encoding="utf-8")
    return folder


def publish(build: Path, out: Path, prev_files: dict | None) -> tuple[dict, dict]:
    """What tools/build_exe.py uploads for a build, served from file:// URLs: (release, file list)."""
    from tools import build_exe
    out.mkdir(parents=True, exist_ok=True)
    files = build_exe.fingerprints(build)
    names = build_exe.patch_names(files, prev_files)
    full, patch, lst = out / "full.zip", out / "update.zip", out / "files.json"
    build_exe.write_zip(full, build, files)
    build_exe.write_zip(patch, build, names)
    lst.write_text(json.dumps({"version": "x", "files": files, "update_zip": names}), encoding="utf-8")
    rel = {"version": "v1.2.1", "notes": "", "exe_zip_url": full.as_uri(), "exe_zip_size": full.stat().st_size,
           "patch_zip_url": patch.as_uri(), "patch_zip_size": patch.stat().st_size, "files_url": lst.as_uri()}
    return rel, {"files": files, "update_zip": names}


def test_small_update() -> None:
    print("small updates (only the changed files)")
    from tools import build_exe
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_exeupd_"))
    try:
        libs = {"Qt6Core.dll": "qt" * 5000, "cv2/cv2.pyd": "cv" * 5000, "base_library.zip": "py 1"}
        old = make_build(tmp / "v1.2.0", "1.2.0", libs, '{"quests": []}')
        old_files = build_exe.fingerprints(old)
        new = make_build(tmp / "v1.2.1", "1.2.1", {**libs, "base_library.zip": "py 2"}, '{"quests": [1]}')
        rel, lst = publish(new, tmp / "release", old_files)
        check("update zip: exe, VERSION, data and the one changed library",
              sorted(lst["update_zip"]) == sorted([C.EXE_NAME, "VERSION", "data/quests/riparia.json",
                                                    "_internal/base_library.zip", "_internal/lib.dll"]),
              str(lst["update_zip"]))

        installed = tmp / "installed"
        shutil.copytree(old, installed)
        (installed / "config.json").write_text("{}", encoding="utf-8")  # yours: not in any list
        check("an install of the last version can take it", X.small_update(rel, installed) is not None)
        zpath = installed / "_update.zip"
        new_dir = X.prepare(rel, installed, zpath)
        check("only the small zip was downloaded", zpath.stat().st_size == rel["patch_zip_size"])
        check("the new version is complete, libraries copied from the install",
              X.files_needed(lst["files"], new_dir) == [] and (new_dir / C.EXE_NAME).read_text() == "exe 1.2.1"
              and (new_dir / "_internal" / "Qt6Core.dll").read_text() == "qt" * 5000)
        check("...and holds nothing else", sorted(p.relative_to(new_dir).as_posix() for p in new_dir.rglob("*")
                                                 if p.is_file()) == sorted(lst["files"]))

        behind = tmp / "behind"
        shutil.copytree(old, behind)
        (behind / "_internal" / "Qt6Core.dll").write_text("older qt", encoding="utf-8")
        check("an install with an older library needs the full zip", X.small_update(rel, behind) is None)
        new_dir = X.prepare(rel, behind, behind / "_update.zip")
        check("...and gets it", (behind / "_update.zip").stat().st_size == rel["exe_zip_size"]
              and X.files_needed(lst["files"], new_dir) == [])

        broken = tmp / "broken_release"
        rel2, _ = publish(new, broken, old_files)
        with zipfile.ZipFile(broken / "update.zip", "w") as z:  # a damaged update zip
            z.writestr(f"pot-quest-overlay/{C.EXE_NAME}", "not the exe")
            z.writestr("pot-quest-overlay/VERSION", "1.2.1\n")
        rel2["patch_zip_size"] = (broken / "update.zip").stat().st_size
        again = tmp / "again"
        shutil.copytree(old, again)
        new_dir = X.prepare(rel2, again, again / "_update.zip")
        check("a damaged small update falls back to the full zip", X.files_needed(lst["files"], new_dir) == []
              and (new_dir / C.EXE_NAME).read_text() == "exe 1.2.1")

        evil = tmp / "evil_release"
        rel3, lst3 = publish(new, evil, old_files)
        for key in ("files", "update_zip"):
            bad = dict(lst3)
            if key == "files":
                bad["files"] = {**lst3["files"], "../evil.dll": [1, "0" * 64]}
            else:
                bad["update_zip"] = [*lst3["update_zip"], "..\\evil.dll"]
            (evil / "files.json").write_text(json.dumps(bad), encoding="utf-8")
            try:
                X.fetch_file_list(rel3["files_url"])
                check(f"a file list with ../ in '{key}' is refused", False)
            except ValueError:
                check(f"a file list with ../ in '{key}' is refused", True)
        bad = dict(lst3, files={**lst3["files"], "C:/Windows/evil.dll": [1, "0" * 64]})
        (evil / "files.json").write_text(json.dumps(bad), encoding="utf-8")
        target = tmp / "target"
        shutil.copytree(old, target)
        new_dir = X.prepare(rel3, target, target / "_update.zip")
        check("...and the update falls back to the full zip",
              (target / "_update.zip").stat().st_size == rel3["exe_zip_size"]
              and X.files_needed(lst["files"], new_dir) == [])

        no_list = dict(rel, files_url="", patch_zip_url="")
        fresh = tmp / "fresh"
        shutil.copytree(old, fresh)
        X.prepare(no_list, fresh, fresh / "_update.zip")
        check("a release without the small files: the full zip",
              (fresh / "_update.zip").stat().st_size == rel["exe_zip_size"])
        check("the first exe release's update zip is the exe and data only",
              all(not n.startswith("_internal/") for n in build_exe.patch_names(lst["files"], None)))
    finally:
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
    check("--run only starts the overlay's own tools",
          set(exe_entry.TOOLS) == {"tools.calibrate", "tools.quest_editor", "tools.fetch_potservers"})
    from tools import build_exe
    for mod in exe_entry.TOOLS:
        check(f"...{mod} is in the build", mod in build_exe.HIDDEN)


def test_local_only_kept_out() -> None:
    print("local-only files stay out of the exe")
    from tools import build_exe
    exclude = ROOT / ".git" / "info" / "exclude"
    lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
    local = [l.strip() for l in lines if l.strip().endswith(".py") and l.strip().startswith(("potoverlay/", "tools/"))]
    mods = [l[:-3].replace("/", ".") for l in local]
    missing = [m for m in mods if m not in build_exe.LOCAL_ONLY]
    check("every local-only module is excluded from the build", not missing, ", ".join(missing))
    check("...and the build stops if one gets in anyway", "check_local_only" in build_exe.build.__code__.co_names)


if __name__ == "__main__":
    test_release_zips()
    test_unpack()
    test_swap_rollback()
    test_finish_update()
    test_failed_install()
    test_update_waits_for_clean_up()
    test_small_update()
    test_exe_mode()
    test_local_only_kept_out()
    print("\nALL PASSED" if failures == 0 else f"\n{failures} FAILED")
    sys.exit(1 if failures else 0)
