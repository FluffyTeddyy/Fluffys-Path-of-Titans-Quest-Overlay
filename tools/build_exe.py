"""Build the exe edition: PoTQuestOverlay.exe, no Python needed (maintainer tool; publish_release runs it).

    .venv\\Scripts\\python -m tools.build_exe      # -> dist/PoT-Quest-Overlay-<version>-Windows.zip (+ update files)

Uses PyInstaller (one folder, no console) from the project's .venv, installing it there first if
needed. The unused Qt and OpenCV parts (tools/trim_install.py's list and a few more) are removed
from the build. The zip holds pot-quest-overlay/PoTQuestOverlay.exe, its _internal folder, VERSION,
the shipped data (quests, fresh water...) and the docs; the player's config.json, map images and
logs are made next to the exe on the first start.

Besides the full zip, two smaller files for updates (potoverlay/exe_update.py):
  ...-Windows-files.json   every file of the build with its size and SHA-256, and which are in:
  ...-Windows-update.zip   everything outside _internal (the exe, which holds our code, and the data)
                           plus the _internal files that differ from the latest published release.
An installed exe downloads the update zip when every file it lacks is in there (usually ~4 MB),
the full zip otherwise.

Local-only files (.git/info/exclude, e.g. potoverlay/local_extras.py) are kept out of the exe, and
the build stops if one got in anyway.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import urllib.request
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from potoverlay.config import EXE_NAME  # noqa: E402
from tools import make_release, self_update, trim_install  # noqa: E402

PYINSTALLER = "pyinstaller==6.22.3"
NAME = Path(EXE_NAME).stem      # potoverlay/exe_update.py expects PoTQuestOverlay.exe
ZIP_SUFFIX = "-Windows.zip"     # tools/self_update.py tells the release's files apart by these
PATCH_SUFFIX = "-Windows-update.zip"
FILES_SUFFIX = "-Windows-files.json"
WORK = ROOT / "build" / "exe"

# Never in the exe. Local-only extras (they'd be picked up from this folder otherwise), and modules
# the overlay never imports that PyInstaller would pull in through other packages.
LOCAL_ONLY = ["potoverlay.local_extras", "potoverlay.reports", "tools.analyze_reports"]
EXCLUDE = LOCAL_ONLY + [
    "tkinter", "unittest", "pydoc", "pytest", "_pytest", "setuptools", "pip", "PyInstaller",
    "PySide6.QtNetwork", "PySide6.QtSvg", "PySide6.QtOpenGL", "PySide6.QtQml", "PySide6.QtQuick",
    "PySide6.QtLabsStyleKit"]
# Imported inside functions or started with --run (packaging/exe_entry.py): listed so they're surely in.
HIDDEN = ["winrt.windows.media.ocr", "winrt.windows.globalization", "winrt.windows.graphics.imaging",
          "winrt.windows.storage.streams", "winrt.windows.foundation", "winrt.windows.foundation.collections",
          "tools.calibrate", "tools.quest_editor", "tools.fetch_potservers", "tools.build_quests",
          "tools.self_update", "potoverlay.exe_update"]
# Left in _internal after PyInstaller and unused (on top of tools/trim_install.py's list).
EXTRA_REMOVE = [
    "PySide6/Qt6Network.dll", "PySide6/Qt6Svg.dll", "PySide6/Qt6OpenGL.dll", "PySide6/Qt6Lottie*.dll",
    "PySide6/pyside6qml*", "PySide6/plugins/iconengines",
    "PySide6/plugins/imageformats/qsvg.dll", "PySide6/plugins/imageformats/qpdf.dll",
    "PySide6/plugins/imageformats/qicns.dll", "PySide6/plugins/imageformats/qtga.dll",
    "PySide6/plugins/imageformats/qtiff.dll", "PySide6/plugins/imageformats/qwbmp.dll",
    "PySide6/plugins/imageformats/qgif.dll",
    "PySide6/plugins/platforms/qminimal.dll", "PySide6/plugins/platforms/qoffscreen.dll",
    "PySide6/plugins/platforms/qdirect2d.dll",
]
# Must still be there, or the exe can't start / show the maps and icons / read the quest list.
REQUIRED = [EXE_NAME, "_internal/PySide6/plugins/platforms/qwindows.dll",
            "_internal/PySide6/plugins/imageformats/qico.dll", "_internal/PySide6/plugins/imageformats/qwebp.dll",
            "_internal/potoverlay/assets/icon.ico", "_internal/cv2", "_internal/winrt",
            "data/quests/riparia.json", "VERSION", "LICENSE"]
# Next to the exe (not in _internal): what the release zip ships besides the code.
SHIPPED = [p for p in make_release.INCLUDE if p.startswith("data/")] + ["README.md", "LICENSE", "docs/*.md"]


def version() -> str:
    return (ROOT / "VERSION").read_text(encoding="utf-8").strip()


def ensure_pyinstaller() -> None:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print(f"Installing {PYINSTALLER} into this environment...", flush=True)
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", PYINSTALLER],
                       check=True)


def version_file(ver: str) -> Path:
    """Name, version and icon in the exe's Properties > Details (and for antivirus heuristics)."""
    nums = (list(self_update.parse(ver)) + [0])[:4]
    tup = ", ".join(map(str, nums))
    text = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({tup}), prodvers=({tup}), mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'FluffyTeddyy'),
      StringStruct('FileDescription', "Fluffy's Path of Titans Quest Overlay"),
      StringStruct('FileVersion', '{ver}'),
      StringStruct('InternalName', '{NAME}'),
      StringStruct('OriginalFilename', '{EXE_NAME}'),
      StringStruct('ProductName', "Fluffy's Path of Titans Quest Overlay"),
      StringStruct('ProductVersion', '{ver}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    p = WORK / "version_info.txt"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def run_pyinstaller(ver: str) -> Path:
    dist = WORK / "dist"
    shutil.rmtree(dist, ignore_errors=True)
    from potoverlay import appicon
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
           "--onedir", "--windowed", "--name", NAME,
           "--icon", str(appicon.ICO_PATH),
           "--version-file", str(version_file(ver)),
           "--distpath", str(dist), "--workpath", str(WORK / "work"), "--specpath", str(WORK),
           "--paths", str(ROOT),
           "--add-data", f"{appicon.ICO_PATH.parent};potoverlay/assets",
           "--noupx"]
    for m in EXCLUDE:
        cmd += ["--exclude-module", m]
    for m in HIDDEN:
        cmd += ["--hidden-import", m]
    cmd.append(str(ROOT / "packaging" / "exe_entry.py"))
    print("Running PyInstaller (a minute or two)...", flush=True)
    subprocess.run(cmd, cwd=ROOT, check=True)
    return dist / NAME


def bundled_modules() -> str:
    """The table of Python modules PyInstaller put into the exe (its PYZ archive)."""
    tocs = list((WORK / "work" / NAME).glob("PYZ-*.toc"))
    return "\n".join(t.read_text(encoding="utf-8", errors="replace") for t in tocs)


def check_local_only() -> None:
    toc = bundled_modules()
    if not toc:
        raise SystemExit("can't find PyInstaller's module list to check for local-only files")
    leaked = [m for m in LOCAL_ONLY if f"'{m}'" in toc]
    if leaked:
        raise SystemExit(f"local-only modules got into the exe: {', '.join(leaked)}")


def trim(app: Path) -> int:
    internal = app / "_internal"
    qt, cv = internal / "PySide6", internal / "cv2"
    targets = [qt / d for d in trim_install.QT_DIRS] + [f for pat in trim_install.QT_FILES for f in qt.glob(pat)]
    targets += [f for pat in trim_install.CV2_FILES for f in cv.glob(pat)]
    targets += [f for pat in EXTRA_REMOVE for f in internal.glob(pat)]
    freed = 0
    for p in targets:
        if p.exists():
            freed += trim_install._size(p)
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    return freed


def add_shipped(app: Path) -> list[str]:
    """Copies the data and docs next to the exe; returns their paths (for MANIFEST.txt)."""
    picked = sorted({p for pat in SHIPPED for p in ROOT.glob(pat) if p.is_file()})
    ignored = make_release.git_ignored(picked)
    rels = []
    for p in picked:
        if p in ignored:
            continue
        rel = p.relative_to(ROOT).as_posix()
        (app / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, app / rel)
        rels.append(rel)
    shutil.copy2(ROOT / "VERSION", app / "VERSION")
    # What this version ships besides the program, so an update can remove files a later one drops.
    (app / "MANIFEST.txt").write_text("\n".join(sorted(rels + ["MANIFEST.txt"])) + "\n", encoding="utf-8")
    return rels


def selftest(app: Path) -> None:
    """Runs the built exe's --selftest (Qt image formats, OpenCV's SIFT, Windows OCR)."""
    r = subprocess.run([str(app / EXE_NAME), "--selftest"], capture_output=True, text=True, timeout=120)
    out = (r.stdout + r.stderr).strip()
    print(out or f"selftest: no output (exit code {r.returncode})", flush=True)
    if r.returncode != 0:
        raise SystemExit("the built exe failed its self-test")


def folder_size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def fingerprints(app: Path) -> dict[str, list]:
    """{"_internal/cv2/...": [size, sha256], ...} for every file of the build."""
    return {p.relative_to(app).as_posix(): [p.stat().st_size, sha256(p)]
            for p in sorted(app.rglob("*")) if p.is_file()}


def previous_files() -> dict | None:
    """The file list of the latest published release, to leave unchanged libraries out of the update."""
    from potoverlay.config import UPDATE_REPO
    try:
        rel = self_update.latest(UPDATE_REPO)
        if not rel or not rel.get("files_url"):
            return None
        req = urllib.request.Request(rel["files_url"], headers={**self_update.HEADERS,
                                                                "Accept": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8")).get("files")
    except Exception as e:
        print(f"(No file list from the last release: {e}. The update zip holds the exe and data only.)", flush=True)
        return None


def patch_names(files: dict[str, list], prev: dict | None) -> list[str]:
    """What goes in the update zip: everything outside _internal, plus what changed inside it."""
    # Without the last release's list nothing in _internal is known to have changed: the update zip
    # is then the exe and data, and installs that lack anything else get the full zip.
    return sorted(n for n, fp in files.items()
                  if not n.startswith("_internal/") or (prev is not None and prev.get(n) != fp))


def write_zip(out: Path, app: Path, names) -> None:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for n in names:
            z.write(app / n, f"{make_release.TOP}/{n}")


def build(out_dir: Path | None = None) -> list[Path]:
    """Builds the exe edition; returns [full zip, update zip, file list] for the release."""
    if sys.platform != "win32":
        raise SystemExit("the exe can only be built on Windows")
    ver = version()
    ensure_pyinstaller()
    app = run_pyinstaller(ver)
    check_local_only()
    freed = trim(app)
    add_shipped(app)
    missing = [r for r in REQUIRED if not (app / r).exists()]
    if missing:
        raise SystemExit(f"the build is missing: {', '.join(missing)}")
    print(f"Trimmed {freed / 1e6:.0f} MB; the {app.name} folder is {folder_size(app) / 1e6:.0f} MB", flush=True)
    selftest(app)

    dist = out_dir or ROOT / "dist"
    dist.mkdir(parents=True, exist_ok=True)
    stem = f"PoT-Quest-Overlay-{ver}"
    files = fingerprints(app)
    out = dist / f"{stem}{ZIP_SUFFIX}"
    write_zip(out, app, files)
    print(f"-> {out.name}: {out.stat().st_size / 1e6:.0f} MB", flush=True)
    names = patch_names(files, previous_files())
    patch = dist / f"{stem}{PATCH_SUFFIX}"
    write_zip(patch, app, names)
    lst = dist / f"{stem}{FILES_SUFFIX}"
    lst.write_text(json.dumps({"version": ver, "files": files, "update_zip": names}), encoding="utf-8")
    print(f"-> {patch.name}: {patch.stat().st_size / 1e6:.1f} MB ({len(names)} of {len(files)} files), "
          f"{lst.name}", flush=True)
    return [out, patch, lst]


def main() -> int:
    build()
    return 0


if __name__ == "__main__":
    sys.exit(main())
