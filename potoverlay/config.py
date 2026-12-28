"""Config file handling and project paths."""
from __future__ import annotations

import copy
import json
import logging
import re
import shutil
import sys
from pathlib import Path  # noqa: F401 (used by GAME_SETTINGS too)

log = logging.getLogger(__name__)

# The exe edition (PoTQuestOverlay.exe, built by tools/build_exe.py) keeps config.json, VERSION and
# data/ next to the exe, never inside its _internal folder; the Python edition in the project folder.
FROZEN = bool(getattr(sys, "frozen", False))
EXE_NAME = "PoTQuestOverlay.exe"
ROOT = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
DATA_DIR = ROOT / "data"
MAPS_DIR = DATA_DIR / "maps"
QUESTS_DIR = DATA_DIR / "quests"
CACHE_DIR = ROOT / ".cache"
CALIBRATION_SHOT = DATA_DIR / "calibration.png"
# What an update brought ({"version", "notes"}): written by the updaters, shown once by the overlay.
UPDATE_NOTES = "update_notes.json"


def app_version(root: Path = ROOT) -> str:
    """The installed overlay's version (its VERSION file), "?" if it can't be read."""
    try:
        return (root / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "?"

MAP_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")

# Human-readable map names where plain .title() isn't right (e.g. "gondwa_tlc" -> "Gondwa TLC").
MAP_DISPLAY_NAMES = {
    "riparia": "Riparia",
    "gondwa": "Gondwa",
    "gondwa_tlc": "Gondwa TLC",
    "panjura": "Panjura",
}


def map_display_name(name: str) -> str:
    """Display name for a map slug ("gondwa_tlc" -> "Gondwa TLC", "riparia" -> "Riparia")."""
    if not name:
        return ""
    return MAP_DISPLAY_NAMES.get(name, name.replace("_", " ").title())

DEFAULTS: dict = {
    # mss monitor number: 1 = primary monitor, 2 = second monitor, ...
    "monitor": 1,
    # Name of a map image in data/maps (file name without extension).
    "active_map": "",
    # Screen regions are in physical pixels, relative to the monitor's top-left.
    # Set them with calibrate.bat.
    "minimap": {"x": 0, "y": 0, "w": 0, "h": 0, "shape": "circle"},
    "quest_panel": {"x": 0, "y": 0, "w": 0, "h": 0},
    # The screen size the positions above were set for ([width, height]); calibrate.bat fills it in.
    "screen_size": None,
    # Your calibrations per screen size, e.g. {"2560x1440": {"minimap": {...}, "quest_panel": {...}}}.
    # The positions used are picked from here, LAYOUT_PRESETS or the HUD scaling rule.
    "layouts": {},
    # Read Path of Titans' own HUD Scale setting and size the layout to match.
    "use_game_hud_scale": True,

    # --- Minimap tracking ---
    "tracking_fps": 10,
    # Fraction of the minimap radius hidden from matching (the player arrow sits there).
    "center_mask": 0.18,
    # Fraction of the minimap edge ignored (border ring, compass letters).
    "edge_mask": 0.1,
    # Upscale the minimap before feature detection; helps small minimaps.
    "minimap_upscale": 2.0,
    # The full map is downscaled to this size (longest side) for matching. 2048 is about 1:1 with
    # the minimap at 1920x1200; larger is slower and uses more memory without being more accurate.
    "map_work_max_dim": 2048,
    # At start (until the minimap matches a map) and after F9, try the other maps when the minimap
    # doesn't match the selected one, and switch automatically.
    "auto_detect_map": True,
    # Seconds without a match before other maps are tried.
    "map_search_after_s": 1.5,
    "min_inliers": 10,
    # Hide markers if no match for this long.
    "lost_after_s": 0.8,
    # 0..1, higher = snappier, lower = smoother markers.
    "smoothing": 0.5,

    # --- In-game map screen ---
    # When the big map is open, put the quest markers on it too.
    "map_screen_mode": True,
    # Fade markers out while dragging or zooming the in-game map, then fade them back in at rest.
    "map_fade_on_move": True,
    # How fast markers fade when map_fade_on_move is on: "instant", "fast", "normal", "slow".
    "map_fade_speed": "normal",
    # On the big map, every spawn of the items your quests still need, all over the map (tray
    # toggle). Off: the quest area's spawns plus those near you, the same as on the minimap.
    "map_all_item_spawns": False,
    # Hide quest and Hoard items too deep to reach without diving, for dinosaurs that can't dive
    # (tray toggle). Underwater spawns are baked into data/underwater/ by tools/build_underwater.py.
    "hide_underwater": False,
    # Nesting mode (tray toggle): show every spawn of the nest materials (bones, branches, kelp, mud,
    # reeds, rocks, roots) in their item colours, each with its own marker shape.
    "nesting_mode": False,
    # Seconds without a minimap match before checking whether the map screen is open.
    "map_screen_after_s": 0.3,
    # Also check for the map screen this often while the minimap is tracking (the minimap can still
    # partly show beside the map window).
    "map_screen_probe_s": 1.5,
    # Updates per second while the map screen is open.
    "map_screen_fps": 12,
    # The screenshot is shrunk to this size before matching (faster; still accurate).
    "map_screen_scale": 0.4,
    # Image features used per map-screen update (fewer = faster; 400+ still match reliably).
    "map_screen_features": 800,
    # Agreeing features needed to accept the screen as the map. Raise if it triggers wrongly.
    "map_screen_min_inliers": 40,

    # CPU threads for image matching. Keep low so the game isn't slowed down.
    "cpu_threads": 2,

    # --- Quest panel OCR ---
    "ocr_enabled": True,
    "ocr_interval_s": 1.5,
    "ocr_upscale": 2.0,
    # BCP-47 tag like "en-US"; empty = use Windows display language.
    "ocr_language": "",
    # 0..100 fuzzy-match score needed to count a quest as active.
    "quest_match_threshold": 82,
    # A quest stays active for this many OCR reads after it stops being seen (reads that are
    # clearly incomplete count half). Press F9 to drop finished quests at once.
    "quest_miss_tolerance": 3,
    # Ignore the quest panel and show every quest on the map.
    "show_all_quests": False,

    # Food shown on the maps (tray menu "Food"), as Potservers marker kinds, e.g. ["fish_spawn",
    # "berry"]. All kinds and groups: FOOD_GROUPS in potoverlay/layers.py.
    "layers": [],
    # Fresh water as blue areas, named on the in-game map (tray: Food > Fresh water). Baked data in
    # data/freshwater/ (from VulnonaMAP; see potoverlay/freshwater.py).
    "fresh_water": False,
    # Places (control panel > Places), from Potservers' map data: points of interest (named areas,
    # starred at their middle) and the smaller landmarks inside them, each with its name...
    "points_of_interest": False,
    # ...and lookout points (eye markers; Potservers lists none on Panjura yet).
    "lookouts": False,
    # Fish whose buff is shown next to the minimap (tray menu "Fish buffs"), e.g. ["pike"]. The list
    # and the buff values: potoverlay/fishbuffs.py, or data/fish_buffs.json once you edit them.
    "fish_buffs": [],

    # --- Party position sharing ---
    # Your display name when sharing positions with friends in a party room.
    "party_name": "",
    # Custom relay URL (empty = use the built-in Cloudflare Worker relay).
    "party_relay_url": "",

    # --- Overlay look ---
    "marker_radius": 6,
    "show_labels": False,
    "show_offscreen_arrows": True,
    "show_status": True,
    # Quest names with their marker colour, to the left of the minimap.
    "show_legend": True,
    "default_marker_color": "#ffd23f",

    # --- Behaviour ---
    "only_when_game_focused": True,
    # ...but stay on while the game is still the window you see where the minimap and quest list
    # are, e.g. you clicked a window on another screen and went back to the game with a controller
    # (which doesn't give the game the focus back). Tray: "Stay on when I click another window".
    "stay_when_game_visible": True,
    # Show the control panel each time the overlay starts (it lives in the tray: click its icon).
    "open_panel_at_start": True,
    # Closing the control panel with its X: False quits the overlay, True only hides the panel and
    # keeps the overlay running in the tray (Quit from the tray icon's menu then stops it).
    "quit_to_tray": False,
    "game_window_titles": ["path of titans", "pathoftitans"],
    # Global hotkey that shows/hides the overlay. Examples: "F8", "ctrl+shift+o".
    "toggle_hotkey": "F8",
    # Global hotkey that re-reads the quest list right now (if a quest went missing). "" = off.
    "refresh_hotkey": "F9",
    # At start, ask Potservers (one small request) whether newer quest data is out, e.g. after a
    # game patch.
    "check_for_data_updates": True,
    # ...and if so, download it right away in the background (the overlay keeps working and switches
    # to the new quests when it's done). False: just show a notification to click instead.
    "auto_update_data": True,
    # Install a newer version of the overlay from GitHub when it starts (run.bat or the exe).
    "check_for_app_updates": True,
}

# Where new versions of the overlay come from (GitHub releases); see tools/self_update.py.
UPDATE_REPO = "FluffyTeddyy/Fluffys-Path-of-Titans-Quest-Overlay"


def module_command(module: str, *args: str) -> tuple[str, list[str]]:
    """(program, arguments) that run one of the overlay's tools (tools.calibrate...) as its own
    process: `python -m <module>`, or in the exe edition `PoTQuestOverlay.exe --run <module>`."""
    if FROZEN:
        return sys.executable, ["--run", module, *args]
    return sys.executable, ["-u", "-m", module, *args]


def start_command(*args: str) -> list[str]:
    """The command that starts the overlay the normal way, update check included: the exe itself,
    or in the Python edition its launcher (`pythonw -m tools.launch`, what run.bat runs)."""
    if FROZEN:
        return [sys.executable, *args]
    w = Path(sys.executable).with_name("pythonw.exe")
    return [str(w if w.exists() else Path(sys.executable)), "-m", "tools.launch", *args]


# Update speed presets for the tray menu: (name, minimap updates/s, in-game map updates/s, note).
# Any other values can be set by hand as "tracking_fps" / "map_screen_fps" in config.json.
# Rough costs on this PC: a minimap update ~30 ms of CPU, an in-game map update ~40-60 ms, so
# the map screen tops out around 15-20/s however high it's set.
SPEED_PRESETS = [
    ("Power saver", 5, 6, "least CPU"),
    ("Balanced", 10, 12, "default"),
    ("Smooth", 20, 15, "more CPU"),
    # The in-game map maxes out around 15/s on a recent 8-core CPU; asking more just costs CPU.
    ("Fastest", 30, 20, "as fast as your CPU allows"),
]


def speed_preset_name(cfg: dict) -> str | None:
    for name, mm_fps, map_fps, _ in SPEED_PRESETS:
        if float(cfg["tracking_fps"]) == mm_fps and float(cfg["map_screen_fps"]) == map_fps:
            return name
    return None


# Fade speed presets when map_fade_on_move is on: (id, label, fade-out ms, fade-in ms).
FADE_SPEED_PRESETS = [
    ("instant", "Instant", 0, 0),
    ("fast", "Fast", 45, 70),
    ("normal", "Normal", 80, 120),
    ("slow", "Slow", 150, 240),
]


def fade_speed_ms(speed: str | None) -> tuple[int, int]:
    """(fade-out ms, fade-in ms) for a map_fade_speed preset name; falls back to 'normal'."""
    key = str(speed or "normal").strip().lower()
    for pid, _, out_ms, in_ms in FADE_SPEED_PRESETS:
        if pid == key:
            return out_ms, in_ms
    return 80, 120


# Built-in screen positions for tested resolutions (default HUD scale), so most people never need
# to calibrate. calibrate.bat adds others to config.json under "layouts".
LAYOUT_PRESETS: dict[str, dict] = {
    "1920x1200": {
        "minimap": {"x": 1625, "y": 77, "w": 274, "h": 274, "shape": "circle"},
        "quest_panel": {"x": 1540, "y": 385, "w": 360, "h": 620},
    },
    "1920x1080": {
        "minimap": {"x": 1650, "y": 64, "w": 251, "h": 251, "shape": "circle"},
        "quest_panel": {"x": 1565, "y": 345, "w": 350, "h": 640},
    },
}


# The game's HUD scales with the screen's height and is anchored to the top-right corner (measured
# at 1080p, 1200p, 1440p and 4K: identical once divided by height/1080). So one layout in "1080p
# units", measured from the right edge, fits every resolution.
HUD_1080 = {
    # minimap: circle centre 142.5 px left of the right edge, 192 px down, radius 125
    "minimap": {"right": 267.5, "top": 67.0, "size": 250.0},
    # quest list: a column 355 px wide ending 5 px from the right edge, from below the minimap down
    "quest_panel": {"right": 355.0, "top": 345.0, "w": 350.0, "h": 640.0},
}

GAME_SETTINGS = Path.home() / "AppData" / "Local" / "PathOfTitans" / "Saved" / "Config" / "Windows" / \
    "GameUserSettings.ini"


def game_hud_scale() -> float:
    """The game's own HUD Scale setting (1.0 if it can't be read)."""
    try:
        for line in GAME_SETTINGS.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.strip().lower().startswith("hudscale="):
                v = float(line.split("=", 1)[1])
                return v if 0.3 <= v <= 3.0 else 1.0
    except (OSError, ValueError):
        pass
    return 1.0


def scaled_layout(width: int, height: int, hud_scale: float = 1.0) -> dict:
    """Minimap and quest-list boxes for any screen size, from the HUD_1080 reference."""
    s = min(width, height) / 1080.0 * hud_scale
    mm, qp = HUD_1080["minimap"], HUD_1080["quest_panel"]
    size = round(mm["size"] * s)
    return {
        "minimap": {"x": round(width - mm["right"] * s), "y": round(mm["top"] * s), "w": size, "h": size,
                    "shape": "circle"},
        "quest_panel": {"x": round(width - qp["right"] * s), "y": round(qp["top"] * s),
                        "w": round(qp["w"] * s), "h": min(round(qp["h"] * s), height - round(qp["top"] * s))},
    }


def ocr_upscale_for(cfg: dict, width: int, height: int) -> float:
    """ocr_upscale is tuned for 1080p; the quest text grows with the screen, so enlarge less."""
    return max(1.0, float(cfg["ocr_upscale"]) * 1080.0 / min(width, height))


def apply_layout(cfg: dict, width: int, height: int) -> bool:
    """Use the minimap/quest-list positions for this screen size, in this order: your own
    calibration for that size, a built-in measured preset, then the general HUD scaling rule.
    The presets are measured at the default HUD Scale, so a changed HUD Scale uses the rule."""
    key = f"{width}x{height}"
    hud = game_hud_scale() if cfg.get("use_game_hud_scale", True) else 1.0
    layout = (cfg.get("layouts") or {}).get(key)
    if layout is None and abs(hud - 1.0) < 0.01:
        layout = LAYOUT_PRESETS.get(key)
    if layout is None:
        layout = scaled_layout(width, height, hud)
    cfg["minimap"] = dict(layout["minimap"])
    cfg["quest_panel"] = dict(layout["quest_panel"])
    cfg["screen_size"] = [width, height]
    return True


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                user = json.load(f)
            if not isinstance(user, dict):
                raise ValueError("config.json root must be a JSON object")
            return _merge(DEFAULTS, user)
        except (OSError, ValueError) as e:
            log.warning("Could not read %s (%s); using defaults", CONFIG_PATH.name, e)
            try:
                shutil.copy2(CONFIG_PATH, CONFIG_PATH.with_suffix(".json.bak"))
            except OSError:
                pass
    return copy.deepcopy(DEFAULTS)


def save_config(cfg: dict) -> None:
    text = json.dumps(cfg, indent=2) + "\n"
    tmp = CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(CONFIG_PATH)


def region_ok(region: dict | None) -> bool:
    return bool(region) and region.get("w", 0) > 4 and region.get("h", 0) > 4


def list_maps() -> list[str]:
    if not MAPS_DIR.exists():
        return []
    return sorted({
        p.stem for p in MAPS_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in MAP_EXTENSIONS and is_safe_map_name(p.stem)
    })


USE_GAME_MAPS = True  # tests with screenshots from before a patch set this to False
_SAFE_MAP_NAME = re.compile(r"^[A-Za-z0-9_-]+\Z")


def is_safe_map_name(name: str) -> bool:
    """Only plain map slugs (no path separators, '..', drive letters, or trailing newlines)."""
    return isinstance(name, str) and bool(_SAFE_MAP_NAME.match(name))


def map_image_path(name: str, game: bool | None = None) -> Path | None:
    """The map image to match the minimap against. Normally the one downloaded from Potservers
    (data/maps); after a game patch redraws a map, the release ships the game's own picture of it
    (data/game_maps, see game_map_path) until Potservers has the new one. `game=False`: always
    Potservers' image (tools that read its colours); None: USE_GAME_MAPS."""
    if not is_safe_map_name(name):
        return None
    if game is None:
        game = USE_GAME_MAPS
    downloaded = None
    for ext in MAP_EXTENSIONS:
        for p in (MAPS_DIR / f"{name}{ext}", MAPS_DIR / f"{name}{ext.upper()}"):
            if p.exists():
                downloaded = p
                break
        if downloaded:
            break
    return (game and game_map_path(name, downloaded)) or downloaded


GAME_MAPS_DIR = DATA_DIR / "game_maps"
_sha1_cache: dict[tuple, str] = {}


def file_sha1(path: Path) -> str:
    """SHA-1 of a file, remembered until the file changes."""
    import hashlib

    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in _sha1_cache:
        _sha1_cache[key] = hashlib.sha1(path.read_bytes()).hexdigest()
    return _sha1_cache[key]


def game_map_path(name: str, downloaded: Path | None) -> Path | None:
    """data/game_maps/<name>.webp: the map as the game draws it now, in the same frame as
    Potservers' image. Its <name>.json lists the SHA-1 of the
    Potservers images it replaces ("replaces"): it's used while the downloaded image is one of
    those (or missing) and retires by itself once Potservers has a newer picture."""
    if not is_safe_map_name(name):
        return None
    img, info = GAME_MAPS_DIR / f"{name}.webp", GAME_MAPS_DIR / f"{name}.json"
    if not img.exists():
        return None
    if downloaded is None:
        return img
    try:
        replaces = json.loads(info.read_text(encoding="utf-8")).get("replaces", [])
        return img if file_sha1(downloaded) in replaces else None
    except (OSError, ValueError, AttributeError):
        return None


# SHA-1 of Potservers' pictures from before a game patch redrew the map. The quest data shipped
# since then is placed on the new picture, so a start that finds one of these downloads the new one
# (the data update would too, but it only runs when Potservers has newer quests than the release).
OUTDATED_MAPS = {
    "riparia": {"72aad0cff86ed612544b46c2b4d9fab2e325ffdd"},  # before the 18 December 2026 update
}


def outdated_maps() -> list[str]:
    """Maps whose downloaded picture is one of OUTDATED_MAPS."""
    out = []
    for name, old in OUTDATED_MAPS.items():
        path = map_image_path(name, game=False)
        try:
            if path is not None and file_sha1(path) in old:
                out.append(name)
        except OSError:
            pass
    return out


def missing_maps(expected) -> list[str]:
    """Maps in `expected` that don't have a downloaded picture in data/maps yet."""
    return [name for name in expected if map_image_path(name, game=False) is None]


def quest_file(map_name: str) -> Path:
    if not is_safe_map_name(map_name):
        raise ValueError(f"invalid map name: {map_name!r}")
    return QUESTS_DIR / f"{map_name}.json"
