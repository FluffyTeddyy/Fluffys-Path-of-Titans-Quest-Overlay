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
    CODE_CHARS, CODE_WORDS, PartyMember, PartyWorker, check_relay_url, make_room_code, normalize_code, post_json,
    room_id,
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
        self.full_hits: list[dict] = []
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
        if self.path.startswith("/full/"):
            with self.server.lock:
                self.server.full_hits.append(body)
            raw = json.dumps({"error": "room full"}).encode("utf-8")
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if self.path.startswith("/malformed/"):
            out = {
                "members": [
                    "not-a-dict",
                    {"id": "stale", "name": "Stale", "map": "riparia", "x": 1, "y": 1, "age_ms": 99_000},
                    {"id": "badage", "name": "BadAge", "map": "riparia", "x": 1, "y": 1, "age_ms": "nope"},
                    {"id": "badxy", "name": "BadXY", "map": "<img src=x>", "x": "oops", "y": 2, "color": "red",
                     "age_ms": 100},
                    {"id": "good", "name": "GoodFriend", "map": "riparia", "x": 500, "y": 600, "color": "#7cff6b",
                     "age_ms": 100},
                ]
            }
            raw = json.dumps(out).encode("utf-8")
            self.send_response(200)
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
    prefix, sep, suffix = code.partition("-")
    check("generated code looks like WORD-XXXXXX with unambiguous chars",
          sep == "-" and prefix in CODE_WORDS and len(suffix) == 6
          and all(ch in CODE_CHARS for ch in suffix)
          and not any(ch in "0O1IL" for ch in suffix), code)
    check("room_id ignores case, spaces and dashes",
          room_id(code) == room_id(code.lower().replace("-", " ")) and len(room_id(code)) == 32)
    check("legacy 4-char codes remain valid", len(room_id("REX-1234")) == 32)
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

        # End-to-end PartyWorker: fatal 403 room full stops immediately without sending a leave POST.
        full_status: list[str] = []
        wf = PartyWorker(f"{url}/full", code, "Latecomer", lambda: pos_a)
        wf.status_changed.connect(full_status.append)
        wf.start()
        wf.wait(3000)
        QCoreApplication.processEvents()
        with srv.lock:
            fh = list(srv.full_hits)
        check("PartyWorker exits immediately on 403 room full without leave POST",
              not wf.isRunning() and len(fh) == 1 and not fh[0].get("leave")
              and any("16 players" in s for s in full_status), f"{len(fh)} hits, {full_status}")

        # End-to-end PartyWorker: malformed/stale entries don't break valid peers in the same payload.
        mal_got: list = []
        wm = PartyWorker(f"{url}/malformed", code, "Tester", lambda: pos_a)
        wm.members_changed.connect(mal_got.append)
        wm.start()
        try:
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not any(mal_got):
                QCoreApplication.processEvents()
                time.sleep(0.05)
        finally:
            wm.stop()
            wm.wait(3000)
        ms = next((x for x in mal_got if x), [])
        by_id = {m.id: m for m in ms}
        check("malformed relay entries sanitized while valid peer still arrives",
              set(by_id) == {"badxy", "good"} and by_id["badxy"].x is None and by_id["badxy"].map == ""
              and by_id["badxy"].color == "#3fd2ff" and by_id["good"].x == 500.0, str(by_id))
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

    # Regression: real Cloudflare Worker relay/src/index.js behavior (if node is installed).
    import shutil
    import subprocess
    if shutil.which("node"):
        src = (C.ROOT / "relay" / "src" / "index.js").read_text(encoding="utf-8")
        harness = (
            src.replace('import { DurableObject } from "cloudflare:workers";',
                        'class DurableObject { constructor(ctx, env) { this.ctx = ctx; this.env = env; } }')
               .replace("export default {", "const defaultExport = {")
               .replace("export class ", "class ")
            + """
(async () => {
  const room = new PartyRoom(null, null);
  const env = { PARTY_ROOM: { getByName: () => room } };
  const post = (body, p = '/room/1234567890abcdef') =>
    defaultExport.fetch(new Request('https://x.dev' + p, { method: 'POST', body: typeof body === 'string' ? body : JSON.stringify(body) }), env);
  if ((await defaultExport.fetch(new Request('https://x.dev/room/1234567890abcdef', { method: 'GET' }), env)).status !== 405) throw '405';
  const rlEnv = { ...env, PARTY_LIMIT: { limit: async () => ({ success: false }) } };
  if ((await defaultExport.fetch(new Request('https://x.dev/room/1234567890abcdef', { method: 'POST', body: '{}' }), rlEnv)).status !== 429) throw '429';
  if ((await post({ id: 'a' }, '/room/bad')).status !== 400) throw 'bad room';
  if ((await post('x'.repeat(2100))).status !== 413) throw '413';
  if ((await post({ id: [] })).status !== 400) throw 'array id';
  const r2 = await post({ id: 'p1', token: 'tok1', name: 'Alice', map: 'riparia', x: 10, y: 20 });
  const j2 = await r2.json();
  if (r2.status !== 200 || j2.members[0].token !== undefined) throw 'sync';
  if ((await post({ id: 'p1', token: 'bad', name: 'X' })).status !== 403) throw 'spoof';
  if ((await post({ id: 'p1', token: 'bad', leave: true })).status !== 403) throw 'kick';
  const r5 = await post({ id: 'p2', token: 'tok2', name: 'Bob', map: '<img src=x>', x: 1, y: 2 });
  const bob = (await r5.json()).members.find(m => m.id === 'p2');
  if (bob.map !== '' || bob.x !== null) throw 'map sanitize';
  for (let i = 3; i <= 16; i++) await post({ id: 'p' + i, token: 't' + i, name: 'U' + i });
  const full = await post({ id: 'p17', token: 't17', name: 'Spy' });
  const fj = await full.json();
  if (full.status !== 403 || fj.members !== undefined) throw 'full leak';
  if ((await post({ id: 'p1', token: 'tok1', leave: true })).status !== 200 || room.members.has('p1')) throw 'leave';
  room._prune(Date.now() + 20000);
  if (room.members.size !== 0) throw 'ttl prune';
})().catch(e => { console.error(e); process.exit(1); });
"""
        )
        res = subprocess.run(["node"], input=harness, text=True, capture_output=True, timeout=15)
        check("relay/src/index.js Worker enforces auth, limits, sanitization and TTL",
              res.returncode == 0, res.stderr.strip())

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
        PartyMember("4", "NoPos", "gondwa_tlc", None, None, "#ff9f40"),     # no position yet -> skipped
    ])
    mm = tr._party_minimap_markers(loc, fix, "gondwa_tlc", 200, 200, "circle", 6.0)
    check("only same-map friends on minimap", [m.label for m in mm] == ["Near", "Far"], str([m.label for m in mm]))
    check("near friend is inside, far friend is offscreen arrow",
          mm[0].inside and not mm[1].inside and abs(mm[1].angle) < 0.05)

    legend = tr._legend({"Bones": "#eee"}, "gondwa_tlc")
    party_legend = [it for it in legend if len(it) == 3 and it[2] == "player"]
    check("same-map friends with positions appear in legend",
          party_legend == [("Far", "#ff6bd6", "player"), ("Near", "#3fd2ff", "player")], str(party_legend))

    # Smoke-test drawing an offscreen player arrow (white-outlined arrow path).
    from PySide6.QtGui import QImage, QPainter
    from potoverlay.overlay import draw_marker
    img = QImage(100, 100, QImage.Format_ARGB32_Premultiplied)
    img.fill(0)
    p = QPainter(img)
    draw_marker(p, 50.0, 50.0, mm[1], 7.0, "#ffffff", False)
    p.end()
    check("offscreen player arrow paints cleanly", not img.isNull() and any(img.bits()))

    view = MapView(fix, np.array([[0, 0], [800, 0], [800, 600], [0, 600]], np.float64), (50.0, 50.0, 800.0, 600.0))
    vm = tr._party_view_markers(view, loc, "gondwa_tlc", 1920, 1200)
    check("big map clips to viewport and filters map", [m.label for m in vm] == ["Near"], str([m.label for m in vm]))

    print("\nALL PASSED" if failures == 0 else f"\n{failures} FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
