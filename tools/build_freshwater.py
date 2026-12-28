"""Bake fresh water into data/freshwater/<map>.json (run after tools.fetch_vulnona).

    python -m tools.build_freshwater

Outlines come from the map image: water is told from land by its colour on that map (learned
from water and land spawns), and water joined to the sea is never fresh. VulnonaMAP guides which
inland water counts: next to one of its lakes, ponds or rivers (Gondwa, Panjura), or to one of its
water names (Riparia, where it has names only; big water there counts without one). Its rivers
also bridge small gaps in a stream and count as joins to the sea.

VulnonaMAP uses its own coordinates; they're fitted onto ours with the waystones both have
(typically ~0.4 grid units off, 3 px on the 4096 px map).

Maps in REDRAWN (Riparia: only its picture was redrawn, the water in game is the same) are left
alone by the normal build. Their fresh water is the one traced on the old picture, with the
outlines redrawn on Potservers' biggest picture (16384 px, downloaded into data/potservers/hd/):

    python -m tools.build_freshwater --redraw riparia <fresh water json from before the redraw>
"""
from __future__ import annotations

import json
import re
import sys

import cv2
import numpy as np

from potoverlay import config as C
from potoverlay import freshwater as F
from potoverlay import spawnfix
from potoverlay.locator import imread_any

RAW = C.DATA_DIR / "vulnona"
MAPS = ("riparia", "gondwa", "gondwa_tlc", "panjura")
NUM = re.compile(r"^(-?[\d.]+),(-?[\d.]+)(?:,(.*))?$")


def parse(text: str) -> tuple[dict, list[dict]]:
    """VulnonaMAP data_1.txt -> (config, records). A record is a header line
    ("path<TAB>water<TAB>Sleeping Lake:pos<TAB>fill") followed by "x,y,..." lines."""
    cfg, recs, cur = {}, [], None
    for line in text.splitlines():
        if line.startswith("#cfg"):
            p = line.split("\t")
            if len(p) >= 3:
                cfg[p[1]] = p[2]
            continue
        if not line.strip() or line.startswith("#"):
            cur = None
            continue
        m = NUM.match(line.strip())
        if m:
            if cur is not None:
                cur["pts"].append((float(m[1]), float(m[2]), m[3] or ""))
            continue
        p = line.split("\t")
        if p[0] in ("dir", "dirEnd"):
            cur = None
            continue
        cur = {"type": p[0], "cls": p[1] if len(p) > 1 else "", "name": p[2] if len(p) > 2 else "",
               "flags": " ".join(p[3:]), "pts": []}
        recs.append(cur)
    return cfg, recs


def _radius(extra: str) -> tuple[float, float, float] | None:
    """A pond given as an ellipse on a point: "R=2/5/14" (rx/ry/rotation), "R=12-14 T=-35",
    "R=5-6", "R=5". None for an ordinary point."""
    m = re.search(r"R=([\d.]+)(?:[/-]([\d.]+))?(?:/(-?[\d.]+))?", extra or "")
    if not m:
        return None
    rx = float(m[1])
    ry = float(m[2]) if m[2] else rx
    t = re.search(r"T=(-?[\d.]+)", extra)
    rot = float(m[3]) if m[3] else (float(t[1]) if t else 0.0)
    return rx, ry, rot


def fit(recs: list[dict], map_name: str) -> tuple[float, np.ndarray, float]:
    """Vulnona coords -> Potservers grid: scale s and offset T (grid = s * v + T), from the
    waystones both sources mark. Returns (s, T, median error in grid units)."""
    V = np.array([r["pts"][0][:2] for r in recs if r["type"] == "icon" and r["cls"] == "WayStone" and r["pts"]])
    raw = json.loads((C.DATA_DIR / "potservers" / f"map_{map_name}.json").read_text(encoding="utf-8"))["data"]
    P = np.asarray(next(m["points"] for m in raw["markers"] if m["id"] == "waystone"), np.float64).reshape(-1, 2)
    s = P.std(0).mean() / V.std(0).mean()
    T = P.mean(0) - s * V.mean(0)
    for _ in range(10):
        Q = s * V + T
        j = np.hypot(*(Q[:, None, :] - P[None, :, :]).transpose(2, 0, 1)).argmin(1)
        A = np.c_[np.r_[V[:, 0], V[:, 1]], np.r_[np.ones(len(V)), np.zeros(len(V))],
                  np.r_[np.zeros(len(V)), np.ones(len(V))]]
        sol, *_ = np.linalg.lstsq(A, np.r_[P[j, 0], P[j, 1]], rcond=None)
        s, T = float(sol[0]), sol[1:]
    Q = s * V + T
    err = np.hypot(*(Q - P[np.hypot(*(Q[:, None, :] - P[None, :, :]).transpose(2, 0, 1)).argmin(1)]).T)
    return s, T, float(np.median(err))


def _humanize(name: str) -> str:
    """"BigQuillLake" / "Big_Quill_Lake:pos" / "( WhistlingLake )" -> "Big Quill Lake"."""
    name = re.sub(r"<br\s*/?>", " ", name.split(":")[0], flags=re.I)
    name = re.sub(r"<[^>]+>", "", name).replace("_", " ").strip(" ,()")
    name = re.sub(r"\briv\b", "River", name)
    return " ".join(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name).split())


def _clean(label: str) -> str:
    return _humanize(label.replace(":p", ""))


def _proper(name: str) -> bool:
    """A real name to show ("Deep Lake"), not a mapper's note ("-80,220 pond", "GC東・池1")."""
    return bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9'.\- ]*", name)) and any(len(w) >= 3 for w in name.split()) \
        and name.lower() not in ("pond", "lake", "river", "water") \
        and not re.match(r"^[ns]\d+[ew]\d+", name, re.I) and "xxx" not in name.lower()


SUPPORT = 24        # px: inland water this close to a VulnonaMAP lake, pond or river counts
NAME_REACH = 98     # px (12 grid units): or this close to a water name (labels sit beside the water)
BIG = 1600          # px area (~50 m across): on maps where VulnonaMAP has only names, water this
                    # big counts without a name next to it
RIVER_GAP = 15      # px: gaps along a VulnonaMAP river (a bridge, trees) are closed up to this
POND_R = 7          # px (~9 m): a pond too small or shaded to see on the map image is drawn this big
SEA_CLEAR = 25      # px: a pond VulnonaMAP marks this close to the sea is left out (it may be the sea)
POND_WORDS = re.compile(r"\b(pond|ponds|puddle|pool|spring|springs)\b", re.I)

# Used when VulnonaMAP has no water entries for a map yet (e.g. a brand-new map):
# ocean spawns at sea level mark saltwater bays that shallow reefs cut off from the open ocean,
# while aquatic spawns clearly above sea level mark elevated freshwater lakes and ponds.
_SALT_SPAWNS = {"coral", "bleached_coral", "starfish", "glow_starfish", "krill", "jellyfish",
                "barnacles", "shark_egg", "shark_jaw", "abyssal_clay", "spined_conch",
                "periwinkle", "limpets", "cuttlefish", "pearlescent_shells", "color_shells",
                "aquatic_ammonites", "sand_dollars"}
_AQUATIC_SPAWNS = {"fish_spawn", "diseased_fish", "algae", "water_lily", "lake_weed",
                   "kelp", "reeds", "frog_eggs", "crayfish_molts"}


def _elevation_guides(markers: list[dict], map_name: str, size: int) -> tuple[np.ndarray, np.ndarray]:
    """(sea-level salt mask, above-sea-level aquatic mask) from Potservers spawn heights.
    Sea level is the median height of ocean-surface spawns (jellyfish/starfish/kelp/cuttlefish)."""
    surf_z = [w[2] / 100.0 for m in markers if m.get("id") in ("jellyfish", "cuttlefish", "kelp", "starfish")
              for w in (m.get("world_points") or []) if len(w) >= 3]
    if not surf_z:
        return np.zeros((size, size), np.uint8), np.zeros((size, size), np.uint8)
    sea_z = float(np.median(surf_z))
    salt_mask = np.zeros((size, size), np.uint8)
    elev_mask = np.zeros((size, size), np.uint8)
    u = size / spawnfix.IMAGE_SIZE
    r = int(round(28 * u))
    for m in markers:
        mid = m.get("id")
        pts, wpts = m.get("points") or [], m.get("world_points") or []
        if not pts or len(pts) != len(wpts):
            continue
        px = np.clip((spawnfix.to_image(map_name, pts) * u).round().astype(int), 0, size - 1)
        if mid in _SALT_SPAWNS:
            for (x, y), w in zip(px, wpts):
                if len(w) >= 3 and w[2] / 100.0 <= sea_z + 1.5:
                    cv2.circle(salt_mask, (int(x), int(y)), r, 1, -1)
        if mid in _AQUATIC_SPAWNS:
            for (x, y), w in zip(px, wpts):
                if len(w) >= 3 and w[2] / 100.0 > sea_z + 2.0:
                    cv2.circle(elev_mask, (int(x), int(y)), r, 1, -1)
    return salt_mask, elev_mask

# Water checked in game (map image pixels: where the player stood drinking, found from the
# minimap of a screenshot). Kept even where the map image shows no water.
CONFIRMED = {
    "riparia": [
        (2476, 1120, "Volcano south puddle"),   # pond in a clearing on Volcano Islands
        (1978, 3560, "Hollow Hills Pond 3"),    # puddle in a crater
        (2050, 3438, "Hollow Hills Pond 2"),    # puddle in a crater
    ],
}
# Larger inland lakes confirmed on a map without VulnonaMAP water entries yet: (x, y, radius, name).
# Keeps inland water components at (x, y), or traces the cooler water-coloured basin inside radius.
CONFIRMED_LAKES = {
    "gondwa_tlc": [
        (2454, 445, 110, "Hunters Thicket oasis"),
        (2045, 2055, 45, "Sharptooth Marsh pond"),
        (2564, 2464, 100, "Green Valley canyon lake"),
        (2556, 2638, 45, "Green Valley east pond"),
        (2354, 2675, 80, "Green Valley west lake"),
        (1686, 3515, 95, "Red Island NW channel"),
        (2025, 3623, 75, "Red Island NE lagoon"),
        (1820, 3863, 95, "Red Island south caldera"),
    ],
}
# Water checked in game to be salt: left out, with any fresh water touching it.
SALT = {
    "riparia": [(1000, 2543, "Steep Run Blue Pond")],  # a blue pool on its own, but salt
}

# Maps whose picture was redrawn while the water in game stayed the same. Their fresh water is
# carried over from before and only its outlines are redrawn, on Potservers' biggest picture
# (python -m tools.build_freshwater --redraw), so a normal build leaves them alone.
# Riparia: picture redrawn 18 Dec 2026; its fresh water before that was traced on the old picture
# and checked in game.
REDRAWN = {"riparia"}
HD_MARGIN = 8       # px (~10 m): an edge moves out to the water on the new picture up to this far; water
                    # further out or not touching the old fresh water is left out (no new water)
HD_SEEN = 0.2       # old fresh water the new picture shows less of than this as water is kept as it was


def guides(recs: list[dict], to_px, size: int) -> tuple[np.ndarray, np.ndarray, dict]:
    """VulnonaMAP's water on our map image: (lakes and ponds filled, rivers as lines, names)."""
    water = [r for r in recs if r["cls"] == "water" and r["pts"]]
    shapes = np.zeros((size, size), np.uint8)
    rivers = np.zeros((size, size), np.uint8)
    names: dict[str, tuple[float, float]] = {}
    for r in water:  # names: the label text where Vulnona places one, else the shape's name
        if r["type"] == "text":
            label = _clean(r["pts"][0][2]) or _humanize(r["name"])
            if _proper(label):
                names.setdefault(label, tuple(to_px(r["pts"][0][:2])[0]))
    texted = {_humanize(r["name"]).lower() for r in water if r["type"] == "text"}
    for r in water:
        nm = _humanize(r["name"])
        if r["type"] != "text" and "notxt" not in r["flags"] and nm.lower() not in texted and _proper(nm):
            names.setdefault(nm, tuple(to_px([p[:2] for p in r["pts"]]).mean(0)))

    unit = float(np.hypot(*(to_px([(1, 0)]) - to_px([(0, 0)]))[0]))  # px per Vulnona unit

    def ellipse(x, y, rx, ry, rot):
        c = to_px([(x, y)])[0]
        cv2.ellipse(shapes, (int(round(c[0])), int(round(c[1]))),
                    (max(3, int(round(rx * unit))), max(3, int(round(ry * unit)))), rot, 0, 360, 1, -1)

    def pieces(r):  # "M" starts a new stretch / sub-outline
        g = to_px([p[:2] for p in r["pts"]])
        out, cur = [], []
        for (x, y), p in zip(g, r["pts"]):
            if p[2].startswith("M") and cur:
                out.append(cur)
                cur = []
            cur.append((x, y))
        out.append(cur)
        return [np.round(np.array(pc)).astype(np.int32) for pc in out]

    for r in water:
        radii = [_radius(p[2]) for p in r["pts"]]
        if any(radii):  # a list of ponds, each "x,y,R=rx/ry/rot"
            for (x, y, _), rr in zip(r["pts"], radii):
                if rr:
                    ellipse(x, y, *rr)
        elif r["type"] == "circle":  # ponds, each "x,y,rx,ry,rot"
            for x, y, rest in r["pts"]:
                vals = [float(v) for v in rest.split(",") if re.fullmatch(r"-?[\d.]+", v.strip())]
                rx = vals[0] if vals else 1.0
                ellipse(x, y, rx, vals[1] if len(vals) > 1 else rx, vals[2] if len(vals) > 2 else 0.0)
        elif r["type"] == "path" and "fill" in r["flags"]:
            shape = np.zeros_like(shapes)
            for part in pieces(r):  # sub-outlines alternate lake / island (even-odd)
                if len(part) >= 3:
                    one = np.zeros_like(shapes)
                    cv2.fillPoly(one, [part], 1)
                    shape ^= one
            shapes |= shape
        elif r["type"] in ("line", "path"):
            cv2.polylines(rivers, [pc for pc in pieces(r) if len(pc) >= 2], False, 1, 3)
    return shapes, rivers, names


def _odd(px: float) -> int:
    return max(1, int(round(px))) | 1


def _disc(r: float) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * int(round(r)) + 1,) * 2)


def pond_at(img: np.ndarray, x: float, y: float, search: int = 14) -> np.ndarray:
    """A small pond at (x, y), as a mask the size of the map: the blue patch right there on the
    map image (a pool shows bluer than the rock and grass around it), or a small round pond where
    the map shows none (too small, or under trees). x, y and sizes are in px of the 4096 px map;
    the image may be bigger."""
    size = img.shape[0]
    u = size / spawnfix.IMAGE_SIZE
    out = np.zeros((size, size), np.uint8)
    x, y, search = int(round(x * u)), int(round(y * u)), int(round(search * u))
    x0, y0 = max(0, x - search), max(0, y - search)
    patch = cv2.GaussianBlur(img[y0:y + search + 1, x0:x + search + 1].astype(np.float32), (_odd(3 * u),) * 2, 0)
    blue = patch[..., 0] - patch[..., 2]
    disc = np.zeros(blue.shape, np.uint8)
    cv2.circle(disc, (x - x0, y - y0), search, 1, -1)
    if disc.any():
        cut = max(4.0, float(np.median(blue[disc == 1])) + 15)  # (cracks in the rock are barely blue)
        n, lab, st, _ = cv2.connectedComponentsWithStats(((blue > cut) & (disc == 1)).astype(np.uint8), connectivity=8)
        if n > 1:  # the bluest patch: the pool, not a shadow beside it
            peak = [float(blue[lab == j].max()) for j in range(1, n)]
            i = 1 + int(np.argmax(peak))
            if 4 * u * u <= st[i, cv2.CC_STAT_AREA] <= 400 * u * u:
                blob = cv2.dilate((lab == i).astype(np.uint8), np.ones((_odd(3 * u),) * 2, np.uint8))
                out[y0:y0 + blob.shape[0], x0:x0 + blob.shape[1]] = blob
                return out
    cv2.circle(out, (x, y), int(round(POND_R * u)), 1, -1)
    return out


def build(map_name: str) -> tuple[dict, dict]:
    """(the baked data, notes for checking: water kept on size alone, big water dropped, names
    with no water found near them)."""
    cfg, recs = parse((RAW / f"{map_name}.txt").read_text(encoding="utf-8"))
    s, T, err = fit(recs, map_name)
    img = imread_any(C.map_image_path(map_name, game=False))  # water_score knows Potservers' colours
    size = img.shape[0]

    def to_px(xy):  # Vulnona -> Potservers grid (fitted on waystones) -> our map image
        g = s * np.asarray(xy, np.float64).reshape(-1, 2) + T
        return spawnfix.correct(map_name, g * (spawnfix.IMAGE_SIZE / spawnfix.GRID)) * (size / spawnfix.IMAGE_SIZE)

    shapes, rivers, names = guides(recs, to_px, size)
    names_only = not shapes.any() and not rivers.any()
    no_guide = names_only and not names

    markers = json.loads((C.DATA_DIR / "potservers" / f"map_{map_name}.json").read_text(encoding="utf-8"))
    mlist = markers["data"].get("markers", [])
    score, loose = F.water_score(img, mlist, map_name)
    # Water: water-ish areas that are clearly water somewhere, or where VulnonaMAP has water.
    wet = cv2.morphologyEx((score > loose).astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, lab, _, _ = cv2.connectedComponentsWithStats(wet, connectivity=8)
    strong = np.bincount(lab.ravel(), (score > 0).ravel(), n)
    guided = np.bincount(lab.ravel(), (shapes | rivers).ravel(), n)
    keep = (strong >= 4) | (guided > 0)
    keep[0] = False
    water = keep[lab].astype(np.uint8)
    del lab, wet, score

    sea = cv2.dilate(F.ocean(water, rivers, bridge=15 if no_guide else 9), np.ones((5, 5), np.uint8))
    inland = water & (1 - sea)
    if rivers.any():  # close small gaps along rivers (bridges, trees), never into the sea
        near_river = cv2.dilate(rivers, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (RIVER_GAP, RIVER_GAP))
        inland |= cv2.morphologyEx(inland, cv2.MORPH_CLOSE, k) & near_river & (1 - sea)

    # Which inland water counts: next to VulnonaMAP's water or a water name; or big (names-only maps).
    # When VulnonaMAP has no water entries at all for a map yet, use spawn heights: keep elevated
    # inland lakes/ponds and drop sea-level coastal bays that contain ocean spawns.
    n, lab, st, cen = cv2.connectedComponentsWithStats(inland, connectivity=8)
    area = st[:, cv2.CC_STAT_AREA]
    if no_guide:
        salt_mask, elev_mask = _elevation_guides(mlist, map_name, size)
        has_salt = np.bincount(lab.ravel(), salt_mask.ravel(), n) > 0
        supported = (np.bincount(lab.ravel(), elev_mask.ravel(), n) > 0) & (~has_salt)
        keep = (area >= 24) & supported
        del salt_mask, elev_mask
    else:
        support = cv2.dilate(shapes | rivers, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * SUPPORT + 1,) * 2))
        for x, y in names.values():
            cv2.circle(support, (int(round(x)), int(round(y))), NAME_REACH, 1, -1)
        supported = np.bincount(lab.ravel(), support.ravel(), n) > 0
        keep = (area >= 24) & (supported | (names_only & (area >= BIG)))
    keep[0] = False
    fresh = keep[lab].astype(np.uint8)
    del lab

    # Ponds VulnonaMAP knows that don't show on the map image (too small, or shaded): every one
    # checked in game was real. Its pond shapes, then pond names with no water around them; never
    # next to the sea. Spots confirmed in game always.
    near_sea = cv2.dilate(sea, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * SEA_CLEAR + 1,) * 2))
    seen = cv2.dilate(fresh, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * SUPPORT + 1,) * 2))
    added = []
    ns, lab, _, cs = cv2.connectedComponentsWithStats(shapes, connectivity=8)  # (n, cen kept for the notes)
    for i in range(1, ns):
        one = lab == i
        if not seen[one].any() and not near_sea[one].any():
            fresh[one] = 1
            added.append(("shape", cs[i].round().tolist()))
    del lab
    confirmed = CONFIRMED.get(map_name, [])
    for nm, (x, y) in names.items():
        xi, yi = int(np.clip(x, 0, size - 1)), int(np.clip(y, 0, size - 1))
        # (a label sits beside its water: any water within NAME_REACH is probably the one named)
        water_near = fresh[max(0, yi - NAME_REACH):yi + NAME_REACH, max(0, xi - NAME_REACH):xi + NAME_REACH].any()
        if (POND_WORDS.search(nm) and not any(c[2] == nm for c in confirmed)
                and not water_near and not near_sea[yi, xi]):
            fresh |= pond_at(img, x, y)
            added.append((nm, [round(x), round(y)]))
    for x, y, nm in confirmed:
        if not fresh[max(0, y - POND_R):y + POND_R, max(0, x - POND_R):x + POND_R].any():
            fresh |= pond_at(img, x, y)
            added.append((nm + " (checked in game)", [x, y]))

    if CONFIRMED_LAKES.get(map_name):
        _, ilab, ist, _ = cv2.connectedComponentsWithStats(inland, connectivity=8)
        for x, y, rad, nm in CONFIRMED_LAKES[map_name]:
            x0, y0 = max(0, x - rad), max(0, y - rad)
            x1, y1 = min(size, x + rad), min(size, y + rad)
            disc = np.zeros((y1 - y0, x1 - x0), np.uint8)
            cv2.circle(disc, (x - x0, y - y0), max(16, int(rad * 0.65)), 1, -1)
            hit = [int(c) for c in np.unique(ilab[y0:y1, x0:x1][disc == 1])
                   if c > 0 and ist[c, cv2.CC_STAT_AREA] <= 5000]
            if hit and sum(int(ist[c, cv2.CC_STAT_AREA]) for c in hit) >= 150:
                for c in hit:
                    fresh[ilab == c] = 1
            else:
                patch = cv2.GaussianBlur(img[y0:y1, x0:x1].astype(np.float32), (5, 5), 0)
                cool = 0.5 * (patch[..., 0] + patch[..., 1]) - patch[..., 2]  # teal/blue vs rock/red
                med = float(np.median(cool))
                local = ((cool > max(med + 8.0, -5.0)) & (disc == 1)).astype(np.uint8)
                local = cv2.morphologyEx(local, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
                local = cv2.morphologyEx(local, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
                nl, llab, lst, _ = cv2.connectedComponentsWithStats(local, connectivity=8)
                cands = [j for j in range(1, nl) if lst[j, cv2.CC_STAT_AREA] >= 60]
                if cands:
                    j = max(cands, key=lambda k: float(cool[llab == k].mean()) * np.sqrt(lst[k, cv2.CC_STAT_AREA]))
                    fresh[y0:y1, x0:x1][llab == j] = 1
                else:
                    fresh |= pond_at(img, x, y)
            added.append((nm, [x, y]))
        del ilab

    fresh, salt = _without_salt(fresh, water, map_name)
    names = {nm: xy for nm, xy in names.items() if nm not in salt}

    notes = {
        "ponds_added": added,
        "salt_left_out": salt,
        "kept_on_size_only": [(cen[i].round().tolist(), int(area[i])) for i in range(1, n)
                              if keep[i] and not supported[i]],
        "dropped_big": [(cen[i].round().tolist(), int(area[i])) for i in range(1, n)
                        if not keep[i] and area[i] >= 400],
        "names_without_water": [nm for nm, (x, y) in names.items()
                                if not fresh[max(0, int(y) - NAME_REACH):int(y) + NAME_REACH,
                                             max(0, int(x) - NAME_REACH):int(x) + NAME_REACH].any()],
    }
    zones = F.outlines(fresh, (size, size), eps=1.0)
    return {
        "map": map_name,
        "source": F.CREDIT + " (guide); outlines from the map image",
        "fit_error_grid": round(err, 2),
        "zones": [[[round(x, 1), round(y, 1)] for x, y in z] for z in zones],
        "names": [{"name": nm, "x": round(x, 1), "y": round(y, 1)} for nm, (x, y) in sorted(names.items())],
    }, notes


def _without_salt(fresh: np.ndarray, water: np.ndarray, map_name: str) -> tuple[np.ndarray, list[str]]:
    """`fresh` minus the water checked in game to be salt (SALT) and any fresh water touching it;
    `water` is all the water on the map image, both masks the image's size."""
    spots = SALT.get(map_name, [])
    if not spots:
        return fresh, []
    u = fresh.shape[0] / spawnfix.IMAGE_SIZE
    _, wlab = cv2.connectedComponents(water, connectivity=8)
    salt = np.zeros_like(fresh)
    for x, y, _ in spots:
        cv2.circle(salt, (int(round(x * u)), int(round(y * u))), int(round(POND_R * u)), 1, -1)
    ids = np.unique(wlab[salt > 0])
    salt |= np.isin(wlab, ids[ids > 0]).astype(np.uint8)
    del wlab
    touch = cv2.dilate(salt, _disc(2 * u))
    n, lab = cv2.connectedComponents(fresh, connectivity=8)
    bad = np.unique(lab[touch > 0])
    fresh = (fresh & ~np.isin(lab, bad[bad > 0])).astype(np.uint8)
    return fresh, [nm for _, _, nm in spots]


def _fill(zones: list, size: int) -> np.ndarray:
    """Baked outlines (px of the 4096 px map, even-odd) back to a mask size x size."""
    u = size / spawnfix.IMAGE_SIZE
    mask = np.zeros((size, size), np.uint8)
    for z in zones:
        p = np.round(np.asarray(z, np.float64) * u - 0.5).astype(np.int32)  # (outlines() adds half a px)
        x0, y0 = np.maximum(p.min(0) - 1, 0)
        x1, y1 = np.minimum(p.max(0) + 2, size)
        sub = np.zeros((y1 - y0, x1 - x0), np.uint8)
        cv2.fillPoly(sub, [p - (x0, y0)], 1)
        mask[y0:y1, x0:x1] ^= sub
    return mask


def load_hd(map_name: str) -> np.ndarray:
    """Potservers' biggest picture of the map, at half size (8192 px for the 16384 px one)."""
    from tools import fetch_potservers
    path = fetch_potservers.fetch_hd(map_name)
    img = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_REDUCED_COLOR_2)
    if img is None:
        raise ValueError(f"can't read {path}")
    return img


def redraw(map_name: str, ref: dict) -> tuple[dict, dict]:
    """The fresh water in `ref` (the map's baked data from before its picture was redrawn) with
    its outlines redrawn on Potservers' biggest picture: only the edges move, to the water there
    within HD_MARGIN, and no new water is added. Old fresh water the new picture doesn't show as
    water is kept as it was. Ponds checked in game snap to the pool on the new picture; salt water
    (SALT) is left out."""
    img = load_hd(map_name)
    size = img.shape[0]
    u = size / spawnfix.IMAGE_SIZE
    markers = json.loads((C.DATA_DIR / "potservers" / f"map_{map_name}.json").read_text(encoding="utf-8"))
    score, _ = F.water_score(img, markers["data"].get("markers", []), map_name)
    water = cv2.morphologyEx((score > 0).astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    del score
    old = _fill(ref["zones"], size)

    # the new picture's water close to the old fresh water, in pieces that touch it
    n, lab = cv2.connectedComponents(water & cv2.dilate(old, _disc(HD_MARGIN * u)), connectivity=8)
    touch = np.zeros(n, bool)
    touch[np.unique(lab[old > 0])] = True
    touch[0] = False
    fresh = touch[lab].astype(np.uint8)
    # a pond checked in game: the pool right there, whole (a pool, not a lake or the sea)
    n, lab, st, _ = cv2.connectedComponentsWithStats(water, connectivity=8)
    spots = np.zeros_like(water)
    for x, y, _ in CONFIRMED.get(map_name, []):
        cv2.circle(spots, (int(round(x * u)), int(round(y * u))), int(round(POND_R * u)), 1, -1)
    near = np.unique(lab[spots > 0])
    pool = np.zeros(n, bool)
    pool[near[st[near, cv2.CC_STAT_AREA] <= BIG * u * u]] = True
    pool[0] = False
    fresh |= pool[lab].astype(np.uint8)
    del lab, spots

    n, lab, st, cen = cv2.connectedComponentsWithStats(old, connectivity=8)
    unseen = np.bincount(lab.ravel(), water.ravel(), n) < HD_SEEN * st[:, cv2.CC_STAT_AREA]
    unseen[0] = False
    fresh |= unseen[lab].astype(np.uint8)
    kept = [((cen[i] / u).round().tolist(), int(st[i, cv2.CC_STAT_AREA] / u / u)) for i in np.flatnonzero(unseen)]
    del lab, old
    for x, y, _ in CONFIRMED.get(map_name, []):
        fresh |= pond_at(img, x, y)
    fresh, salt = _without_salt(fresh, water, map_name)
    del water, img

    # tidy up: fill pinholes, drop specks
    n, lab, st, _ = cv2.connectedComponentsWithStats(1 - fresh, connectivity=4)
    hole = st[:, cv2.CC_STAT_AREA] < 4 * u * u
    hole[[0, lab[0, 0]]] = False  # (0: the fresh water itself; the corner: everything around it)
    fresh |= hole[lab].astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(fresh, connectivity=8)
    big = st[:, cv2.CC_STAT_AREA] >= 4 * u * u
    big[0] = False
    fresh = big[lab].astype(np.uint8)
    del lab

    zones = F.outlines(fresh, (spawnfix.IMAGE_SIZE,) * 2, eps=1.5)
    return {
        **{k: v for k, v in ref.items() if k not in ("zones", "names")},
        "zones": [[[round(x, 1), round(y, 1)] for x, y in z] for z in zones],
        "names": [nm for nm in ref.get("names", []) if nm["name"] not in salt],
    }, {"kept_as_before": kept, "salt_left_out": salt}


def _write(m: str, data: dict, notes: dict) -> None:
    F.path(m).write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"[{m}] {len(data['zones'])} outlines, {len(data['names'])} names, "
          f"coordinates fitted to {data['fit_error_grid']} grid units -> {F.path(m).name}")
    for k, v in notes.items():
        if v:
            print(f"    {k.replace('_', ' ')}: {v}")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    (C.DATA_DIR / "freshwater").mkdir(parents=True, exist_ok=True)
    if argv[:1] == ["--redraw"]:
        if len(argv) != 3:
            print("usage: python -m tools.build_freshwater --redraw <map> <its fresh water json from before "
                  "the picture was redrawn, e.g. from git show v1.2.7:data/freshwater/riparia.json>")
            return 2
        m = argv[1]
        with open(argv[2], encoding="utf-8-sig") as f:
            ref = json.load(f)
        _write(m, *redraw(m, ref))
        return 0
    for m in MAPS:
        if m in REDRAWN:
            print(f"[{m}] left as it is: its fresh water is carried over from before its picture was redrawn")
        elif not (RAW / f"{m}.txt").exists():
            print(f"[{m}] no VulnonaMAP data (run python -m tools.fetch_vulnona)")
        else:
            _write(m, *build(m))
    return 0


if __name__ == "__main__":
    sys.exit(main())
