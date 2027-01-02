"""Build complete standalone Python-free Windows release package & .zip for AC2EVO Converter."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

VERSION = "0.16.1"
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

README_EN = f"""====================================================================
  ac2evo Studio — AC1 → Assetto Corsa EVO Converter & Workshop (v{VERSION})
====================================================================

This archive is a standalone, Python-free Windows release.

[Quick Start]
1. Extract the ENTIRE archive to any folder (keep AC2EVO_Converter.exe
   next to its _internal folder).
2. Double-click AC2EVO_Converter.exe to launch ac2evo Studio.
   - The UI automatically detects your Windows language (English / 中文)
     and includes a 1-click "EN / 中文" switcher in the top bar.
   - Drag and drop AC1 car/track folders, .zip archives, or ready
     .kspkg / .json files directly onto the window or EXE icon.
3. Select cars or tracks in your scanned local AC1 library and click
   "Convert & Install to Assetto Corsa EVO".
4. Packages are automatically installed to your Windows Saved Games folder:
   <Saved Games>\\ACE\\mods\\
5. Click "Launch AC EVO" (launches through Steam so you won't hit Steam
   permission errors) and drive!

[Prerequisites]
- Steam installation of Assetto Corsa EVO (0.10.0–0.10.2+).
- Recommended: Free "Assetto Corsa EVO SDK" in Steam (Library -> Tools)
  for full official Protobuf schema coverage and optional SDK workspace export.
- Optional: Assetto Corsa (AC1) for auto-scanning local cars & tracks.
- Note: Not perfect — for reference and easier porting. CSP-encrypted KN5
  mods are automatically detected and skipped (no DRM bypass).

[What's New in v{VERSION}]
- Track Physics Colliders & Anti-Flicker Overhaul (v0.16.1): Fixed AC1
  leading-zero & hyphenated collider prefixes (01ROAD, 01PITS-VAL, 02SAND,
  01WALL, 17PITS-MNZ, 01ASPH-SPA_BLACK_, etc.) so cars no longer fall into
  the void exiting pits; marked non-renderable AC1 physics meshes with
  official Kunos physics_only=True + not_renderable (eliminating road
  Z-fighting flicker); hid AC1 locator cubes (AC_PIT_*, AC_START_*, AC_TIME_*),
  lifted coplanar groove/skidmark decals (+1.5 cm), enabled full-precision
  track UVs & infinite lodOut, and auto-disambiguated vanilla track names
  (e.g. Monza (AC1), Imola (AC1)). Verified across 14 tracks/layouts.
- Full Bilingual UI (English / 中文): Auto-detects Windows OS language on
  first launch with live 1-click "EN / 中文" switching (incorporating
  community English UI translations & Qt layout polish from PR #1).
- Mod Tracks Now Visible in AC EVO 0.10.2+: Fixed TrackContainersContentData
  (Content_TestStage_LiveContent = 10 + all 5 game mode rows), official UI
  trackmap slugs, and an atomic, bit-for-bit reversible 3-entry Track Registry
  Hook in Station 2 (with 1-click "Restore Vanilla content.kspkg").
- Steam Launch Fix: Launching AC EVO from the app now uses
  steam://rungameid/3058630, preventing "User has not permission to run this product".
- Better 3rd-Party Mod Support: Resolves redirected Windows Saved Games
  folders via SHGetKnownFolderPath, auto-generates missing <car>.json when
  dropping ready .kspkg mods, tries multiple data.acd key fallbacks for
  renamed car folders, and clearly explains CSP-encrypted mod skips.
- Stock AC1 Dashboard Displays Fixed: 3D DISPLAY_DATA proximity matching +
  synthetic planar Coherent UI screen quad fallback so original Kunos AC1
  cars show live cockpit telemetry without overwriting analog dials.

[CLI Usage (Optional)]
  AC2EVO_Converter.exe doctor
  AC2EVO_Converter.exe studio --lang en
  AC2EVO_Converter.exe convert "E:\\...\\cars\\ferrari_f40"
  AC2EVO_Converter.exe convert-track "E:\\...\\tracks\\magione"
  AC2EVO_Converter.exe track-hook --enable | --restore
  AC2EVO_Converter.exe --legacy-tk   (classic Tkinter GUI)
"""

README_CN = f"""====================================================================
  ac2evo Studio — AC1 → Assetto Corsa EVO 转换器与工坊 (v{VERSION})
====================================================================

本压缩包为【完整绿色免安装版】，已内置全部运行环境（无需安装 Python）。

【使用方法】
1. 将整个压缩包解压到任意文件夹（注意：不要只拖出单个 exe，请保持
   AC2EVO_Converter.exe 与同级 _internal 文件夹在一起）。
2. 直接双击 AC2EVO_Converter.exe 启动图形界面（无黑框命令行窗口）。
   - 界面首次启动自动识别系统语言（中文 / English），顶栏支持一键实时切换「EN / 中文」。
   - 支持将 AC1 车辆/赛道文件夹、.zip 或成品 .kspkg / .json 直接拖入窗口或图标。
3. 在左侧勾选要转换的 AC1 车辆或赛道，点击「一键转换并安装到 Assetto Corsa EVO」。
4. 转换完成后自动安装至 Windows「保存的游戏」目录（支持自定义重定向路径与 NTFS 联接）：
   <Saved Games>\\ACE\\mods\\
5. 点击界面顶栏「启动游戏」（通过 Steam 协议启动，避免权限报错）即可进游戏驾驶。

【前置条件】
- 本机已通过 Steam 安装 Assetto Corsa EVO（适配 0.10.0–0.10.2+）。
- 建议在 Steam「库 → 工具」免费安装官方 Assetto Corsa EVO SDK，以获得完整协议与 SDK 工程导出。
- 如需自动扫描本地 AC1 车辆/赛道库，需已安装 Assetto Corsa 1；也可直接拖放任意未加密目录或 .zip。
- 提示：非完美，仅供参考和方便移植；使用 CSP 第三方加密锁定的 KN5 模组会自动识别并跳过。

【v{VERSION} 重点更新】
- 赛道碰撞体与防闪烁全面修复（v0.16.1 新增）：修复 AC1 前导 0 与带连字符的物理路面命名识别（01ROAD、01PITS-VAL、02SAND、01WALL、17PITS-MNZ、01ASPH-SPA_BLACK_ 等），彻底解决 Vallelunga 等赛道开出维修区掉进虚空问题；为不可见物理路面设置官方 physics_only=True 与 not_renderable 彻底消除重面闪烁（Z-fighting）；隐藏 AC_PIT_*/AC_START_*/AC_TIME_* 辅助方块并去重出生点；对同平面胎痕（groove/skid）自动抬升 1.5 cm；启用全精度赛道 UV 与无限视距，并为与 AC EVO 原版重名的赛道自动追加 (AC1) 消歧（已实测通过 14 条赛道/布局）。
- 完整中英双语界面（中文 / English）：自动跟随 Windows 系统语言，支持顶栏一键实时切换并记忆偏好；整合社区 PR #1 英文翻译、Qt 宽屏/缩窄排版细节修复与源码 venv 启动脚本。
- 修复 AC EVO 0.10.2+ Mod 赛道不显示问题：补齐官方 Content_TestStage_LiveContent (10) 与 5 行全模式布局结构、官方赛道图命名规范，并在赛道工位提供原子化、可逐字节 SHA-256 还原的 3 条目 Track Registry Hook（支持一键「恢复原版 content.kspkg」）。
- 修复软件内启动游戏报 Steam 权限错误：改为调用 steam://rungameid/3058630 启动 AC EVO，彻底解决 "User has not permission to run this product"。
- 增强第三方 Mod 兼容性：通过 Windows SHGetKnownFolderPath 正确解析迁移后的 Saved Games 路径、拖入无 .json 的成品 .kspkg 自动合成注册 JSON、改名车辆目录自动多候选解密 data.acd、批量日志明确提示 CSP 加密跳过原因。
- 修复 AC1 原厂车座舱数显不亮问题：升级 3D DISPLAY_DATA 空间邻近匹配并过滤表盘/玻璃/多层材质，对合并网格车型自动生成贴合 DISPLAY_DATA 的合成 Coherent UI 遥测屏幕。
- 保留全部原生特性：纯原生 Qt 6 + OpenGL 3.3 Core 4× MSAA 3D 展厅（含跳灯动画、倾斜主销与悬挂连杆求解）、动力底盘工坊、涂装 PBR 实验室、原生 FMOD 2.03 声浪移植与完整车灯模块。

【命令行高级模式（可选）】
  AC2EVO_Converter.exe doctor
  AC2EVO_Converter.exe studio --lang zh
  AC2EVO_Converter.exe convert "E:\\...\\cars\\ferrari_f40"
  AC2EVO_Converter.exe convert-track "E:\\...\\tracks\\magione"
  AC2EVO_Converter.exe track-hook --enable | --restore
  AC2EVO_Converter.exe --legacy-tk   (切换回旧版 Tkinter 界面)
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

    # Write bilingual README files into release folder
    (OUT_APP_DIR / "README.txt").write_text(README_EN.strip() + "\n", encoding="utf-8")
    (OUT_APP_DIR / "使用说明.txt").write_text(README_CN.strip() + "\n", encoding="utf-8")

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
