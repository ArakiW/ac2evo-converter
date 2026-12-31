"""Build complete standalone Python-free Windows release package & .zip for AC2EVO Converter."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

VERSION = "0.15.5"
REPO_ROOT = Path(__file__).resolve().parent.parent
ICO_PATH = REPO_ROOT / "ac2evo" / "assets" / "ac2evo.ico"
ENTRY_SCRIPT = REPO_ROOT / "scripts" / "ac2evo_entry.py"
RELEASE_ROOT = REPO_ROOT / "release"
APP_NAME = "AC2EVO_Converter"
OUT_APP_DIR = RELEASE_ROOT / APP_NAME
OUT_ZIP_PATH = RELEASE_ROOT / f"{APP_NAME}_v{VERSION}_win64.zip"

# Exclude heavy unrelated host site-packages so the standalone release stays lean & fast
EXCLUDES = [
    "matplotlib", "scipy", "sympy", "mpmath", "onnxruntime", "IPython", "jedi",
    "parso", "pygments", "lxml", "bs4", "soupsieve", "av", "pypdf", "py7zr",
    "rarfile", "cryptography", "Cryptodome", "Crypto", "sqlalchemy", "SQLAlchemy",
    "aiohttp", "httpx", "httpcore", "requests", "urllib3", "rich", "cairosvg",
    "CairoSVG", "cairocffi", "fontTools", "fonttools", "pytest", "qrcode",
    "segno", "pydot", "networkx", "pillow_heif", "imagecodecs", "pefile",
    "capstone", "elftools", "pyelftools", "psutil", "yaml", "PyYAML",
    "zeroconf", "mutagen", "xlrd", "zxingcpp", "apkInspector", "miservice",
    "lunar_python", "pypinyin", "barcode", "markdown_it", "mako", "Mako",
    "jinja2", "markupsafe", "MarkupSafe", "flatbuffers", "kiwisolver",
    "contourpy", "cycler", "dateutil", "comtypes", "win32com", "pythoncom",
    "pywintypes", "unittest", "test", "doctest", "pdb",
    # Exclude unused Qt modules so pure native Qt 6 + OpenGL 3.3 bundle stays lean
    "PySide6.QtWebEngine", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebChannel", "PySide6.QtWebSockets", "PySide6.QtQml", "PySide6.QtQuick",
    "PySide6.QtQuickWidgets", "PySide6.QtQuick3D", "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
    "PySide6.QtNetwork", "PySide6.QtSql", "PySide6.QtSvg", "PySide6.QtSvgWidgets",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtPrintSupport", "PySide6.QtTest",
    "PySide6.QtXml", "PySide6.QtDBus", "PySide6.QtConcurrent", "PySide6.QtStateMachine",
    "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.Qt3DInput", "PySide6.Qt3DExtras",
    "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtGraphs",
    "PySide6.QtDesigner", "PySide6.QtHelp", "PySide6.QtUiTools",
    "ac2evo.studio_server",
]

README_TEXT = f"""====================================================================
  ac2evo — Assetto Corsa 1 → Assetto Corsa EVO One-Click Mod Converter (v{VERSION})
====================================================================

This is the complete portable version. Everything needed to run is included (no Python install required).

[HOW TO USE]
1. Extract the whole archive to any folder (do not drag out only the exe; keep
   AC2EVO_Converter.exe next to its _internal folder).
2. Double-click AC2EVO_Converter.exe to open the app (no console window).
   - You can also drop an AC1 car folder or .zip onto the AC2EVO_Converter.exe icon to preselect it.
3. Select the AC1 cars to convert on the left (Ctrl/Shift multi-select or Select All), then click
   "Convert & Install to Assetto Corsa EVO".
4. The official-format .kspkg and .json files are generated and installed to:
   %USERPROFILE%\\Saved Games\\ACE\\mods\\
5. Launch Assetto Corsa EVO. The cars appear on the car selection screen, ready to drive.

[PREREQUISITES]
- Assetto Corsa EVO (0.10.0+) installed via Steam, plus the free official Assetto Corsa EVO SDK from Steam "Library → Tools".
- To scan your local Steam AC1 car library, Assetto Corsa 1 must be installed. You can also manually pick any
  unencrypted AC1 car folder or .zip archive.
- Note: results are not perfect and are meant for reference and easier porting. You can also export an official SDK project for manual fine-tuning.
- Note: KN5 mods locked with third-party CSP encryption are detected and skipped automatically.

[FEATURES (v{VERSION})]
- 100% native Qt 6 + OpenGL 3.3 desktop app (rebuilt in v0.14.0): no browser, Microsoft Edge, WebView2, or local HTTP ports. Opens a native window on double-click and accepts dropped folders / .kspkg / .zip
- Hardware-accelerated OpenGL 3.3 Core real-time 3D PBR showroom: 4× MSAA, previews both installed AC EVO .kspkg mods and unconverted local AC1 .kn5 cars, with 360° orbit and 6 camera presets, turntable, wheel spin and front steering (-32° to +32°), real VehicleLight toggle, hardware wireframe overlay, 3 lighting setups, and material highlighting
- AC1 → AC EVO track converter: multi-layout AC1 tracks, spatial mesh chunks, surfaces.ini physics colliders, starting grid / pits / timing gates, fast_lane.ai & pit_lane.ai splines, SVG track maps, and non-destructive registry packaging
- Power and chassis workshop: reads installed car .kspkg files directly, with a live dual-trace dyno (power / torque / dashed stock comparison). Adjust power multiplier, redline, turbo boost, drivetrain, final drive, mass, brakes, springs, camber, and aero, swap between 351 official tyres and 81 official sound banks, clone independent variants, and restore the stock backup in one click
- Livery and PBR material studio: real-time sphere preview, adjustable paint tint, roughness, metalness, and clearcoat, plus PNG/JPG/DDS replacement of the body livery and thumbnail
- Mod library: one-click enable/disable, native sound / lights / LCD badges, backup restore, delete, and launching the game or official SDK
- Supports the official AC EVO 0.10.0 Protobuf schemas: 3D wheel rotation axis alignment with no ghosting, full VehicleLight module, automatic native AC1 FMOD 2.03 engine sound porting, and fixes for analog gauge needles and Coherent UI cockpit displays

[ADVANCED COMMAND LINE (OPTIONAL)]
  AC2EVO_Converter.exe doctor
  AC2EVO_Converter.exe convert "E:\\...\\cars\\ferrari_f40"
  AC2EVO_Converter.exe convert-track "E:\\...\\tracks\\magione"
  AC2EVO_Converter.exe --legacy-tk   (switch back to the classic Tkinter interface)
"""


def main() -> int:
    if not ICO_PATH.is_file():
        from build_launcher_exe import build_icon
        build_icon(ICO_PATH)

    RELEASE_ROOT.mkdir(parents=True, exist_ok=True)
    if OUT_APP_DIR.exists():
        shutil.rmtree(OUT_APP_DIR)

    with tempfile.TemporaryDirectory(prefix="ac2evo_pyi_") as td:
        td_p = Path(td)
        work_dir = td_p / "build"
        spec_dir = td_p / "spec"
        dist_dir = RELEASE_ROOT

        cmd = [
            sys.executable, "-m", "PyInstaller",
            "--onedir",
            "--windowed",
            "--noconfirm",
            "--clean",
            "--name", APP_NAME,
            "--icon", str(ICO_PATH),
            "--distpath", str(dist_dir),
            "--workpath", str(work_dir),
            "--specpath", str(spec_dir),
            "--paths", str(REPO_ROOT),
            "--add-data", f"{ICO_PATH};ac2evo\\assets",
            "--collect-submodules", "ac2evo",
            "--collect-submodules", "google.protobuf",
            "--hidden-import", "OpenGL.platform.win32",
            "--hidden-import", "OpenGL.arrays.numpymodule",
        ]
        for ex in EXCLUDES:
            cmd.extend(["--exclude-module", ex])
        cmd.append(str(ENTRY_SCRIPT))

        print("Running PyInstaller standalone build...")
        subprocess.run(cmd, cwd=str(REPO_ROOT), check=True)

    # Write user guide into release folder
    (OUT_APP_DIR / "README.txt").write_text(README_TEXT.strip() + "\n", encoding="utf-8")

    # Compute unpacked stats
    all_files = [p for p in OUT_APP_DIR.rglob("*") if p.is_file()]
    unpacked_mb = sum(p.stat().st_size for p in all_files) / (1024 * 1024)
    print(f"Unpacked standalone folder: {OUT_APP_DIR} ({len(all_files)} files, {unpacked_mb:.1f} MB)")

    # Pack complete portable .zip archive
    if OUT_ZIP_PATH.exists():
        OUT_ZIP_PATH.unlink()
    with zipfile.ZipFile(OUT_ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for fp in sorted(all_files):
            arc = Path(APP_NAME) / fp.relative_to(OUT_APP_DIR)
            zf.write(fp, arcname=str(arc))

    zip_mb = OUT_ZIP_PATH.stat().st_size / (1024 * 1024)
    print(f"Created release ZIP: {OUT_ZIP_PATH} ({zip_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
