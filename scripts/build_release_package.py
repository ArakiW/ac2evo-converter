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

README_CN = f"""====================================================================
  ac2evo — Assetto Corsa 1 → Assetto Corsa EVO 一键 Mod 转换器 (v{VERSION})
====================================================================

本压缩包为【完整绿色免安装版】，已内置全部运行环境（无需安装 Python）。

【使用方法】
1. 将整个压缩包解压到任意文件夹（注意：不要只拖出单个 exe，请保持
   AC2EVO_Converter.exe 与同级 _internal 文件夹在一起）。
2. 直接双击 AC2EVO_Converter.exe 启动图形界面（无黑框命令行窗口）。
   - 也支持把 AC1 车辆文件夹或 .zip 压缩包直接拖到 AC2EVO_Converter.exe 图标上预选。
3. 在界面左侧勾选要转换的 AC1 车辆（支持 Ctrl/Shift 多选或全选），点击
   「一键转换并安装到 Assetto Corsa EVO」。
4. 转换完成后自动生成官方标准 .kspkg 与 .json 并安装至：
   %USERPROFILE%\\Saved Games\\ACE\\mods\\
5. 启动 Assetto Corsa EVO 即可在选车界面看到并正常驾驶。

【前置条件】
- 本机已通过 Steam 安装 Assetto Corsa EVO（适配 0.10.0+），并在 Steam「库 → 工具」免费安装官方 Assetto Corsa EVO SDK。
- 如需读取 Steam 本地 AC1 车辆库，需已安装 Assetto Corsa 1；也可直接手动选择任意
  未加密的 AC1 车辆文件夹或 .zip 包。
- 提示：转换结果非完美，仅供参考和方便移植，支持同步导出官方 SDK 工程以便手工精修。
- 注意：使用 CSP 第三方加密锁定的 KN5 模组会自动识别并跳过。

【已支持特性（v{VERSION}）】
- 100% 纯原生 Qt 6 + OpenGL 3.3 桌面客户端（v0.14.0 重构）：彻底零浏览器、零微软 Edge、零 WebView2、零本地 HTTP 端口依赖，双击即开原生窗口，支持直接拖放文件夹 / .kspkg / .zip
- 硬件加速 OpenGL 3.3 Core 实时 3D PBR 展厅：4× MSAA 硬件抗锯齿，同时支持预览已安装 AC EVO .kspkg 模组与本地未转换 AC1 .kn5 原车；支持 360° 自由视角与 6 档机位、转台自转、轮毂旋转与前轮转向（-32°~+32°）、真实 VehicleLight 车灯开关、硬件线框叠加、3 套棚拍光照与材质高亮检查
- AC1 → AC EVO 赛道转换器：支持多布局 AC1 赛道、空间网格分块、surfaces.ini 路面物理碰撞体、发车格/维修区/计时门、fast_lane.ai & pit_lane.ai 样条、SVG 赛道图及非破坏性注册表打包
- 动力与底盘工坊：直接读取已安装车辆 .kspkg，实时双曲线马力机（马力/扭矩/原厂虚线对比），支持动力倍率、红线、涡轮增压、驱动形式、主减速比、车重、刹车、弹簧、倾角、空力、351 套官方轮胎与 81 套官方声浪更换，支持独立变体克隆与一键还原原厂备份
- 涂装与 PBR 材质实验室：实时光学球体预览，支持调校车漆色调、粗糙度、金属度、清漆层，并可拖入 PNG/JPG/DDS 直接替换车身涂装与缩略图
- Mod 车库管理：一键启用/停用、查看原生声浪/车灯/数显标签、恢复备份、删除、启动游戏或官方 SDK
- 适配 AC EVO 0.10.0 官方 Protobuf 协议：轮毂旋转轴 3D 对齐与零重影、完整 VehicleLight 车灯模块、AC1 原生 FMOD 2.03 引擎声浪自动移植、机械仪表指针与座舱 Coherent UI 数显修复

【命令行高级模式（可选）】
  AC2EVO_Converter.exe doctor
  AC2EVO_Converter.exe convert "E:\\...\\cars\\ferrari_f40"
  AC2EVO_Converter.exe convert-track "E:\\...\\tracks\\magione"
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

    # Write Chinese README into release folder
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
