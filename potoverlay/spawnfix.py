"""Potservers positions (grid 0..500) -> pixels on our 4096 px map image, the frame the overlay
finds you in (by matching the minimap against that image).

The plain conversion is grid x 4096/500. Some maps need a small correction on top, measured with
F10 position reports (standing on items all over the map):

- Riparia, with Potservers' map picture of 19 December 2026 (the redrawn map): spawns sit ~1.3 px
  too far west and ~2.0 px too far south (about 1.7 m and 2.6 m), the same everywhere on the map
  (11 reports, spread under 1 px). Shifted back, ~1 m everywhere. (Its earlier picture needed
  the spawns squeezed 0.93 % towards a point north of the middle; the new one has no scale error.)

Maps without a measured correction use the plain conversion. To measure one: about 10 F10
reports on that map, spread around the edges plus one near the middle.
When Potservers changes a map picture, measure that map again.
"""
from __future__ import annotations

import numpy as np

GRID = 500.0       # Potservers map coordinates run 0..500
IMAGE_SIZE = 4096  # the map images are 4096 px

# map -> (scale, centre in image px, shift in image px):
#   corrected = centre + scale * (plain - centre) + shift
FIX = {
    "riparia": (1.0, (2048.0, 2048.0), (1.3, -2.0)),
}


def to_image(map_name: str, pts) -> np.ndarray:
    """Potservers grid points (N x 2) -> image pixels (N x 2), corrected for this map."""
    return correct(map_name, np.asarray(pts, np.float64).reshape(-1, 2) * (IMAGE_SIZE / GRID))


def correct(map_name: str, px) -> np.ndarray:
    """Image-pixel points that came from Potservers' frame (plain conversion) -> corrected."""
    p = np.asarray(px, np.float64).reshape(-1, 2)
    fix = FIX.get(map_name)
    if fix:
        s, c, t = fix[0], np.asarray(fix[1], np.float64), np.asarray(fix[2], np.float64)
        p = c + s * (p - c) + t
    return p
