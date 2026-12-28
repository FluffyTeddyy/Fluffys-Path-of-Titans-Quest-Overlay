"""Download VulnonaMAP's map data (drinking water outlines and names) for the PoT maps.

    python -m tools.fetch_vulnona        # -> data/vulnona/<map>.txt, then builds data/freshwater/

VulnonaMAP (https://vulnona.com/game/map/) is a fan map by Coco.N. Its non-image data is
"collective intelligence"; the author neither grants nor denies permission and asks for a link to
the map beside work that uses it (see the tray menu and README). Three small text files, fetched
politely, only when you run this.
"""
from __future__ import annotations

import sys
import time
import urllib.request

from potoverlay import config as C
from potoverlay.netutil import host_opener
from tools.fetch_potservers import save

BASE = "https://vulnona.com/game/map/map/{name}/data_1.txt"
ALLOWED_HOST = "vulnona.com"
MAX_DATA_BYTES = 20 * 1024 * 1024
MAPS = {"riparia": "Riparia", "gondwa": "Gondwa", "gondwa_tlc": "GondwaTLC", "panjura": "Panjura"}
HEADERS = {"User-Agent": "pot-quest-overlay/0.1 (personal minimap overlay)"}
RAW = C.DATA_DIR / "vulnona"
_OPENER = host_opener(ALLOWED_HOST)


def main() -> int:
    RAW.mkdir(parents=True, exist_ok=True)
    for i, (ours, theirs) in enumerate(MAPS.items()):
        if i:
            time.sleep(2)
        url = BASE.format(name=theirs)
        with _OPENER.open(urllib.request.Request(url, headers=HEADERS), timeout=60) as r:
            data = r.read(MAX_DATA_BYTES + 1)
        if len(data) > MAX_DATA_BYTES:
            raise ValueError(f"response too large from {url!r}")
        dst = RAW / f"{ours}.txt"
        save(dst, data)
        print(f"[{ours}] {len(data) / 1024:.0f} KB")
    from tools import build_freshwater
    return build_freshwater.main()


if __name__ == "__main__":
    sys.exit(main())
