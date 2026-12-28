"""Party position sharing: room codes, relay sync/leave, minimap + big-map markers, and panel UI.

    python -m tests.test_party

Runs against a tiny in-process HTTP mock relay (no internet needed).
"""
from __future__ import annotations

import http.server
import json
import os
import socketserver
import sys
import threading
import time

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")
os.environ["NO_PROXY"] = "127.0.0.1,localhost"

import numpy as np  # noqa: E402
from PySide6.QtCore import QCoreApplication  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from potoverlay import config as C  # noqa: E402
from potoverlay.locator import Fix  # noqa: E402
from potoverlay.mapview import MapView  # noqa: E402
from potoverlay.party import (  # noqa: E402
    PartyMember, PartyWorker, check_relay_url, make_room_code, normalize_code, post_json, room_id,
)

failures = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global failures
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({detail})" if detail else ""))
    failures += not cond


class _MockRelay(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(self):
        self.rooms: dict[str, dict[str, dict]] = {}
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _Handler)


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n).decode("utf-8"))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/secret")
            self.end_headers()
            return
        if self.path == "/full":
            raw = json.dumps({"error": "room full"}).encode("utf-8")
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if self.path == "/huge":
            raw = b'{"members": "' + b"x" * 70000 + b'"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        rid = self.path.rsplit("/", 1)[-1]
        now = time.monotonic()
        with self.server.lock:
            room = self.server.rooms.setdefault(rid, {})
            tok = str(body.get("token") or "")
            existing = room.get(body["id"])
            if existing and existing.get("token") and tok != existing["token"]:
                self.send_response(403)
                self.end_headers()
                return
            if body.get("leave"):
                room.pop(body["id"], None)
                out = {"ok": True}
            else:
                room[body["id"]] = {
                    "id": body["id"],
                    "token": (existing or {}).get("token") or tok,
                    "name": body.get("name", "Player"),
                    "map": body.get("map", ""),
                    "x": body.get("x"),
                    "y": body.get("y"),
                    "color": body.get("color", "#3fd2ff"),
                    "seen": now,
                }
                out = {
                    "members": [
                        {k: v for k, v in m.items() if k not in ("seen", "token")}
                        | {"age_ms": int((now - m["seen"]) * 1000)}
                        for m in room.values()
                    ]
                }
        raw = json.dumps(out).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def main() -> int:
    print("room codes and hashing")
    code = make_room_code()
    check("generated code looks like WORD-1234", "-" in code and len(code) >= 7, code)
    check("room_id ignores case, spaces and dashes",
          room_id(code) == room_id(code.lower().replace("-", " ")) and len(room_id(code)) == 32)
    check("too-short code rejected", room_id("ab") == "")
    check("normalize_code cleans input", normalize_code(" rex-4821! ") == "REX-4821")

    print("two players syncing through a relay")
    srv = _MockRelay()
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    QApplication.instance() or QApplication(sys.argv)
    got_a: list = []
    got_b: list = []
    pos_a = {"map": "gondwa_tlc", "player": np.array([1000.0, 2000.0]), "time": time.monotonic()}
    pos_b = {"map": "gondwa_tlc", "player": np.array([1500.0, 2200.0]), "time": time.monotonic()}
    wa = PartyWorker(url, code, "Teddy", lambda: pos_a)
    wb = PartyWorker(url, code, "Friend", lambda: pos_b)
    wa.members_changed.connect(got_a.append)
    wb.members_changed.connect(got_b.append)
    wa.start()
    wb.start()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not (any(got_a) and any(got_b)):
            QCoreApplication.processEvents()
            time.sleep(0.05)
        check("player A sees player B", bool(got_a and got_a[-1] and got_a[-1][0].name == "Friend"), str(got_a[-1:] if got_a else []))
        check("player B sees player A", bool(got_b and got_b[-1] and got_b[-1][0].name == "Teddy"), str(got_b[-1:] if got_b else []))
        if got_a and got_a[-1]:
            m = got_a[-1][0]
            check("coordinates match", m.map == "gondwa_tlc" and abs(m.x - 1500.0) < 1 and abs(m.y - 2200.0) < 1)

        # Security: redirects, oversized responses, bad URLs, and member impersonation are rejected.
        bad_urls = ("http://evil.example/room/abc", "file:///C:/Windows/win.ini", "")
        bad_rejected = 0
        for u in bad_urls:
            try:
                check_relay_url(u)
            except ValueError:
                bad_rejected += 1
        check("check_relay_url rejects non-HTTPS/file/empty URLs", bad_rejected == len(bad_urls)
              and check_relay_url("https://relay.example/room/12345678") == "https://relay.example/room/12345678")
        try:
            post_json(f"{url}/redirect", {"id": "x"})
            redir_blocked = False
        except ValueError:
            redir_blocked = True
        check("post_json refuses redirects", redir_blocked)
        try:
            post_json(f"{url}/huge", {"id": "x"})
            huge_blocked = False
        except ValueError:
            huge_blocked = True
        check("post_json caps response size", huge_blocked)
        import urllib.error
        try:
            post_json(f"{url}/room/{room_id(code)}", {"id": wa.client_id, "token": "wrong", "leave": True})
            impersonate_blocked = False
        except urllib.error.HTTPError as e:
            impersonate_blocked = e.code == 403
        check("peer cannot kick another member without their token", impersonate_blocked)
    finally:
        wa.stop()
        wb.stop()
        wa.wait(3000)
        wb.wait(3000)
        srv.shutdown()
        srv.server_close()

    with srv.lock:
        leftover = srv.rooms.get(room_id(code), {})
    check("both players cleaned up on leave", len(leftover) == 0, str(leftover))

    from PySide6.QtCore import Qt
    from potoverlay.panel import label as panel_label
    lbl = panel_label("<img src=file://198.51.100.1/share>")
    check("panel labels use Qt.PlainText (no HTML/UNC rich-text injection)", lbl.textFormat() == Qt.PlainText)

    # Regression: stale signals from a previously stopped PartyWorker must not overwrite party state.
    from potoverlay.app import App
    dummy_app = App.__new__(App)
    dummy_app.party = None
    dummy_app.party_members = []
    dummy_app.party_status = "Not in a party"
    dummy_app.tracker = None
    dummy_app.panel = None
    dummy_app._on_party_status(wa, "Connected (2 in room): Ghost")
    dummy_app._on_party_members(wa, [PartyMember("g", "Ghost", "riparia", 1.0, 2.0, "#3fd2ff")])
    check("stale PartyWorker signals ignored after leave",
          dummy_app.party_status == "Not in a party" and dummy_app.party_members == [])

    # Regression: PartyWorker stops retrying with a clear message on HTTP 403 room full.
    from potoverlay.party import _friendly_error
    import io
    err_full = urllib.error.HTTPError("https://r/room/1", 403, "Forbidden", {}, io.BytesIO(b'{"error": "room full"}'))
    msg_full, fatal_full = _friendly_error(err_full)
    check("room-full 403 yields clear fatal message", fatal_full and "16 players" in msg_full, msg_full)

    # Regression: Quest Editor loads a map and escapes objective tooltips cleanly without crashing.
    from tools.quest_editor import Editor
    ed = Editor()
    try:
        check("quest editor initializes without error on real maps", ed.db is not None and len(ed.db.quests) > 0)
        if ed.list.count():
            tt = ed.list.item(0).toolTip()
            check("quest editor objective tooltip is HTML-escaped", not tt or tt.startswith('<p style="white-space:pre">'))
    finally:
        ed.close()

    print("party markers on minimap and big map")
    from potoverlay.app import TrackerWorker
    from potoverlay.quests import QuestDB

    class _FakeLoc:
        work_scale = 0.5
        work_size = (2048, 2048)

        def full_to_minimap(self, fix, pts):
            pts = np.asarray(pts, np.float64).reshape(-1, 2)
            return fix.apply_inverse(pts * self.work_scale)

    loc = _FakeLoc()
    # Identity fix: minimap (0..200) covers full-map (0..400).
    fix = Fix(np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], np.float64), 50, 50)
    tr = TrackerWorker(C.load_config(), QuestDB("gondwa_tlc"))
    tr.set_party_members([
        PartyMember("1", "Near", "gondwa_tlc", 200.0, 200.0, "#3fd2ff"),    # maps to (100, 100) inside
        PartyMember("2", "Far", "gondwa_tlc", 2000.0, 200.0, "#ff6bd6"),    # maps to (1000, 100) outside -> arrow
        PartyMember("3", "OtherMap", "riparia", 200.0, 200.0, "#7cff6b"),   # different map -> skipped
    ])
    mm = tr._party_minimap_markers(loc, fix, "gondwa_tlc", 200, 200, "circle", 6.0)
    check("only same-map friends on minimap", [m.label for m in mm] == ["Near", "Far"], str([m.label for m in mm]))
    check("near friend is inside, far friend is offscreen arrow",
          mm[0].inside and not mm[1].inside and abs(mm[1].angle) < 0.05)

    view = MapView(fix, np.array([[0, 0], [800, 0], [800, 600], [0, 600]], np.float64), (50.0, 50.0, 800.0, 600.0))
    vm = tr._party_view_markers(view, loc, "gondwa_tlc", 1920, 1200)
    check("big map clips to viewport and filters map", [m.label for m in vm] == ["Near"], str([m.label for m in vm]))

    print("\nALL PASSED" if failures == 0 else f"\n{failures} FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
