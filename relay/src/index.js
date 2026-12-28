import { DurableObject } from "cloudflare:workers";

const TTL_MS = 15_000;
const MAX_MEMBERS = 16;
const ROOM_RE = /^[a-zA-Z0-9_-]{8,64}$/;
const COLOR_RE = /^#[0-9a-fA-F]{6}$/;
const MAP_RE = /^[a-z0-9_]{1,32}$/;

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
    const id = typeof entry.id === "string" ? entry.id.trim().slice(0, 32) : "";
    if (!id) {
      return { error: "missing id", status: 400 };
    }
    const token = typeof entry.token === "string" ? entry.token.slice(0, 64) : "";
    const existing = this.members.get(id);
    if (existing && existing.token && token !== existing.token) {
      return { error: "forbidden", status: 403 };
    }
    if (!existing && this.members.size >= MAX_MEMBERS) {
      return { error: "room full", status: 403 };
    }
    const name = String(entry.name || "Player").trim().slice(0, 24) || "Player";
    const mapRaw = typeof entry.map === "string" ? entry.map.trim() : "";
    const map = MAP_RE.test(mapRaw) ? mapRaw : "";
    const color = COLOR_RE.test(String(entry.color || "")) ? String(entry.color) : "#3fd2ff";
    const hasPos = Number.isFinite(entry.x) && Number.isFinite(entry.y) && map.length > 0;
    this.members.set(id, {
      id,
      token: existing?.token || token,
      name,
      map: hasPos ? map : "",
      x: hasPos ? Math.round(entry.x * 10) / 10 : null,
      y: hasPos ? Math.round(entry.y * 10) / 10 : null,
      color,
      seen: now,
    });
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

  async leave(id, token) {
    const cleanId = typeof id === "string" ? id.trim().slice(0, 32) : "";
    const cleanTok = typeof token === "string" ? token.slice(0, 64) : "";
    if (!cleanId) {
      return { error: "missing id", status: 400 };
    }
    const existing = this.members.get(cleanId);
    if (existing && existing.token && cleanTok !== existing.token) {
      return { error: "forbidden", status: 403 };
    }
    this.members.delete(cleanId);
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
    if (env.PARTY_LIMIT) {
      const ip = request.headers.get("cf-connecting-ip") || "unknown";
      const { success } = await env.PARTY_LIMIT.limit({ key: ip });
      if (!success) {
        return Response.json({ error: "rate limited" }, { status: 429 });
      }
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
    if (!body || typeof body !== "object" || Array.isArray(body) || typeof body.id !== "string" || !body.id.trim()) {
      return Response.json({ error: "missing id" }, { status: 400 });
    }
    const stub = env.PARTY_ROOM.getByName(match[1]);
    const out = body.leave ? await stub.leave(body.id, body.token) : await stub.sync(body);
    if (out && out.error) {
      return Response.json({ error: out.error }, { status: out.status || 400 });
    }
    return Response.json(out);
  },
};
