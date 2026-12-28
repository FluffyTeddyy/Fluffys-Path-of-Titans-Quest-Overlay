"""The data updater, offline: the network is replaced by a fake Potservers.

    python -m tests.test_updater

Checks that a patch's removed quests disappear, new ones appear, unchanged map images aren't
downloaded again (but a picture from before the map was redrawn is), and an interrupted update
continues instead of starting over.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

from potoverlay import config as C
import tools.build_quests as B
import tools.fetch_potservers as F

failures = 0


def check(name, cond, detail=""):
    global failures
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({detail})" if detail else ""))
    failures += not cond


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="potoverlay_update_"))
    raw = tmp / "potservers"
    (raw / "quests").mkdir(parents=True)
    src = C.DATA_DIR / "potservers"
    shutil.copy(src / "map_riparia.json", raw / "map_riparia.json")
    listing = json.loads((src / "quests.json").read_text(encoding="utf-8"))
    rip = [q for q in listing["data"] if q["map"] == "riparia"][:40]
    for q in rip:
        shutil.copy(src / "quests" / f"{q['id']}.json", raw / "quests" / f"{q['id']}.json")
    (tmp / "maps").mkdir()
    (tmp / "maps" / "riparia.webp").write_bytes(b"old image")
    (tmp / "quests").mkdir()

    # The "patch": quest 0 is removed, quest 1 is new (a copy under a new id), the rest unchanged.
    removed, kept = rip[0], rip[1:]
    new = dict(rip[1], id="patch_new_quest", name="Brand New Quest",
               url="https://potservers.net/api/v1/quests/patch_new_quest")
    new_detail = json.loads((src / "quests" / f"{rip[1]['id']}.json").read_text(encoding="utf-8"))
    new_detail["data"].update(id="patch_new_quest", name="Brand New Quest")
    server_list = {"data": kept + [new], "meta": {"updated_at": "2026-11-12T00:00:00Z"}}
    calls: list[str] = []

    def fake_fetch(url: str) -> bytes:
        calls.append(url)
        if url.endswith("/quests"):
            return json.dumps(server_list).encode()
        if "/maps/riparia/image" in url:
            return b"new image"
        if url.endswith("/maps/riparia"):
            return (src / "map_riparia.json").read_bytes()  # same map version as before
        if url.endswith("patch_new_quest"):
            return json.dumps(new_detail).encode()
        qid = url.rsplit("/", 1)[1]
        return (src / "quests" / f"{qid}.json").read_bytes()

    F.fetch, F.RAW, B.RAW = fake_fetch, raw, raw
    C.MAPS_DIR, C.QUESTS_DIR = tmp / "maps", tmp / "quests"

    print("update after a game patch (fake Potservers)")
    F.fetch_map("riparia", refresh=True)
    check("unchanged map image not downloaded again", not any("/image" in u for u in calls)
          and (tmp / "maps" / "riparia.webp").read_bytes() == b"old image")

    # A picture from before the map was redrawn is downloaded again at start (app.main).
    import hashlib
    real_outdated = C.OUTDATED_MAPS
    C.OUTDATED_MAPS = {"riparia": {hashlib.sha1(b"old image").hexdigest()}, "gondwa": {"0" * 40}}
    try:
        check("picture from before the map was redrawn noticed", C.outdated_maps() == ["riparia"],
              str(C.outdated_maps()))
        calls.clear()
        F.fetch_map("riparia", refresh=False, image=True)
        C._sha1_cache.clear()
        check("outdated picture downloaded again", (tmp / "maps" / "riparia.webp").read_bytes() == b"new image"
              and C.outdated_maps() == [], str(calls))
    finally:
        C.OUTDATED_MAPS = real_outdated
    check("newly added map missing on disk is noticed",
          C.missing_maps(("riparia", "gondwa_tlc")) == ["gondwa_tlc"],
          str(C.missing_maps(("riparia", "gondwa_tlc"))))
    (tmp / "maps" / "riparia.webp").write_bytes(b"old image")

    # Interrupt the quest download half way, then run again.
    real_save, n = F.save, {"saved": 0}

    def flaky_save(path, data):
        if path.parent.name == "quests" and n["saved"] >= 15:
            raise KeyboardInterrupt
        real_save(path, data)
        if path.parent.name == "quests":
            n["saved"] += 1
    F.save = flaky_save
    try:
        F.fetch_quests(("riparia",), refresh=True)
    except KeyboardInterrupt:
        pass
    F.save = real_save
    time.sleep(0.05)
    calls.clear()
    F.fetch_quests(("riparia",), refresh=True)
    detail_calls = [u for u in calls if "/quests/" in u]
    check("interrupted update continues instead of starting over",
          len(detail_calls) == len(kept) + 1 - 15, f"{len(detail_calls)} re-downloaded of {len(kept) + 1}")
    check("finished update clears its progress marker", not (raw / ".refresh_in_progress").exists())
    check("removed quest's old file deleted", not (raw / "quests" / f"{removed['id']}.json").exists())

    B.build_map("riparia")
    names = {q["name"] for q in json.loads((tmp / "quests" / "riparia.json").read_text(encoding="utf-8"))["quests"]}
    check("new quest in the quest list", "Brand New Quest" in names)

    # And the builder alone ignores a stale file even if one is lying around.
    shutil.copy(src / "quests" / f"{removed['id']}.json", raw / "quests" / f"{removed['id']}.json")
    stale_name = json.loads((src / "quests" / f"{removed['id']}.json").read_text(encoding="utf-8"))["data"]["name"]
    still_listed = any(q["name"] == stale_name for q in kept)
    B.build_map("riparia")
    out = json.loads((tmp / "quests" / "riparia.json").read_text(encoding="utf-8"))["quests"]
    ids = {q.get("id") for q in out}
    check("builder skips quests no longer in Potservers' list", removed["id"] not in ids,
          f"{stale_name} (same name still listed elsewhere: {still_listed})")

    # Security: only HTTPS potservers.net URLs are accepted, and unsafe quest IDs cannot escape quests/.
    bad_urls = ("http://potservers.net/api/v1/quests", "https://evil.example/x", "file:///C:/Windows/win.ini")
    rejected = 0
    for u in bad_urls:
        try:
            F.check_url(u)
        except ValueError:
            rejected += 1
    check("check_url allows https://potservers.net and rejects http/other hosts/file",
          F.check_url("https://potservers.net/api/v1/maps/gondwa_tlc") == "https://potservers.net/api/v1/maps/gondwa_tlc"
          and rejected == len(bad_urls), f"{rejected}/{len(bad_urls)} rejected")
    evil_list = {"data": [{"id": "../../escaped", "map": "riparia", "url": "https://potservers.net/api/v1/quests/x"}],
                 "meta": {"updated_at": "2026-11-12T00:00:00Z"}}
    (raw / "quests.json").write_text(json.dumps(evil_list), encoding="utf-8")
    calls.clear()
    F.fetch_quests(("riparia",), refresh=False)
    check("unsafe quest IDs with path traversal are ignored", not calls and not (tmp / "escaped.json").exists())

    # Security: build_item_colors rejects traversal marker IDs and non-Potservers icon URLs.
    import tools.build_item_colors as BIC
    bad_icon_cases = [
        ("../../escaped", "https://potservers.net/icon.png"),
        ("valid_id", "file:////198.51.100.1/share/icon.png"),
        ("valid_id", "http://127.0.0.1/icon.png"),
    ]
    bic_rejected = 0
    for k, u in bad_icon_cases:
        try:
            BIC.icon(k, u)
        except ValueError:
            bic_rejected += 1
    check("build_item_colors rejects traversal IDs and unsafe icon URLs", bic_rejected == len(bad_icon_cases),
          f"{bic_rejected}/{len(bad_icon_cases)}")

    # Security: map names with path traversal are rejected by config path helpers.
    bad_maps = ("../../config", "a/b", "C:evil", "riparia\n", "")
    qf_rejected = 0
    for bm in bad_maps:
        try:
            C.quest_file(bm)
        except ValueError:
            qf_rejected += 1
    check("config rejects unsafe map names",
          qf_rejected == len(bad_maps) and all(C.map_image_path(bm) is None for bm in bad_maps))

    # Regression: an interrupted map image download during --refresh still retries on next run.
    mdata = json.loads((src / "map_riparia.json").read_text(encoding="utf-8"))
    for im in mdata["data"]["images"]:
        if im["size"] == 4096 and im["format"] == "webp":
            im["url"] = im["url"] + "_v2"
    v2_bytes = json.dumps(mdata).encode("utf-8")
    fail_once = {"img": True}

    def flaky_map_fetch(url: str) -> bytes:
        if url.endswith("/maps/riparia"):
            return v2_bytes
        if "/maps/riparia/image" in url:
            if fail_once["img"]:
                fail_once["img"] = False
                raise RuntimeError("network drop mid-image")
            return b"v2 image"
        raise AssertionError(f"unexpected URL {url}")

    F.fetch = flaky_map_fetch
    (tmp / "maps" / "riparia.webp").write_bytes(b"v1 image")
    try:
        F.fetch_map("riparia", refresh=True)
    except RuntimeError:
        pass
    F.fetch_map("riparia", refresh=True)
    check("interrupted map image refresh retries on next run",
          (tmp / "maps" / "riparia.webp").read_bytes() == b"v2 image")

    # Shared netutil helpers and cancelable fetch().
    import threading
    import urllib.request
    from potoverlay import netutil
    check("netutil.check_https_host accepts exact HTTPS host",
          netutil.check_https_host("https://potservers.net/api/v1/quests", "potservers.net")
          == "https://potservers.net/api/v1/quests")
    net_bad = 0
    for bad in ("http://potservers.net/x", "https://evil.example/x", "file:///C:/win.ini"):
        try:
            netutil.check_https_host(bad, "potservers.net")
        except ValueError:
            net_bad += 1
    check("netutil.check_https_host rejects http/other-host/file", net_bad == 3)
    redir = netutil.SameHostRedirect("potservers.net")
    try:
        redir.redirect_request(urllib.request.Request("https://potservers.net/a"), None, 302, "Found", {},
                               "https://evil.example/b")
        redir_ok = False
    except ValueError:
        redir_ok = True
    check("netutil.SameHostRedirect rejects cross-host redirects", redir_ok)

    # Cancel event aborts real fetch() immediately before any network call.
    import importlib
    F_real = importlib.reload(F)
    ev = threading.Event()
    ev.set()
    try:
        F_real.fetch("https://potservers.net/api/v1/quests", retries=2, cancel=ev)
        aborted = False
    except InterruptedError:
        aborted = True
    check("fetch_potservers.fetch honors cancel Event before network access", aborted)

    # Calibrate CountdownBanner runs and cancels cleanly.
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from tools.calibrate import CountdownBanner
    QApplication.instance() or QApplication(sys.argv)
    mon = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    b1 = CountdownBanner(mon, 2.0)
    QTimer.singleShot(50, b1._cancel)
    check("calibrate CountdownBanner returns False when cancelled", b1.run() is False and b1.cancelled)
    b2 = CountdownBanner(mon, 0.05)
    check("calibrate CountdownBanner returns True when countdown finishes", b2.run() is True and not b2.cancelled)

    shutil.rmtree(tmp, ignore_errors=True)
    print("\nALL PASSED" if failures == 0 else f"\n{failures} FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
