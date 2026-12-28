# Path of Titans Quest Overlay: full guide

Everything about how the overlay works, every control panel option and setting, and the tools for maintaining it. New here? Start with the [README](../README.md).

## How it works

1. **Captures the minimap** about 10 times a second and **finds that patch on the full map** with OpenCV SIFT features + RANSAC. This gives your exact position (and the minimap's zoom and rotation).
2. **Reads the quest list** on the right of the screen with the OCR engine built into Windows, e.g. `Gather Mushrooms` / `- Collect 15 Milk Cap Mushrooms 0/15`. Each objective is tracked by its item, under its quest's title (a quest with three objectives gets one name and colour). OCR is noisy, so a quest only appears after being read twice and only disappears after a few reads without it; F9 refreshes on the spot.
3. **Looks the quests up** in a catalog of every quest on the map. The same quest usually exists at several POIs, so it picks the one nearest to you.
4. **Draws markers** only for the objectives listed on your HUD: when you've gathered enough chanterelles and the game takes that line off the list, their markers go too (the death caps you still need stay). **Hoard** events (Gemstones, Beachcomber, Scavenger...) aren't in Potservers' data, so while one is in your quest list every spawn of *its* items is shown in yellow (Gemstones: citrine, opal, amber, bloodstones, pearl, emerald, obsidian; Beachcomber: shells, starfish, coral...). A Hoard type the overlay doesn't know yet works too: it reads the item list shown under the title. Markers: a dot on every spawn point of the quest's items (milk caps, cicada molts, bones…) and a ring on places to go (waystones, drop-off points, POIs). Each item gets its own legend line named after it ("Death Cap", "Chanterelle Mushroom") and is drawn in the colour of the item itself (pinecones green, berries red, chanterelles orange; taken from the item pictures on Potservers). If two items you need look alike, one is shifted a little in hue so they can be told apart. Food layers work the same way, with the shape showing the group. Besides the quest area's own spawns, every spawn of an item you still need within the minimap's reach of you is shown, whichever area it's in; other quests (waystones, places to find) show their title, with a legend left of the minimap. A quest with nothing on the minimap gets an arrow on the edge pointing toward it. Everything listed counts: the game removes finished objectives from the list itself, so progress counters (which OCR often garbles) aren't used.
5. **Detects the map automatically**: if the minimap stops matching the selected map for a moment, it tries the others and switches when one matches clearly (a tray notification says which).
6. **Works on the in-game map too**: open the big map and your active quests' markers appear on it within a fraction of a second, kept inside the map window and following as you pan and zoom (12 updates a second). The first time, it learns what the map window's title bar looks like; after that opening and closing the map is picked up almost instantly. Close it and the minimap markers come back. Toggle with *On the in-game map too* on the control panel's Home or Settings page.

It uses about half of one CPU core while tracking (10 updates a second).

It only reads pixels from the screen. It never touches game files or memory. The overlay window is hidden from screen capture, so its markers don't confuse its own matching (they also won't show up in OBS or screenshots).

## Updates (automatic)

The overlay updates itself: each time it starts (`PoTQuestOverlay.exe`, `run.bat` or the shortcuts), it asks GitHub (one quick request) whether a newer version is out, and if so downloads and installs it before starting, then shows what changed in a notification and on the control panel's Log page. The exe edition shows a progress window while it downloads the new version (*Skip for now* starts the version you have), then restarts itself. It downloads only what changed, usually a few MB: each release lists every file with its fingerprint, and the overlay compares that with its own files. Qt, OpenCV and the other libraries (most of the 190 MB) rarely change, so they're kept. If anything doesn't add up, it downloads the full version (about 70 MB) instead. Your own files are never touched: `config.json`, the `.venv`, map images, downloaded data, the quest log, your fish buff values and quests you made in the quest editor. Offline? It just starts the version you have. To see whether a new version is out while the overlay runs, click *Check for updates* on the control panel's About page. To install it without waiting for the next start, click *Restart and update* (or *Restart*): the overlay closes, starts again the normal way (update check included) and keeps going with the game. Turn it off with `"check_for_app_updates": false` in config.json.

## Two editions

Each release has two zips with the same code and the same features:

- **`...-Windows.zip`, the exe edition:** `PoTQuestOverlay.exe` with everything it needs in its `_internal` folder (about 190 MB unpacked). Nothing to install; the first start downloads the map images. Calibration, the quest editor and the quest data update are in the control panel. `config.json`, `data\` and the log are next to the exe.
- **`...-Python.zip`, the Python edition:** the source code. `run.bat` sets up Python 3.12 and the packages in `.venv` on the first start (below). The `.bat` files are here too.

## Setup (Python edition)

`setup.bat` does everything (and `run.bat` calls it automatically when something is missing). To rebuild the quest data from scratch instead of using the included files:

```bash
.venv\Scripts\python.exe -m tools.fetch_potservers
```

1. **Game settings:** use **Windowed Fullscreen / Borderless**. Exclusive fullscreen draws over every overlay.
2. **Screen positions** are worked out automatically for any resolution (see Quick start). Only if markers look off, run `calibrate.bat`, switch to the game within 5 seconds, and drag a box around the minimap (Enter), then around the quest list (Enter).
3. **Play:** run `run.bat`. The app sits in the system tray; click its icon for the control panel. The map is detected automatically.

## Start it together with the game

Control panel → Settings → **Desktop shortcut**. That shortcut opens the Alderon Games Launcher and the overlay together; click Play as usual. (The launcher has to start the game itself: it signs you in each time, so the game can't be started directly.) Until the game is running the overlay doesn't look at your screen at all, it only checks every 3 seconds whether the game's process exists; then it starts tracking, and it closes when you quit the game. The launcher is found wherever it's installed (its Windows uninstall entry or its `alderon-games://` link), and the shortcut gets its icon. No console window opens: the shortcut starts `tools.launch` with Python's windowless `pythonw.exe` (the update check, then the overlay). A shortcut made by an older version is updated to this by itself the next time the overlay starts. Plain `run.bat` works too: it shows a console for the update check only, then closes.

Only one overlay runs at a time. Starting it again while it's running (any shortcut, `run.bat` or the exe) opens the running overlay's control panel instead of a second copy, and skips the update check until the next start; the game shortcut then only opens the Alderon Games Launcher. (A second copy used to draw every marker and the map legend twice, a few pixels apart, and couldn't use the hotkeys.)

## Log

The overlay's messages (updates, map found, quests read, problems) are on the control panel's **Log** page, live, and saved to `data\overlay.log` (1 MB at most, plus one older file). *Copy all* puts them on the clipboard for a problem report. If the overlay ever fails to start, a message box shows the last lines; a hard crash also leaves its details in `data\overlay-crash.log`.

## Control panel

Click the overlay's icon in the system tray (bottom right) to open it; it opens by itself the first time. Closing it quits the overlay, unless *Quit to tray* is on (Settings): then closing it only hides it and the overlay keeps running in the tray. Right-clicking the icon gives a short menu: *Open control panel*, *Show markers* (F8), *Refresh quests and map now* (F9) and *Quit*.

The **Home** page shows what the overlay is doing right now (tracking you, looking for the minimap, waiting for the game...), your active quests with their marker colours, a few quick switches and the quest data's date.

| Option | Where | What it does |
|---|---|---|
| Show markers (F8) | Home, tray | Show/hide markers. F8 works in game too (change `toggle_hotkey` in config.json) |
| Refresh quests and map (F9) | Home, tray | If the minimap doesn't match the current map (you changed server), looks for it on the other maps for 15 s. Also rebuilds the quest list from what's on screen right now: 3 captures a moment apart, each read 3 ways; a quest counts if it's in at least 2 of the 3 captures. Brings back a quest that went missing and removes ones you've finished. "quests refreshed: N found" shows under the minimap. Change with `refresh_hotkey` |
| Open quest log | Quests | `data\quest_log.txt`: when quests were added or dropped, with what was read just before. Useful to see why one went missing |
| On the in-game map too | Home, Settings | Put quest markers on the big map when it's open |
| Nesting mode | Home, Quests | Off by default. On: every spawn of the game's seven nest building materials (bones, branches, kelp, mud, reeds, rocks, roots), each in its item colour with its own shape (bones ▲, branches ■, rocks ◆, mud ●, roots/reeds/kelp leaf), on the minimap and the big map, with a legend line each. The "Hoard: Nesting Materials" event, and the "Finish Nest Construction" quest while it's in your quest list, show the same items without the toggle |
| Hide underwater items | Quests | Off by default. On: quest and Hoard items more than 2.5 m below the water's surface aren't shown (starfish and anemones on the seabed, sponges at the bottom of a lake...). Items floating on the surface or in the shallows still are. Worked out from Potservers' spawn heights (`python -m tools.build_underwater`) |
| Every spawn on the in-game map | Quests | Off (default): the big map shows the same as the minimap, the quest area's spawns plus those near you. On: every spawn of those items anywhere on the map, for planning a route (common items like reeds can mean a lot of dots) |
| Show all quests | Quests | Ignore the quest list and show every quest's points on the minimap |
| Detect the map automatically, or pick one | Map | Auto-detect on/off, or pick Riparia, Gondwa, Gondwa TLC or Panjura by hand |
| Party position sharing | Party | Create or join a room with a short code (up to 16 players) to see friends on the same map on your minimap and in-game map. Set your display name and room code here; leave at any time |
| Fade markers while moving the map | Settings | On by default. Fades markers out while dragging or zooming the in-game map, then fades them back in at rest (`Instant`, `Fast`, `Normal`, `Slow`) |
| Fresh water | Home, Food & water | Lakes, ponds and rivers you can drink from as translucent blue areas, on the minimap and the in-game map. Built in (`data\freshwater\`), nothing is worked out on your PC. Outlines are traced from the map image; water joined to the sea never counts (so Riparia's big delta isn't marked). [VulnonaMAP](https://vulnona.com/game/map/) (by Coco.N) guides which inland water is drinking water and where the small ponds and streams are |
| Food | Food & water | Show where food is, on the minimap and the in-game map, independent of quests. Groups: Fish (fish, diseased fish, krill feeding areas), Shellfish, Meat (carrion, critter burrows), Insects, Fruits & berries, Nuts & seeds, Mushrooms (edible ones), Plants & herbs. Each group has a switch for all of it and a chip per item (items not on the current map are greyed out); each group has its own marker shape (fish shape for fish, triangles for meat, squares for insects…). "Hide all food" turns everything off |
| Points of interest | Home, Places | Off by default. On: a gold star with its name on each named area of the map (Riparia 22, Gondwa 54, Gondwa TLC 22, Panjura 74, including Panjura's waystones and havens), and a smaller pale star with its name on each smaller spot you discover inside them ("Landmarks": 63 each on Riparia, Gondwa and Gondwa TLC, none listed on Panjura). On the minimap and the in-game map; names that would overlap one already written are left out. From Potservers' map data (its regions and landmarks), which comes with the quest data |
| Lookouts | Home, Places | Off by default. On: an eye marker on every lookout tree (Gondwa 50, Gondwa TLC 50, Riparia 28; Potservers lists none on Panjura yet). Same source |
| Fish buffs | Fish buffs | Switch a fish on and a reminder of its buff shows left of the minimap (and in the in-game map's legend), e.g. "Pike - Stamina recovery up". Covers Pike, Tuna, Catfish, Trout, Kelp Shark, Arapaima, River Stingray, Manta Ray, Basilemys and Green Turtle (from pathoftitans.wiki). Only Arapaima's numbers are known there (+20%, 2 min); *Edit buff values...* opens `data\fish_buffs.json` to fill in the rest (e.g. `"amount": "+20%"`), then Settings → *Reload* |
| Update speed | Settings | How often markers update: Power saver (5/6 per second), Balanced (10/12, default), Smooth (20/15), Fastest (30/20). First number is the minimap, second the in-game map. For other values, Settings → *config.json: Edit*: change `tracking_fps` and `map_screen_fps`, save, then *Reload* |
| What did it read? | Home, Quests | What OCR read, and which quests it matched |
| Quest editor | Quests | Browse quests, or add your own markers |
| Calibrate | Settings | Re-mark minimap and quest list positions |
| Start menu shortcut | Settings | Adds *PoT Quest Overlay* to the Start menu, with the overlay's icon: starts it on its own, without a console window (right-click it there to pin it to Start or the taskbar) |
| Open this panel when the overlay starts | Settings | On by default. Started with the desktop shortcut, the panel shows "Waiting for Path of Titans" and minimises itself when the game starts |
| Quit to tray | Settings | Off by default: closing the control panel quits the overlay. On: closing it only hides it, the overlay keeps running in the tray, and *Quit* in the tray icon's menu stops it (`quit_to_tray` in config.json) |
| Log | Log | What the overlay is doing, live (see [Log](#log)) |

## Updating the data (after a game patch)

Potservers updates its quest data a while after each game patch. **The overlay takes care of it by itself:** each time it starts it checks Potservers (one small request, under a second, in the background), and if newer data is out it downloads it **in the background while you keep playing**. A notification says so, progress shows on the control panel's Home page, and the overlay switches to the new quests by itself when it's done. If you quit halfway, the next start continues where it stopped.

Settings in config.json: `auto_update_data: false` only shows a notification to click instead; `check_for_data_updates: false` turns the check off completely. *Update now* on the control panel's Home page runs it by hand.

The update itself is **`update-data.bat`** (about 15 minutes: every quest is re-downloaded, slowly, to respect the site's limits). It:

- re-downloads every quest, so changed objectives are picked up,
- removes quests the patch took out, and adds new ones,
- downloads map images only if they changed,
- continues where it stopped if it gets interrupted (just run it again).

Afterwards click *Reload* in the control panel's Settings (or restart the overlay). Quests you made yourself in the quest editor are kept; edits to imported quests are replaced. Every PC updates its own quest data this way, so there's nothing to send around.

The same from a terminal:

```bash
.venv\Scripts\python.exe -m tools.fetch_potservers --refresh
```

### When a patch redraws a map

The overlay finds you by matching the minimap against a picture of the whole map. When a game update redraws a map (new lakes, new colours) and Potservers still has the old picture, the minimap no longer matches it and tracking stops or comes and goes. Until Potservers catches up, the release then ships the game's own picture of that map in `data\game_maps\` (last time: Riparia, redrawn in the update of 18 December 2026, until Potservers had the new picture a day later; none is shipped right now). It's lined up with Potservers' picture, so quests and spawns stay in the same places. The overlay uses it only while your downloaded picture in `data\maps\` is the old one; once the data update downloads Potservers' new picture, that is used again by itself. When the overlay starts and finds a picture in `data\maps\` from before a map was redrawn (the release's quests are placed on the new one), it downloads Potservers' new picture straight away.

## Tuning (`config.json`)

All settings are listed with comments in [potoverlay/config.py](../potoverlay/config.py). The most useful ones:

- `quest_match_threshold` (0–100): lower it if quests aren't detected, raise it if wrong ones are.
- `quest_miss_tolerance`: how many OCR reads a quest may be missing before its markers disappear.
- `smoothing`: lower = steadier markers, higher = snappier.
- `marker_radius`, `show_labels`, `show_offscreen_arrows`, `show_legend`: marker look.
- `auto_detect_map`, `map_search_after_s`: automatic map switching. The other maps are only searched at start (until the minimap is found) and after F9, so menus and loading screens don't load them.
- `cpu_threads`: CPU threads for matching (default 2, so the game keeps its CPU).
- `map_screen_mode`, `map_fade_on_move`, `map_fade_speed`, `map_screen_fps`, `map_screen_min_inliers`: in-game map markers. `map_fade_on_move` (Settings → *Fade markers while moving the map*) fades markers out while dragging or zooming and back in at rest (`map_fade_speed`: `"instant"`, `"fast"`, `"normal"`, `"slow"`). Raise `map_screen_min_inliers` if something other than the map ever triggers them.
- `only_when_game_focused`: markers hide when you alt-tab. With `stay_when_game_visible` (on by default; control panel: Settings → *Stay on when I click another window*) they stay while the game is still the window you see where the minimap and quest list are, e.g. after clicking a window on another screen and going back to the game with a controller.

## Tools and tests

| Command | What it does |
|---|---|
| `test-match.bat` | Finds your position in `data/calibration.png` and writes `data/locator_debug.png` |
| `python -m tools.preview` | Draws the overlay onto `data/calibration.png` (OCR + matching + markers) → `data/preview.png` |
| `python -m tools.build_quests` | Rebuild `data/quests/*.json` from the downloaded data |
| `python -m tools.build_item_colors` | Work out each item's marker colour from its picture on Potservers (`data/item_colors.json`) |
| `python -m tools.trim_install` | Remove the parts of the installed packages the overlay never uses (Qt's QML engine, Designer, translations, a video library): about 180 MB. Runs by itself after setup and on every start |
| `python -m tools.fetch_vulnona` | Re-download VulnonaMAP's water data (4 small files) and rebuild `data/freshwater/*.json` (`python -m tools.build_freshwater` rebuilds without downloading). Riparia's is left as it is: only its picture was redrawn in December 2026, so its fresh water was carried over and only the outlines redrawn (`--redraw`, see the tool's notes) |
| `python -m tests.test_basics` | OCR, quest matching (incl. a real HUD screenshot), markers, map detection, the game's own map pictures, capture hiding |
| `python -m tests.test_capture` | DXGI capture error recovery, cursor-only frames, and `mss` fallback |
| `python -m tests.test_party` | Party room codes, relay sync/auth/sanitization, Cloudflare Worker logic, and party markers |
| `python -m tests.test_e2e` | Shows a fake minimap + quest list for a few seconds and runs the whole app against them |
| `python -m tests.test_mapview` | In-game map detection on simulated map screens; gameplay screenshots must not trigger it |
| `python -m tests.test_modes` | Minimap → map screen → minimap switching, with scripted frames |
| `python -m tests.test_tracker_errors` | Tracking carries on after a frame fails: markers hidden meanwhile, then shown again, switches still work |
| `python -m tests.test_speed_menu` | Control panel *Update speed* presets and custom values from config.json |
| `python -m tests.test_quit_to_tray` | Closing the control panel quits the overlay, or only hides it with *Quit to tray* on |
| `python -m tests.test_exe_update` | The exe edition: what the release zips hold, finishing an update (your files and quests kept), exe-mode tools and shortcuts, local-only files kept out of the build, `appkit\` matching its repository |
| `python -m tests.test_self_update` | The Python edition's updater against a fake release: your settings, maps and own quests kept |
| `python -m tests.test_launch` | Starting without a console: the launcher, its log and error message, the desktop shortcut, run.bat |
| `python -m tests.test_gamelaunch` | Starting with the game (the desktop shortcut): finding the Alderon launcher, waiting for the game without screen capture, quitting when it closes |
| `python -m tests.test_instance` | One overlay at a time: a second start opens the running one's control panel instead, and doesn't update its files |
| `python -m tests.test_focus` | The overlay stays on while the game is in view but another window has the focus |
| `python -m tests.test_refresh` | F9 quest refresh, the quest log, and that F9 can be registered |
| `python -m tests.test_layers` | Food layers: data (fish spawns are on water), placement, the Food menu, no needless repaints |
| `python -m tests.test_update_flow` | "Update quest data": runs in the background, shows progress, overlay keeps working, reloads by itself |
| `python -m tests.test_update_check` | The startup check for newer quest data (faked answers: newer, same, offline) |
| `python -m tests.test_updater` | The data updater against a fake Potservers: removed/new quests, unchanged images, resuming |
| `python -m tests.test_live_reads` | Quest tracking on 127 real, noisy OCR reads from a play session (stable list, right titles, F9) |
| `python -m tests.replay_log --extract` | Turn your current `data\quest_log.txt` into new replay data for that test |
| `python -m tools.test_locator --synthetic` | Stress-test the minimap matcher on a generated map |

## Project layout

```
potoverlay/          the app
  app.py             tray, worker threads, picking the nearest quest variant
  panel.py           the control panel window
  applog.py          the log (data/overlay.log, the Log page)
  locator.py         minimap -> full map matching
  mapdetect.py       automatic map switching
  mapview.py         recognising the in-game map screen
  ocr.py             Windows OCR wrapper (+ brightening coloured quest titles)
  quests.py          quest catalog, parsing the quest list, matching
  markers.py         dot/ring/arrow placement
  overlay.py         the transparent window
  party.py           Party position sharing client (syncs with the relay)
  netutil.py         HTTPS host and redirect guards shared by update checks and tools
  appinfo.py         the overlay's settings for the shared updater (appkit)
relay/               Cloudflare Worker + Durable Object party relay
appkit/              updates, exe build and releases, shared with other apps (a copy: see appkit/SOURCE.txt)
tools/               fetch_potservers, build_quests, calibrate, quest_editor, test_locator, build_exe
packaging/           exe_entry.py: what PoTQuestOverlay.exe runs (the overlay, --run <tool>, --selftest)
tests/               checks that run without the game
data/maps/           full map images (4096 px), downloaded from Potservers
data/game_maps/      the game's own picture of a map Potservers hasn't updated yet (shipped only then)
data/quests/         quest catalogs per map (full-map pixel coordinates)
data/potservers/     raw downloaded data
```

## Notes

- This folder lives outside Documents because Windows Defender's Controlled Folder Access blocked Python from writing there.
- Some community servers have rules about third-party map helpers. Check before using this on one.

## Sharing it

Everyone downloads it from GitHub: the [latest release](https://github.com/FluffyTeddyy/Fluffys-Path-of-Titans-Quest-Overlay/releases/latest) has the exe edition (`-Windows.zip`, about 70 MB) and the Python edition (`-Python.zip`, about 0.6 MB: the code and quest data; `run.bat` sets up the rest on first start). To share it, send the link. Updates arrive by themselves.

(For the maintainer: `.venv\Scripts\python -m tools.publish_release "what changed"` bumps the version, builds both zips, pushes and creates the GitHub release; the Python zip is uploaded first, because updaters from before 1.2.0 take a release's first zip. `.venv\Scripts\python -m tools.build_exe` builds just the exe edition into `dist\`: PyInstaller, then the unused Qt/OpenCV parts removed, then the exe's `--selftest` (Qt image formats, map matching, Windows OCR), then the full zip plus the small update files (`-Windows-update.zip`: the exe, the data and whatever changed in `_internal` since the latest release; `-Windows-files.json`: every file's size and SHA-256). Players never need to pick those two: the release page shows them, but the overlay uses them by itself. It stops if a local-only file from `.git\info\exclude` got into the exe.)
