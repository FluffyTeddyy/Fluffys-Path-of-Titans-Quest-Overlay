"""Startup check for newer quest data (offline: Potservers' answer is faked).

    python -m tests.test_update_check
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from potoverlay import config as C
import potoverlay.updates as U
from potoverlay.quests import QuestDB

failures = 0


def check(name, cond, detail=""):
    global failures
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({detail})" if detail else ""))
    failures += not cond


def wait_for(app, checker, seconds=3.0):
    got = []
    checker.available.connect(lambda r, l: got.append((r, l)))
    checker.check()
    end = time.time() + seconds
    while time.time() < end and not got:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    return got


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_check_"))
    C.QUESTS_DIR, C.DATA_DIR = tmp / "quests", tmp
    db = QuestDB("riparia", data_updated_at="2026-10-20T14:11:46Z")
    db.save(C.quest_file("riparia"))

    print("data date stamping")
    check("quest file keeps its data date", QuestDB.load(C.quest_file("riparia"), "riparia").data_updated_at
          == "2026-10-20T14:11:46Z")
    check("app reads it", U.local_data_date() == "2026-10-20T14:11:46Z", U.local_data_date())

    print("update check")
    real_remote = U.remote_data_date
    U.remote_data_date = lambda timeout=15.0: "2026-11-12T23:08:25Z"
    got = wait_for(app, U.UpdateChecker())
    check("newer data on Potservers -> notification", got == [("2026-11-12T23:08:25Z", "2026-10-20T14:11:46Z")],
          str(got))

    U.remote_data_date = lambda timeout=15.0: "2026-10-20T14:11:46Z"
    check("same data -> no notification", wait_for(app, U.UpdateChecker(), 1.0) == [])

    def offline(timeout=15.0):
        raise OSError("no internet")
    U.remote_data_date = offline
    check("offline -> quietly nothing", wait_for(app, U.UpdateChecker(), 1.0) == [])

    t = time.perf_counter()
    U.remote_data_date = lambda timeout=15.0: (time.sleep(2), "2026-11-12T00:00:00Z")[1]
    U.UpdateChecker().check()
    check("check doesn't hold up the app (runs in the background)", time.perf_counter() - t < 0.1,
          f"{1000 * (time.perf_counter() - t):.0f} ms")

    print("check for a new version (About page)")
    C.app_version = lambda root=None: "1.2.9"
    C.ROOT, C.FROZEN = tmp, False

    def release(version, zip_url="https://example/x-Python.zip", exe_zip_url=""):
        return lambda app: {"version": version, "zip_url": zip_url, "exe_zip_url": exe_zip_url}
    state = U.app_version_state
    check("newer release -> new", state({}, release("v1.2.10")) == ("new", "v1.2.10"))
    check("same version -> current", state({}, release("v1.2.9")) == ("current", "v1.2.9"))
    check("older release -> current", state({}, release("v1.2.8"))[0] == "current")
    check("no release at all -> current", state({}, lambda app: None) == ("current", ""))
    check("updates turned off -> off", state({"check_for_app_updates": False}, release("v1.2.10"))[0] == "off")
    C.FROZEN = True
    check("exe edition without the exe zip -> no_zip", state({}, release("v1.2.10"))[0] == "no_zip")
    check("exe edition with it -> new", state({}, release("v1.2.10", exe_zip_url="https://e/x.zip"))[0] == "new")
    C.FROZEN = False
    (tmp / ".git").mkdir()
    check("git checkout -> git", state({}, release("v1.2.10"))[0] == "git")
    (tmp / ".git").rmdir()

    def run_checker(fake):
        got = []
        U.app_version_state = fake
        checker = U.AppVersionChecker()
        checker.done.connect(lambda *a: got.append(a))
        checker.check({})
        end = time.time() + 3
        while time.time() < end and not got:
            app.processEvents()
            time.sleep(0.02)
        U.app_version_state = state
        return got
    got = run_checker(lambda cfg: ("new", "v1.2.10"))
    check("checker tells the panel what it found", got == [("new", "v1.2.10", "")], str(got))

    def no_internet(cfg):
        raise OSError("no internet")
    got = run_checker(no_internet)
    check("offline -> error with the reason", got == [("error", "", "no internet")], str(got))

    print("updates.py redirect/size guards, corrupt local date, and download_maps()")
    import io
    import shutil
    import urllib.request

    # Corrupt quest JSON is skipped and min(dates) is returned across valid maps.
    (C.QUESTS_DIR / "corrupt.json").write_text("{broken", encoding="utf-8")
    QuestDB("gondwa", data_updated_at="2026-09-01T00:00:00Z").save(C.quest_file("gondwa"))
    check("local_data_date skips corrupt JSON and picks oldest date",
          U.local_data_date() == "2026-09-01T00:00:00Z", U.local_data_date())

    # _SameHostRedirect blocks non-HTTPS and cross-host redirects.
    redir = U._SameHostRedirect()
    req = urllib.request.Request(U.QUESTS_URL)
    blocked = 0
    for target in ("http://potservers.net/api/v1/quests", "https://evil.example/quests", "file:///C:/win.ini"):
        try:
            redir.redirect_request(req, None, 302, "Found", {}, target)
        except ValueError:
            blocked += 1
    check("_SameHostRedirect blocks http, cross-host and file redirects", blocked == 3, f"{blocked}/3")

    # remote_data_date caps response size.
    real_opener = U._OPENER

    class _HugeResp(io.BytesIO):
        def __enter__(self):
            return self
        def __exit__(self, *a):
            self.close()

    class _FakeOpener:
        def open(self, request, timeout=15.0):
            return _HugeResp(b"x" * (U.MAX_QUESTS_LIST_BYTES + 5))

    U._OPENER = _FakeOpener()
    U.remote_data_date = real_remote
    try:
        try:
            U.remote_data_date()
            capped = False
        except ValueError:
            capped = True
    finally:
        U._OPENER = real_opener
    check("remote_data_date rejects oversized response", capped)

    # download_maps() deduplication, partial offline resilience, and first-run failure hints.
    import potoverlay.app as A
    import tools.fetch_potservers as FP
    saved_maps_dir = C.MAPS_DIR
    C.MAPS_DIR = tmp / "maps"
    C.MAPS_DIR.mkdir(exist_ok=True)
    real_fetch_map = FP.fetch_map
    real_exec = QMessageBox.exec
    seen_calls: list[tuple[str, bool]] = []
    shown_boxes: list[str] = []
    QMessageBox.exec = lambda self: (shown_boxes.append(self.text()), 0)[1]
    try:
        FP.fetch_map = lambda name, refresh, image=False: seen_calls.append((name, image))
        ok_partial = A.download_maps(outdated=["riparia"], missing=["riparia", "gondwa_tlc"])
        check("download_maps deduplicates targets and passes image=True only for outdated",
              ok_partial and seen_calls == [("riparia", True), ("gondwa_tlc", False)], str(seen_calls))

        def fail_net(name, refresh, image=False):
            raise OSError("network unreachable")

        FP.fetch_map = fail_net
        check("download_maps partial update returns True when offline",
              A.download_maps(missing=["gondwa_tlc"]) is True)

        shown_boxes.clear()
        check("download_maps first-run failure returns False and shows internet hint",
              A.download_maps() is False and bool(shown_boxes) and "internet" in shown_boxes[-1].lower())

        def fail_perm(name, refresh, image=False):
            raise PermissionError("Access is denied")

        FP.fetch_map = fail_perm
        shown_boxes.clear()
        check("download_maps permission failure suggests moving out of protected folders",
              A.download_maps() is False and bool(shown_boxes) and "Documents/Program Files" in shown_boxes[-1])

        # Successful first-run download returns True (QProgressDialog.close() must not trigger canceled).
        def ok_first_run(name, refresh, image=False, retries=4, cancel=None):
            (C.MAPS_DIR / f"{name}.webp").write_bytes(b"fake")

        FP.fetch_map = ok_first_run
        shown_boxes.clear()
        check("download_maps first-run success returns True without error dialog",
              A.download_maps() is True and not shown_boxes)

        # User clicking Cancel / Skip for now aborts promptly without showing an error dialog.
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QProgressDialog, QPushButton

        def slow_cancelable(name, refresh, image=False, retries=4, cancel=None):
            if cancel is not None and cancel.wait(5.0):
                raise InterruptedError("cancelled")

        FP.fetch_map = slow_cancelable
        real_show = QProgressDialog.show
        seen_btn_texts: list[str] = []

        def auto_cancel_show(self):
            real_show(self)
            btn = self.findChild(QPushButton)
            if btn is not None:
                seen_btn_texts.append(btn.text())
                QTimer.singleShot(50, btn.click)

        QProgressDialog.show = auto_cancel_show
        try:
            shown_boxes.clear()
            t0 = time.monotonic()
            res_cancel = A.download_maps()
            check("download_maps first-run Cancel exits quickly with False and no error box",
                  res_cancel is False and not shown_boxes and time.monotonic() - t0 < 2.0
                  and seen_btn_texts[-1:] == ["Cancel"],
                  f"res={res_cancel}, dt={time.monotonic()-t0:.2f}s, btn={seen_btn_texts[-1:]}")

            shown_boxes.clear()
            t0 = time.monotonic()
            res_skip = A.download_maps(missing=["gondwa_tlc"])
            check("download_maps partial Skip for now exits quickly with True and no error box",
                  res_skip is True and not shown_boxes and time.monotonic() - t0 < 2.0
                  and seen_btn_texts[-1:] == ["Skip for now"],
                  f"res={res_skip}, dt={time.monotonic()-t0:.2f}s, btn={seen_btn_texts[-1:]}")
        finally:
            QProgressDialog.show = real_show
    finally:
        FP.fetch_map = real_fetch_map
        QMessageBox.exec = real_exec
        C.MAPS_DIR = saved_maps_dir
        shutil.rmtree(tmp, ignore_errors=True)

    print("\nALL PASSED" if failures == 0 else f"\n{failures} FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
