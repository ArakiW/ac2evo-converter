"""Build complete standalone Python-free Windows release package & .zip for AC2EVO Converter."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

VERSION = "0.11.0"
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
- 适配 AC EVO 0.10.0 官方 Protobuf 协议，全量索引 351 款官方轮胎（含 F1/GT3 光头胎）与 81 套官方声浪
- 轮胎旋转轴 3D 对齐与重影消除：自动消除 AC1 轮毂静态倾角旋转轴歪斜、外圈轮缘 YZ 质心归零并同步补偿轮毂骨骼、读取 blurred_objects.ini 彻底消除高速残影与金属覆盖轮胎重影
- 完整车灯系统模块：解析 AC1 lights.ini，生成官方 VehicleLight 材质、FunctionMask1/2 通道贴图、CarLightingSystemData 多级灯光逻辑（日行/近光/远光/刹车/倒车/雾灯雨灯/转向灯/Pit限速闪烁）与 3D 物理光源发射器
- AC1 原生声浪自动移植：通过 AC EVO 原生 fmod.dll 解码 AC1 车辆 sfx/*.bank 引擎声浪采样，按转速精准重采样并编译为符合 AC EVO 2.03 规范的原生 .bank（绑定官方未使用事件槽，无原声浪时自动回退至 81 套官方声浪）
- 3D 轮毂贴合自动判定 + 轮毂偏距归零 + EXT_TYRE 防闪退
- 方向盘真实转向柱倾角 + 车手双手 201 帧解析 IK 抓握与转向动画
- 机械指针仪表绑定（含油压/油温）+ 提取 Alpha 通道 OpacityMap 修复表盘遮挡 + lights.ini 指针/刻度自发光
- 座舱数字屏幕 Coherent UI 实时遥测显示（修复 data-page 隐藏与双屏拆分，自动清理共面覆层，自适应宽屏/方屏布局）
- 玻璃反射（EXT_WINDOWS / INT_WINDOWS）与车内/左/右三后视镜材质映射
- 混动 KERS/ERS（含前桥电机与档位门控）+ 倒档修复 + 全赛道自由漫游 DRS 物理转换
- 1024×1024 选车缩略图等比无压扁展厅渐变合成

【命令行高级模式（可选）】
  AC2EVO_Converter.exe doctor
  AC2EVO_Converter.exe convert "E:\\...\\cars\\ferrari_f40"
  AC2EVO_Converter.exe convert "E:\\...\\cars\\ferrari_f40" --audio-mode official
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
