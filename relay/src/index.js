import { DurableObject } from "cloudflare:workers";

const TTL_MS = 15_000;
const MAX_MEMBERS = 16;
const ROOM_RE = /^[a-zA-Z0-9_-]{8,64}$/;
const COLOR_RE = /^#[0-9a-fA-F]{6}$/;

export class PartyRoom extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.members = new Map();
  }

  _prune(now) {
    for (const [id, m] of this.members) {
      if (now - m.seen > TTL_MS) {
        this.members.delete(id);
      }
    }
  }

  async sync(entry) {
    const now = Date.now();
    this._prune(now);
    const id = String(entry.id || "").slice(0, 32);
    if (id && (this.members.has(id) || this.members.size < MAX_MEMBERS)) {
      const name = String(entry.name || "Player").trim().slice(0, 24) || "Player";
      const map = String(entry.map || "").trim().slice(0, 32);
      const color = COLOR_RE.test(String(entry.color || "")) ? String(entry.color) : "#3fd2ff";
      const hasPos = Number.isFinite(entry.x) && Number.isFinite(entry.y) && map.length > 0;
      this.members.set(id, {
        id,
        name,
        map: hasPos ? map : "",
        x: hasPos ? Math.round(entry.x * 10) / 10 : null,
        y: hasPos ? Math.round(entry.y * 10) / 10 : null,
        color,
        seen: now,
      });
    }
    const members = [];
    for (const m of this.members.values()) {
      members.push({
        id: m.id,
        name: m.name,
        map: m.map,
        x: m.x,
        y: m.y,
        color: m.color,
        age_ms: now - m.seen,
      });
    }
    return { members };
  }

  async leave(id) {
    this.members.delete(String(id || "").slice(0, 32));
    return { ok: true };
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/health") {
      return Response.json({ ok: true });
    }
    if (request.method !== "POST") {
      return Response.json({ error: "method not allowed" }, { status: 405 });
    }
    const match = url.pathname.match(/^\/room\/([^/]+)$/);
    if (!match || !ROOM_RE.test(match[1])) {
      return Response.json({ error: "invalid room" }, { status: 400 });
    }
    const len = Number(request.headers.get("content-length") || 0);
    if (len > 2048) {
      return Response.json({ error: "payload too large" }, { status: 413 });
    }
    let body;
    try {
      const text = await request.text();
      if (text.length > 2048) {
        return Response.json({ error: "payload too large" }, { status: 413 });
      }
      body = JSON.parse(text);
    } catch {
      return Response.json({ error: "invalid json" }, { status: 400 });
    }
    if (!body || typeof body !== "object" || !body.id) {
      return Response.json({ error: "missing id" }, { status: 400 });
    }
    const stub = env.PARTY_ROOM.getByName(match[1]);
    if (body.leave) {
      return Response.json(await stub.leave(body.id));
    }
    return Response.json(await stub.sync(body));
  },
};
