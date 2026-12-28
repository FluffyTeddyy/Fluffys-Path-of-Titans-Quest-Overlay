"""Spawns Potservers lists that aren't there in game (data/removed_spawns.json).

Potservers reads the level files. Some objects in them are deleted by the game when the level loads:
the "rat hole" critter burrows (all the burrows in Riparia's Mudflats, most in Dry Fang Canyon).
"""
from __future__ import annotations

import json
import logging
from functools import lru_cache

import numpy as np

from . import config as C

log = logging.getLogger(__name__)
NEAR_CM = 100.0  # a spawn this close to a listed position is that one (positions are rounded)


@lru_cache(maxsize=1)
def _listed() -> dict:
    try:
        return json.loads((C.ROOT / "data" / "removed_spawns.json").read_text(encoding="utf-8"))["maps"]
    except (OSError, ValueError, KeyError) as e:
        log.info("No list of removed spawns: %s", e)
        return {}


def drop_removed(map_name: str, data: dict) -> dict:
    """Takes the removed spawns out of a map's Potservers data (changed in place, and returned)."""
    for m in data.get("markers", []):
        gone = _listed().get(map_name, {}).get(m["id"])
        pts, world = m.get("points") or [], m.get("world_points") or []
        if not gone or not pts or len(pts) != len(world):
            continue
        g = np.asarray(gone, np.float64)[:, :2]
        w = np.asarray(world, np.float64)[:, :2]
        keep = np.hypot(w[:, None, 0] - g[None, :, 0], w[:, None, 1] - g[None, :, 1]).min(1) > NEAR_CM
        m["points"] = [p for p, k in zip(pts, keep) if k]
        m["world_points"] = [p for p, k in zip(world, keep) if k]
    return data
