"""The tray's "Update quest data": runs in the background while the overlay keeps working,
shows progress, then reloads by itself. Offline: the real updater is swapped for a fake one.

    python -m tests.test_update_flow
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")

from PySide6.QtWidgets import QApplication  # noqa: E402

from potoverlay import config as C  # noqa: E402

failures = 0


def check(name, cond, detail=""):
    global failures
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({detail})" if detail else ""))
    failures += not cond


FAKE_UPDATER = r"""
import json, sys, time
from pathlib import Path
q = Path(sys.argv[1])
print("[riparia] map image unchanged, kept", flush=True)
print("quests: 10 for riparia, 10 to download (~0 min)", flush=True)
for i in (5, 10):
    time.sleep(0.6)
    print(f"  {i}/10", flush=True)
if sys.argv[2] == "fail":
    print("giving up on https://potservers.net/api/v1/quests/x", flush=True)
    sys.exit(1)
d = json.loads(q.read_text(encoding="utf-8"))
d["quests"].append({"name": "Brand New Quest", "points": [[1, 1]], "aliases": [], "color": ""})
q.write_text(json.dumps(d), encoding="utf-8")
print("done", flush=True)
"""


def run(app_cls, qapp, outcome: str, trigger: str = "menu", auto: bool = True,
        bad_cmd: bool = False) -> tuple:
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_flow_"))
    (tmp / "quests").mkdir()
    shutil.copy(C.ROOT / "data" / "quests" / "riparia.json", tmp / "quests" / "riparia.json")
    fake = tmp / "fake_updater.py"
    fake.write_text(FAKE_UPDATER, encoding="utf-8")
    C.QUESTS_DIR = tmp / "quests"

    app = app_cls(qapp)
    real_command = C.module_command  # the update runs the fake updater instead of the real one
    try:
        app.open_panel()  # progress shows on its Home page
        notes: list[tuple[str, str]] = []
        app._notify = lambda title, text, is_update=False: notes.append((title, text))
        if bad_cmd:
            C.module_command = lambda *a: (str(tmp / "nonexistent_updater_binary.exe"), [])
        else:
            C.module_command = lambda *a: (sys.executable, [str(fake), str(tmp / "quests" / "riparia.json"), outcome])
        app.cfg["auto_update_data"] = auto
        tracker_before = app.tracker
        if trigger == "menu":
            app.run_data_update()
        else:  # what the launch check does when Potservers has newer data
            app.on_data_update("2026-11-12T23:08:25Z", "2026-10-20T14:11:46Z")
        menu_texts, tracker_alive = set(), True
        end = time.time() + 20
        while time.time() < end:
            qapp.processEvents()
            if app._update_proc is None:
                break  # finished (and possibly reloaded) during that processEvents
            menu_texts.add((app.act_update.text() if app.act_update else "") + " | " + app.panel.data_text.text())
            tracker_alive &= tracker_before.isRunning()
            time.sleep(0.05)
        for _ in range(20):
            qapp.processEvents()
            time.sleep(0.02)
        app.panel.sync_live()
        final = f"{app.panel.data_btn.text()} ({'enabled' if app.panel.data_btn.isEnabled() else 'disabled'})"
        return (notes, menu_texts, tracker_alive, final, app.tracker is not tracker_before)
    finally:
        C.module_command = real_command
        if app._update_proc is not None:
            app._update_proc.kill()
            app._update_proc.waitForFinished(2000)
        app.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_flowcfg_"))
    cfg = C.load_config()
    cfg.update(toggle_hotkey="", refresh_hotkey="", check_for_data_updates=False)
    (tmp / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    C.CONFIG_PATH = tmp / "config.json"
    qapp = QApplication(sys.argv)
    qapp.setQuitOnLastWindowClosed(False)
    from potoverlay.app import App

    try:
        print("update succeeds")
        notes, menus, alive, final_menu, reloaded = run(App, qapp, "ok")
        titles = [t for t, _ in notes]
        check("says it runs in the background and you can keep playing",
              any("background" in t.lower() and "keep playing" in x.lower() for t, x in notes), str(titles))
        check("progress shown in the tray menu and the panel", any("5/10 quests" in m and "keep playing" in m.lower()
                                                                   and m.count("5/10") == 2 for m in menus),
              str(sorted(menus)))
        check("overlay kept working during the update", alive)
        check("reloaded by itself when done", reloaded)
        done = [x for t, x in notes if t == "Quest data updated"]
        check("finish message says what changed", bool(done) and "1 new" in done[0], str(done))
        check("panel back to normal afterwards", final_menu == "Update now (enabled)", final_menu)

        print("launch finds newer data -> updates by itself")
        notes, menus, alive, final_menu, reloaded = run(App, qapp, "ok", trigger="launch")
        first = notes[0] if notes else ("", "")
        check("starts on its own and says so", first[0] == "Updating quest data in the background"
              and "downloading now" in first[1] and "keep playing" in first[1].lower(), first[1][:120])
        check("overlay kept working, then switched by itself", alive and reloaded)

        print("launch finds newer data, auto-update turned off -> only a notification")
        notes, menus, alive, final_menu, reloaded = run(App, qapp, "ok", trigger="launch", auto=False)
        check("offers it instead of starting", [t for t, _ in notes] == ["New quest data available"]
              and not reloaded, str([t for t, _ in notes]))

        print("update fails")
        notes, menus, alive, final_menu, reloaded = run(App, qapp, "fail")
        stopped = [x for t, x in notes if t == "Quest data update stopped"]
        check("failure explained, nothing broken", bool(stopped) and "still uses the current" in stopped[0]
              and "giving up" in stopped[0], str(stopped)[:160])
        check("no reload after a failed update", not reloaded)
        check("can try again from the panel", final_menu == "Update now (enabled)", final_menu)

        print("update fails to start (missing binary)")
        notes, menus, alive, final_menu, reloaded = run(App, qapp, "fail", bad_cmd=True)
        check("FailedToStart clears busy state and re-enables button",
              any(t == "Quest data update stopped" for t, _ in notes) and final_menu == "Update now (enabled)"
              and not reloaded, final_menu)

        print("shutdown with active QProcess, run_tool errors, _resolve_active_map, _tracker_ended")
        sub_tmp = Path(tempfile.mkdtemp(prefix="potoverlay_life_"))
        real_cmd = C.module_command
        try:
            sleeper = sub_tmp / "sleep.py"
            sleeper.write_text("import time; time.sleep(30)\n", encoding="utf-8")
            crasher = sub_tmp / "crash.py"
            crasher.write_text("import sys; print('boom line'); sys.exit(2)\n", encoding="utf-8")
            app = App(qapp)
            warns: list[tuple[str, str]] = []
            app._warn = lambda title, text: warns.append((title, text))
            restarts = [0]
            real_restart = app.restart
            app.restart = lambda: restarts.__setitem__(0, restarts[0] + 1)

            # run_tool surfaces non-zero exit with captured stderr/stdout and restarts once.
            C.module_command = lambda *a: (sys.executable, [str(crasher)])
            app.run_tool("tools.quest_editor")
            end = time.time() + 5
            while time.time() < end and not warns:
                qapp.processEvents()
                time.sleep(0.02)
            check("run_tool reports crashing tool output and restarts",
                  bool(warns) and "boom line" in warns[0][1] and restarts[0] == 1, str(warns))

            # shutdown() cleanly terminates live _update_proc and self.proc without firing callbacks.
            warns.clear()
            notes_after: list = []
            app._notify = lambda *a, **kw: notes_after.append(a)
            C.module_command = lambda *a: (sys.executable, [str(sleeper)])
            app.run_data_update()
            app.run_tool("tools.calibrate")
            time.sleep(0.15)
            qapp.processEvents()
            notes_after.clear()
            warns.clear()
            uproc, tproc = app._update_proc, app.proc
            app.shutdown()
            qapp.processEvents()
            from PySide6.QtCore import QProcess
            check("shutdown stops live _update_proc and self.proc without post-quit callbacks",
                  uproc is not None and uproc.state() == QProcess.NotRunning
                  and tproc is not None and tproc.state() == QProcess.NotRunning
                  and not warns and not notes_after,
                  f"warns={warns}, notes={notes_after}")

            # _resolve_active_map normalizes case and rejects traversal / nonexistent names.
            check("_resolve_active_map normalizes case and rejects unsafe names",
                  App._resolve_active_map("RIPARIA") == "riparia"
                  and App._resolve_active_map("../../evil") in C.list_maps()
                  and App._resolve_active_map("no_such_map") in C.list_maps())

            # Unexpected _tracker_ended clears overlays and sets tracker=None.
            app2 = App(qapp)
            try:
                fake_tr = app2.tracker
                fake_tr._stop = False
                app2._shutting_down = False
                app2.map_screen_open = True
                app2._tracker_ended(fake_tr)
                check("_tracker_ended clears tracker reference and map_screen_open",
                      app2.tracker is None and not app2.map_screen_open
                      and not app2.overlay.state.visible and not app2.map_overlay.state.visible)
                fake_tr.stop()
                fake_tr.wait(3000)
            finally:
                app2.shutdown()
        finally:
            C.module_command = real_cmd
            shutil.rmtree(sub_tmp, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\nALL PASSED" if failures == 0 else f"\n{failures} FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
