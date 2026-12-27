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
from potoverlay.party import PartyMember, PartyWorker, make_room_code, normalize_code, room_id  # noqa: E402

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
        rid = self.path.rsplit("/", 1)[-1]
        now = time.monotonic()
        with self.server.lock:
            room = self.server.rooms.setdefault(rid, {})
            if body.get("leave"):
                room.pop(body["id"], None)
                out = {"ok": True}
            else:
                room[body["id"]] = {
                    "id": body["id"],
                    "name": body.get("name", "Player"),
                    "map": body.get("map", ""),
                    "x": body.get("x"),
                    "y": body.get("y"),
                    "color": body.get("color", "#3fd2ff"),
                    "seen": now,
                }
                out = {
                    "members": [
                        {k: v for k, v in m.items() if k != "seen"} | {"age_ms": int((now - m["seen"]) * 1000)}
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
