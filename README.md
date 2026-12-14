# ac2evo — Assetto Corsa (AC1) → Assetto Corsa EVO One-Click Mod Converter

<p align="center">
  <a href="https://youtu.be/mxaaX2TA7Po">
    <img src="docs/demo_youtube_en.jpg" alt="AC1 to AC EVO One-Click Mod Converter — English Demo on YouTube" width="840">
  </a>
</p>

<p align="center">
  <strong>▶ Watch Demo Video:</strong>
  <a href="https://youtu.be/mxaaX2TA7Po"><strong>YouTube (English · 1080p60)</strong></a>
  &nbsp;|&nbsp;
  <a href="https://www.bilibili.com/video/BV1HcCmzFE8H/"><strong>Bilibili (中文演示 · BV1HcCmzFE8H)</strong></a>
  &nbsp;|&nbsp;
  <a href="https://github.com/ArakiW/ac2evo-converter/releases"><strong>Download Portable EXE (Releases)</strong></a>
</p>

<p align="center">
  <a href="#english">English</a> &nbsp;·&nbsp; <a href="#中文说明">中文说明</a>
</p>

---

<a id="english"></a>

## English

> ⚠️ **Note: Not perfect — for reference and easier porting.**
> Free, open-source personal tool under active development. Some cockpit gauge needles and interior details are still a work in progress; optional unpacked official SDK project export is built in so you can fine-tune cars directly in the official Assetto Corsa EVO SDK.

Convert unencrypted **Assetto Corsa (AC1)** car mods (folder or `.zip`) into official **Assetto Corsa EVO 0.10.0** `.kspkg` + `.json` mod packages in one click and auto-install them into `Saved Games\ACE\mods\`.

### 📦 Prerequisites (Required)

Before running the converter, make sure you have installed via **Steam**:

1. **Assetto Corsa EVO** (`0.10.0+`)
2. **Assetto Corsa EVO SDK** (free in Steam: **Library → Tools** — required for reading official Protobuf schemas, 351 official tyres, 81 official FMOD sound banks, and packing official `.kspkg` archives)
3. **Assetto Corsa (AC1)** *(optional: for auto-scanning your local AC1 garage; you can also pick any unencrypted AC1 car folder or `.zip` archive)*

> Only supports **unencrypted** AC1 car mods (automatically detects and skips CSP-encrypted `.kn5` files; never bypasses DRM).

### 🚀 Quick Start

#### Option 1: Portable Windows EXE (Recommended — No Python Needed)

1. Download the latest `AC2EVO_Converter_v0.11.0_win64.zip` from **[Releases](https://github.com/ArakiW/ac2evo-converter/releases)**.
2. **Extract the full archive** to any folder (keep `AC2EVO_Converter.exe` next to its `_internal` folder).
3. Double-click `AC2EVO_Converter.exe`, select one or multiple AC1 cars (`Ctrl`/`Shift`), and click **Convert & Install to Assetto Corsa EVO**.
4. Packages are automatically installed to `%USERPROFILE%\Saved Games\ACE\mods\` (compatible with NTFS junctions to store mods on `D:` drive). Launch AC EVO and drive.

#### Option 2: Run from Source (Python 3.10+)

```powershell
pip install -r requirements.txt
python -m ac2evo gui
```

CLI commands:

```powershell
# Environment check (Steam AC1 / AC EVO / official SDK / mods directory)
python -m ac2evo doctor

# Search locally installed AC1 cars
python -m ac2evo list-ac1 --filter ferrari

# Batch convert and install (ports native AC1 FMOD engine sound by default)
python -m ac2evo convert ks_pagani_huayra_bc acfl_f1_2024_redbull

# Force matching one of the 81 official AC EVO sound banks instead of native AC1 audio
python -m ac2evo convert ks_pagani_huayra_bc --audio-mode official

# Export unpacked official SDK workspace for manual fine-tuning
python -m ac2evo convert ks_pagani_huayra_bc --workspace

# Build standalone portable Windows EXE (requires pyinstaller)
python scripts/build_release_package.py
```

### ✨ Core Highlights (v0.11.0)

- **Official 0.10.0 `.kspkg` Pipeline**: Reads official Protobuf descriptors from your local AC EVO / SDK installation and builds spec-compliant 64 MiB sorted hash-table `.kspkg` archives with 64KB linear-tiled `.texturemips`.
- **Wheel Rotation Axis Alignment & Zero Blur Ghosting (New in v0.11.0)**: Automatically removes baked KN5 static camber tilt so wheels spin strictly around their true coaxial X-axis, recenters outer rim geometry in YZ with synchronized `HUB_*` bone compensation, and filters AC1 `blurred_objects.ini` blur meshes to eliminate double-wheel / chrome-over-tyre ghosting.
- **Full Native AC EVO Car Lighting Module (New in v0.11.0)**: Parses AC1 `lights.ini` to build official `VehicleLight` materials with per-channel `FunctionMask1`/`FunctionMask2` textures, 3-stage `CarLightingSystemData` (DRL, low beam, high beam, brake, reverse, fog/rain/F1 pit-limiter blinkers, turn signals/hazards), and 3D physical emitters positioned from real lamp geometry.
- **Native AC1 FMOD Sound Bank Porting (New in v0.11.0)**: Decodes AC1 `sfx/*.bank` engine loops directly via AC EVO's own `fmod.dll`, pitch-matches and crossfades them into a compact 32 kHz PCM16 AC EVO FMOD 2.03 `.bank` bound to collision-free official event slots (with automatic fallback to 81 official sound banks).
- **Dashboard Gauges, Analog Needles & Coherent UI Displays**: Extracts alpha opacity masks and `lights.ini` emissives so analog needles/dials render cleanly, splits multi-screen cockpits (`INT_DISPLAY.material`), and drives live Coherent UI telemetry (RPM, gear, speed, boost, ERS, DRS).
- **351 Official Shared Tyres & Rim-Fit Guard**: Indexes official F1 2025 slicks, GT3 slicks & road tyres with 3D rim-wrap verification and `EXT_TYRE` crash protection.
- **Physics, Hybrid ERS, Reverse Gear & 201-Frame Driver IK**: Converts torque/coast/suspension/aero curves, hybrid ERS/KERS & free-roam DRS, fixes sequential `lockN` / reverse ratios, and synthesizes analytical palm-on-rim steering animations.
- **1:1 Garage Thumbnails & Optional Official SDK Project Export**: Generates `1024×1024` aspect-preserved garage cards and optionally exports unpacked workspaces to polish details inside `AssettoCorsaEVOEditor.exe`.

### ⚖️ Disclaimer

- This repository contains only the open-source converter code — **no game files, SDK binaries, or copyrighted mod assets are included**.
- Converted packages are intended for personal study and offline single-player use. Please respect original mod authors' licenses and do not redistribute converted mods without permission.

---

<a id="中文说明"></a>

## 中文说明

> ⚠️ **提示：非完美，仅供参考和方便移植。**
> 个人原创开源工具，完全免费，持续更新。部分座舱仪表指针与细节目前仍在完善中，支持导出官方 SDK 工程目录以便继续手工精修。

将未加密的 **Assetto Corsa (AC1)** 车辆 Mod（目录或 `.zip`）一键打包为符合 **Assetto Corsa EVO 0.10.0 官方管线** 规范的 `.kspkg` + `.json` 模组包，并自动安装到 `Saved Games\ACE\mods\`，进游戏即可驾驶。

📺 **演示视频**：[YouTube 英文版](https://youtu.be/mxaaX2TA7Po) ｜ [B 站中文版 BV1HcCmzFE8H](https://www.bilibili.com/video/BV1HcCmzFE8H/)

### 📦 使用前置（必看）

使用本转换器前，请确保本机已通过 Steam 安装：

1. **Assetto Corsa EVO**（适配 `0.10.0+`）
2. **Assetto Corsa EVO SDK**（在 Steam **「库 → 工具」** 中免费搜索安装，用于读取官方 Protobuf 协议、351 款官方轮胎与 81 套官方声浪并完成官方 `.kspkg` 封包）
3. **Assetto Corsa (AC1)**（可选：用于自动扫描本地 AC1 车库；也可直接选择任意未加密的 AC1 车辆文件夹或 `.zip` 包）

> 注意：仅支持**未加密**的 AC1 车辆 Mod（自动检测并跳过 CSP 加密 `.kn5`，不破解 DRM）。

### 🚀 快速开始

#### 方式一：下载绿色免安装 EXE（推荐，无需 Python）

1. 前往 **[Releases](https://github.com/ArakiW/ac2evo-converter/releases)** 下载最新 `AC2EVO_Converter_v0.11.0_win64.zip`。
2. **完整解压**到任意目录（保持 `AC2EVO_Converter.exe` 与同级 `_internal` 文件夹在一起）。
3. 双击 `AC2EVO_Converter.exe`，在左侧勾选要转换的车辆（支持 `Ctrl/Shift` 多选），点击 **「一键转换并安装到 Assetto Corsa EVO」**。
4. 转换完成后自动写入 `%USERPROFILE%\Saved Games\ACE\mods\`（兼容 NTFS 目录联接迁移到 D 盘以节省 C 盘空间），启动 AC EVO 即可游玩。

#### 方式二：从源码运行（Python 3.10+）

```powershell
pip install -r requirements.txt
python -m ac2evo gui
```

常用命令行（CLI）：

```powershell
# 环境自检（自动识别 Steam AC1 / AC EVO / 官方 SDK / mods 目录）
python -m ac2evo doctor

# 搜索本地已安装的 AC1 车辆
python -m ac2evo list-ac1 --filter ferrari

# 一键批量转换并安装（默认自动移植 AC1 原生引擎声浪）
python -m ac2evo convert ks_pagani_huayra_bc acfl_f1_2024_redbull

# 强制改为匹配 81 套官方 AC EVO 声浪
python -m ac2evo convert ks_pagani_huayra_bc --audio-mode official

# 导出未封包的官方 SDK 可编辑工程目录（便于进入官方 SDK 细调）
python -m ac2evo convert ks_pagani_huayra_bc --workspace

# 打包独立免安装 Windows EXE（需安装 pyinstaller）
python scripts/build_release_package.py
```

### ✨ 当前版本核心特性（v0.11.0）

- **官方 0.10.0 `.kspkg` 管线**：自动从本机已安装的 AC EVO / SDK 提取官方 Protobuf 描述符，按 64 MiB 排序哈希表 + 1 MiB 对齐 + 64KB 线性分块 `.texturemips` 规范打包。
- **轮胎旋转轴 3D 对齐与零重影（v0.11.0 新增）**：自动消除 AC1 KN5 轮毂自带的静态倾角歪斜，外圈轮缘 YZ 质心同轴归零并同步补偿 `HUB_*` 骨骼；自动解析 `blurred_objects.ini` 彻底消除高速残影双轮重影与金属覆盖轮胎问题。
- **完整官方车灯模块（v0.11.0 新增）**：自动解析 AC1 `lights.ini`，生成官方 `VehicleLight` 材质与 `FunctionMask1`/`FunctionMask2` 分通道贴图、3 档 `CarLightingSystemData`（日行/近光/远光/刹车/倒车/转向双闪/雾灯与 F1 Pit 限速闪烁雨灯）及按真实灯具位置摆放的 3D 物理光源。
- **AC1 原生声浪自动移植（v0.11.0 新增）**：调用本机 AC EVO 自带 `fmod.dll` 直接解码 AC1 `sfx/*.bank` 引擎声浪循环，按转速精准重采样并编译为符合 AC EVO FMOD 2.03 规范的原生 `.bank`（绑定至无冲突的官方事件槽；原车无声浪时自动回退至 81 套官方声浪）。
- **机械仪表指针与座舱 Coherent UI 数显**：自动提取 Alpha 透明通道与 `lights.ini` 自发光修复表盘遮挡与指针不亮问题；支持多屏座舱自动拆分（`INT_DISPLAY.material`）与实时遥测显示（转速/档位/车速/涡轮/ERS/DRS）。
- **351 款官方共享轮胎 + 轮毂防脱节**：全量索引官方 F1 / GT3 光头胎与街车胎，3D 轮毂贴合自动判定 + `EXT_TYRE` 渲染防闪退。
- **物理曲线 + 混动 / 倒档 + 201 帧车手双手 IK**：转换引擎动力/滑行/悬架/气动曲线，适配混动 ERS / KERS、全赛道 DRS、倒档齿比与 201 帧手掌贴合方向盘转向动画。
- **1:1 车库缩略图 + 导出官方 SDK 工程**：1024×1024 等比展厅缩略图防压扁，可一键导出解包工程目录进入官方 `AssettoCorsaEVOEditor.exe` 继续精修。

### ⚖️ 免责声明

- 本工具为开源转换辅助工具，**不包含任何游戏本体、SDK 或 Mod 版权资产**。
- 转换结果仅供个人学习研究与单机游玩，请尊重原 Mod 作者版权，勿未经授权二次分发转换后的车辆包。
