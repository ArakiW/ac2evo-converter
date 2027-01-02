# ac2evo Studio — Assetto Corsa (AC1) → Assetto Corsa EVO Converter & Workshop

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
  <a href="https://github.com/ArakiW/ac2evo-converter/releases"><strong>Download Portable EXE (v0.16.1)</strong></a>
</p>

<p align="center">
  <a href="#english">English</a> &nbsp;·&nbsp; <a href="#中文说明">中文说明</a>
</p>

<p align="center">
  <img src="docs/showroom_f1_kingpin_v0151.png" alt="ac2evo Studio v0.15.2 — 3D Inclined Kingpin & Articulated F1 Wishbone/Pull-Rod/Track-Rod Solver (Red Bull RB20)" width="49%">
  <img src="docs/showroom_popup_512tr_v0150.png" alt="ac2evo Studio — Live Pop-Up Headlights & Crystal-Clear Interior in OpenGL 3.3 Showroom (Ferrari 512 TR)" width="49%">
</p>
<p align="center">
  <img src="docs/showroom_steer_sync_v0150.png" alt="ac2evo Studio — Synchronized Steering Knuckle, Brembo Caliper, Brake Rotor & Wheel Spin (Pagani Huayra BC)" width="49%">
  <img src="docs/studio_dyno_v0140.png" alt="ac2evo Studio — Native Qt 6 Workshop Dyno & Tuning Lab" width="49%">
</p>

---

<a id="english"></a>

## English

> ⚠️ **Note: Not perfect — for reference and easier porting.**
> Free, open-source personal tool under active development. Some cockpit gauge needles, track details, and edge-case car setups are still a work in progress; optional unpacked official SDK project export is built in so you can fine-tune cars and tracks directly in the official Assetto Corsa EVO SDK.

Convert unencrypted **Assetto Corsa (AC1)** cars **and tracks** (folder or `.zip`) into official **Assetto Corsa EVO (`0.10.0–0.10.2+`)** `.kspkg` packages, and tune, paint, clone, and manage your installed EVO mods inside the bilingual (**English / 中文**) **ac2evo Studio** desktop workbench.

### 📦 Prerequisites (Required)

Before running the converter, make sure you have installed via **Steam**:

1. **Assetto Corsa EVO** (`0.10.0–0.10.2+`)
2. **Assetto Corsa EVO SDK** *(recommended — free in Steam: **Library → Tools** — provides full official Protobuf schemas, 351 official tyres, 81 official FMOD sound banks, and SDK workspace export; base-game-only fallback is also supported)*
3. **Assetto Corsa (AC1)** *(optional: for auto-scanning your local AC1 cars & tracks; you can also pick or drag-and-drop any unencrypted AC1 car/track folder, `.zip`, or ready `.kspkg`)*

> Only supports **unencrypted** AC1 car & track mods (automatically detects and skips CSP-encrypted `.kn5` files; never bypasses DRM).

### 🚀 Quick Start

#### Option 1: Portable Windows EXE (Recommended — No Python Needed)

1. Download the latest `AC2EVO_Converter_v0.16.1_win64.zip` from **[Releases](https://github.com/ArakiW/ac2evo-converter/releases)**.
2. **Extract the full archive** to any folder (keep `AC2EVO_Converter.exe` next to its `_internal` folder).
3. Double-click `AC2EVO_Converter.exe` to launch **ac2evo Studio** — a **100% pure native Qt 6 + OpenGL 3.3 desktop application** (zero browser, zero Microsoft Edge, zero WebView2, zero local HTTP ports; automatically detects your Windows OS language **English / 中文** with a live 1-click switcher in the top bar; pass `--legacy-tk` for classic Tkinter).
4. Drag-and-drop AC1 car/track **folders**, `.zip` archives, or ready `.kspkg` / `.json` mods directly onto the window, or pick from your scanned local AC1 library.
5. Packages are automatically installed to your Windows Saved Games folder `<Saved Games>\ACE\mods\` (automatically resolves redirected Saved Games locations and supports NTFS junctions to `D:` drive). Click **Launch AC EVO** (opens cleanly via Steam) and drive.

#### Option 2: Run from Source in a Virtual Environment (Python 3.10+)

**Easiest: use a launcher script.** Double-click `run_gui_from_source.bat`, or run `.\run_gui_from_source.ps1` in PowerShell. Each script creates `.venv` if missing, installs packages whenever `requirements.txt` changes, and launches **ac2evo Studio** (you can also drop AC1 car or track folders directly onto `run_gui_from_source.bat`).

**Manual setup** (PowerShell from repository root):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m ac2evo studio
```

> If PowerShell blocks script execution, use `run_gui_from_source.bat`, or call `.venv\Scripts\python.exe -m ac2evo studio` directly.

CLI commands:

```powershell
# Launch ac2evo Studio desktop workbench (auto-detects EN/ZH; override with --lang en | zh)
python -m ac2evo studio
python -m ac2evo studio --lang en
python -m ac2evo gui --legacy-tk

# Environment check (Steam AC1 / AC EVO / official SDK / Saved Games mods directory)
python -m ac2evo doctor

# Search locally installed AC1 cars & tracks
python -m ac2evo list-ac1 --filter ferrari
python -m ac2evo list-tracks --filter magione

# Batch convert AC1 cars (ports native AC1 FMOD 2.03 engine sound by default)
python -m ac2evo convert ks_pagani_huayra_bc acfl_f1_2024_redbull

# Convert an AC1 track (multi-layout support, colliders, AI splines & track registry)
python -m ac2evo convert-track magione

# Enable or restore the bit-for-bit reversible Track Registry Hook for AC EVO 0.10.2+
python -m ac2evo track-hook --enable
python -m ac2evo track-hook --restore

# Force matching one of the 81 official AC EVO sound banks instead of native AC1 audio
python -m ac2evo convert ks_pagani_huayra_bc --audio-mode official

# Export unpacked official SDK workspace for manual fine-tuning
python -m ac2evo convert ks_pagani_huayra_bc --workspace

# Build standalone portable Windows EXE (requires pyinstaller)
python scripts/build_release_package.py
```

### ✨ Core Highlights (v0.16.1)

- **Track Physics Colliders, `physics_only` Z-Fighting Fix & Full-Precision Track UVs (New in v0.16.1)**:
  - Fixed `_classify_track_mesh_surface()` to match AC1's `atoi()` leading-zero positive prefixes (`01ROAD`, `01PITS-VAL`, `02SAND`, `01WALL`, `001ROAD`, etc.) AND hyphenated `surfaces.ini` keys (`PITS-VAL`, `GRS-CUT-A`, `MONZA-ASPH`, `TARMAC-IMA`, `ASPH-SPA_BLACK_`, `PIT-SILV`, `ASPH-NURB`, `TRM-NRM`), fixing pit-exit / track-section falls into the void across stock & modded AC1 tracks.
  - Separated invisible AC1 physics meshes (`renderable=False` / `visible=False`) into official Kunos **`physics_only = True`** (`tags=["SMesh", "not_renderable", "collidable"]`, `editor/default.material`) chunks instead of rendering them on top of the visual asphalt — eliminating massive road texture flickering (Z-fighting).
  - Hidden AC1's invisible engine locator cubes (`AC_PIT_*`, `AC_START_*`, `AC_HOTLAP_START*`, `AC_TIME_*`, `AC_AUDIO_*`) and duplicate `AC_CREW_*_LODB*` meshes, deduplicated spawn empties, lifted coplanar road decals (`groove` / `skid` / `depth_mode=1`) by `+1.5 cm`, enabled `useFullPrecisionUvs=True` & infinite `lodOut` for track geometry, fixed `ksGrass` / `ksTree` foliage alpha & `txMask` fallback, and added automatic `(AC1)` registry disambiguation when a track shares a name with a vanilla AC EVO circuit (`Monza (AC1)`, `Imola (AC1)`, `Laguna Seca (AC1)`). Verified end-to-end across **14 tracks/layouts** with 100% 3D raycast collider coverage under pitboxes, grids, `fast_lane.ai`, and `pit_lane.ai`.
- **Full Bilingual UI (`English / 中文`) & Venv Launchers (v0.16.0)**: Automatically detects your Windows display language on first launch (English on non-Chinese Windows, Chinese on Chinese Windows) and provides a live 1-click **`EN / 中文`** topbar toggle saved to `%LOCALAPPDATA%\ac2evo\settings.json`. Incorporates English UI translations, Qt layout polish, and `run_gui_from_source.bat` / `.ps1` virtual-environment launchers contributed by [Jashen Low](https://github.com/jashenlow) (PR #1) alongside full Chinese support and bilingual portable release guides.
- **Mod Tracks Now Visible in AC EVO `0.10.2+` (New in v0.16.0)**: Reverse-engineered `AssettoCorsaEVO.exe` VFS mounting and fixed all three causes of invisible mod tracks: (1) sets `test_stage = Content_TestStage_LiveContent (10)` and emits the official 5-row `TrackContainersContentData` layout (`No Game Mode`, `Race`, `Time Attack`, `Hotlap`, `Hotstint`); (2) emits official `{track_slug}-{layout_slug}` UI trackmap & thumbnail slugs; and (3) adds an atomic, zero-payload-edit, bit-for-bit SHA-256 reversible **Track Registry Hook** in Station 2 (redirecting only the 3 `system\track*.table` footer paths in `content.kspkg` so `mods\ac2evo_tracks_registry.kspkg` is no longer shadowed, with 1-click **Restore Vanilla `content.kspkg`** and automatic restoration when all mod tracks are removed).
- **Steam Launch Permission Fix (New in v0.16.0)**: Launching Assetto Corsa EVO from the app now invokes `steam://rungameid/3058630` instead of spawning `AssettoCorsaEVO.exe` directly, resolving Steam's `"User has not permission to run this product"` error.
- **Stock AC1 Dashboard Displays Fixed (New in v0.16.0)**: Upgraded `discover_display_meshes()` with priority-ranked 3D `DISPLAY_DATA` node proximity matching, glass/multilayer/analog-dial guards, and an automatic synthetic planar Coherent UI `INT_DISPLAY` quad fallback when an AC1 LCD is merged into a monolithic cockpit mesh — bringing live cockpit telemetry to stock Kunos AC1 cars (Ferrari 458, LaFerrari, Aventador SV, SLS AMG, 911 GT3 RS, Lotus Exige 240, BMW M3 E92, GT-R, MX-5 ND, Abarth 500, etc.) without touching analog dials.
- **3rd-Party Mod Compatibility & Windows Saved Games Fix (New in v0.16.0)**: Resolves custom/redirected Windows Saved Games locations via `SHGetKnownFolderPath(FOLDERID_SavedGames)`, automatically synthesizes missing `<car_id>.json` metadata when dropping ready `.kspkg` car mods, adds multi-candidate `data.acd` decryption key fallback for renamed AC1 car folders, fixes dropped-package batch reporting, and clearly explains CSP-encrypted mod skips in the batch summary.
- **Base-Game-Only Schema Fallback (v0.15.5)**: Gracefully handles missing editor-only `CarTestData` / `ListCarsResponse` messages when falling back to retail `AssettoCorsaEVO.exe` (fixes `"Couldn't find message CarTestData"` for users who haven't installed the optional Steam AC EVO SDK yet).
- **Parent-First Wheel/Brake Corner Resolution & 3D Spatial Guard (v0.15.4)**: Fixes `_match_corner_token()` to prioritize authoritative AC1 parent dummies (`WHEEL_LF/RF/LR/RR`, `SUSP_*`, `HUB_*`, `DISC_*`) before cloned child mesh names (e.g., `WHEEL_LR/_wheel_lf__009` on Toyota Alphard/Trumpchi M8 or `WHEEL_RR/RIM_RR/RIM_LR_MESH1` on Kunos Mazda 787B), adds a 3D spatial centroid fallback against all 4 wheel hubs (fixing 35/484 real AC1 cars), and bounds AC1 Showroom wheel recentering to `<= 0.15 m` so wheels never drift or orbit out of their wheel arches.
- **Straight-Alpha Texture Pipeline, Full AC1 Showroom Rendering & Kunos-Spec Light Covers (v0.15.3)**:
  - **Straight-Alpha RGB Preservation**: Replaces Pillow premultiplied RGBA resizing with channel-independent straight-alpha resampling across every texture mipmap and Showroom decode path — fixing AC1 `ksPerPixelMultiMap` liveries & light textures whose alpha channel is a detail mask (`A=0`, such as Audi R8 LMS EVO2 GT3's BC7 Scherer Sport PHX livery) from turning pitch black.
  - **True-to-Game AC1 `.kn5` Showroom Preview**: Adds `data.acd` fallback for `lights.ini` & `blurred_objects.ini`, skips UI `preview.jpg`/`livery.png` when resolving skin texture overrides, composites `useDetail + txDetail` paint/leather baking, skips `ksBrokenGlass` damage overlays, aligns cambered wheels, and binds real `lights.ini` illumination directly on unconverted AC1 cars.
  - **Restored Headlight / Taillight Covers & Combined Lightbars**: Emits standalone Kunos-spec `VehicleGlass` (`baseMaterialPath=""`, `Reflectance=0.5`, preserving `txDiffuse` + `NormalMap`) for headlight/taillight lenses, fixes `BLEND_ALPHA_BLEND` Showroom rendering (`blend_pbr`) so tinted taillight lenses no longer block glowing bulbs (e.g. Skyline R34 round taillights), splits combined front+rear lightbars by Z-zone (Ferrari 499P rear LED blade), and promotes rear brake meshes on brake-only classic cars (Lamborghini Countach).
  - **Exact Suspension LookAt Orientation, Wheel-Hub Unbinding & Physics-to-Mesh Alignment**: Aligns every `DIR_SUSP_*` LookAt bone's world `+X` axis directly at its target (`dot == +1.000`, matching official AC EVO cars), adds `SUSP_ARM_UP_*` / `SUSP_ARM_LOW_*` wishbone LookAt bones (+ sponsor decals) and wider F1 pushrod/track-rod detection across all 10 ACFL F1 2024 teams & Countach `armL`/`armR`, guards non-circular calipers under `SUSP_*` from spinning (Shelby Cobra), extracts circular wheel-hub/backplate/upright components welded onto `CAR_BODY` (Ferrari 499P `Object-18`), and syncs `CarData` wheelbase, tracks, and `bodyMeshOffset.z` to `< 1.5 cm` of the 3D exterior mesh.
- **Full 3D Inclined Kingpin & Articulated Suspension Linkage Solver (v0.15.2)**: Upgrades front steering from a vertical pivot to a full **3D inclined Caster + KPI kingpin axis** (`HUB_LF`/`HUB_RF` local `+Y` matching official AC EVO `Giulia GTAm` / `RX-7 FD`), automatically separates and binds steering track rods / tie-rods (`SUSP_STEER_*` + `DIR_SUSP_STEER_*`) and diagonal pushrods / pull-rods (`SUSP_PUSHROD_*` + `DIR_SUSP_PUSHROD_*`) across all F1/open-wheel cars (all 10 ACFL F1 2024 teams, Ferrari 312T, Ford GT40, etc.), solves real-time 2-point axial linkage kinematics in the 3D Showroom with zero nosecone/upright gaps or clipping, and adapts the Showroom steering slider range dynamically to each car's real mechanical full lock (`±20°` F1, `±18°` 312T, `±30°–32°` GT/road).

- **Official Pop-Up Headlight Animations (`lights.ksanim` → `car_animations.lights`, New in v0.15.0)**: Converts AC1 `animations/lights.ksanim` (v1 & v2) directly into official AC EVO `<car>_ext_lights.animation` (`AnimationData`), preserves pop-up headlight bones on `exterior.mesh`, wires `ActorData.car.car_animations.lights`, and animates pop-up pods smoothly open/closed in the live 3D Showroom (verified on Ferrari 512 TR, Ferrari F40, Lamborghini Countach, Mazda RX-7, and Toyota AE86).
- **Synchronized Steering Axis, Calipers (`SUSP_*`), Brake Rotors (`DISC_*`) & Wheels (New in v0.15.0)**: Emits the full official 5-bone-per-corner suspension rig (`HUB_*` → `SUSP_*`, `DISC_*`, `WHEEL_*`, `TYRE_*`), auto-assigns/splits brake discs and calipers onto `DISC_*` & `SUSP_*` so calipers steer with the wheel without spinning while rotors steer & spin coaxially in both AC EVO in-game and the 3D Showroom.
- **Native / Custom EVO Mod Support + Hardware GPU BC7 Texture Streaming (New in v0.15.0)**: Reads `ActorData.car.base_meshes` custom rims & tyres (with attachment offsets), uploads BC1/BC3/BC4/BC5/BC7 directly via `glCompressedTexImage2D` with reused `.kspkg` handles (~12× faster texture streaming, 85 textures in ~1.1s), and fixes BC7 thumbnail/livery decoding in Mod Library & Livery Studio.
- **Precision Light Binding & Crystal-Clear Interior Rendering (New in v0.15.0)**: Exact leaf-first `lights.ini` matching with giant-chassis geometry guards, `COLOR=0,0,0` filtering, front/rear color sanity checks, non-crushed AO×leather interior baking with `diffuseMult` UV tiling, realistic mirror chrome, and physically balanced clear Fresnel windscreen glass.
- **100% Pure Native Qt 6 + OpenGL 3.3 Core Desktop App**: Completely browser-free, zero Microsoft Edge, zero WebView2, zero local HTTP ports. Built on open-source Qt 6 (`PySide6-Essentials`), antialiased `QPainter` Pit-Wall telemetry widgets, and native OS file/folder drag-and-drop.
- **Hardware-Accelerated OpenGL 3.3 Core 3D PBR Showroom (`4× MSAA`)**: Zero-copy in-memory GPU PBR renderer (GGX metallic-roughness + automotive clearcoat + procedural studio softbox reflections + Fresnel glass + ACES tonemapping). Preview both **installed AC EVO `.kspkg` mods** (instantly reflecting paint & custom livery edits) and **unconverted local AC1 `.kn5` cars** with 360° orbit + 6 camera presets, live wheel spin & front steering (`-32° ~ +32°`), live `VehicleLight` headlights/taillights toggle, hardware wireframe overlay, 3 studio lighting rigs, and interactive material highlighting chips.
- **Six Original Pit-Wall Telemetry Stations**: **Car Converter**, **Track Converter**, **Mod Library**, **3D Showroom**, **Workshop Dyno & Tuning**, and **Livery & PBR Material Studio**.
- **AC1 → AC EVO Track Converter (New in v0.12.0)**: Converts unencrypted AC1 tracks (single & multi-layout) into official AC EVO `.track`, `.scene`, spatial static mesh chunks, `surfaces.ini` physics colliders (`SurfaceDefinitionData`), starting grids, pitboxes, hotlap spawns, timing gates, `fast_lane.ai` / `pit_lane.ai` (`AISplineData`), SVG + texture trackmaps, optional SDK Editor workspace, and a **non-destructive** `ac2evo_tracks_registry.kspkg` overlay (never modifies Steam's original `content.kspkg`).
- **Workshop Tuning, Dyno Lab & Variant Cloning (New in v0.12.0)**: Inspect installed car `.kspkg` packages directly with a live dual-trace HP/Torque dyno chart (with dashed stock baseline comparison), tune power multiplier, redline RPM, turbo boost (including bolt-on turbo), drivetrain (`RWD`/`FWD`/`AWD`), final drive, mass, brakes, springs, camber, aero, swap across 351 official tyres and 81 official sound banks, **clone independent variants** side-by-side (Stock vs Tuned / Custom Livery), and restore automatic stock `.kspkg.bak` backups in one click.
- **Livery & PBR Material Studio (New in v0.12.0)**: Real-time optical PBR sphere preview for editing car paint tint, roughness, metalness, and clearcoat, plus drag-and-drop PNG/JPG/DDS livery texture replacement and optional showroom thumbnail refresh.
- **Mod Library Manager (New in v0.12.0)**: Decodes AC EVO's 64 KiB tiled `.texture` / `.texturemips` thumbnails directly from `.kspkg` packages, displays `NATIVE SFX` / `LIGHTS` / `LCD` / `TRACK` badges, and supports one-click enable/disable, backup restore, delete, and direct Game/SDK launch.
- **Wheel Rotation Axis Alignment & Zero Blur Ghosting**: Removes baked KN5 static camber tilt so wheels spin strictly around their true coaxial X-axis, recenters outer rim geometry in YZ with synchronized `HUB_*` bone compensation, and filters `blurred_objects.ini` blur meshes to eliminate double-wheel ghosting.
- **Full Native AC EVO Car Lighting Module**: Parses AC1 `lights.ini` into official `VehicleLight` materials with `FunctionMask1`/`FunctionMask2` textures, 3-stage `CarLightingSystemData` (DRL, low/high beam, brake, reverse, fog/rain/F1 pit-limiter blinkers, turn signals/hazards), and 3D physical emitters.
- **Native AC1 FMOD 2.03 Sound Bank Porting**: Decodes AC1 `sfx/*.bank` engine loops directly via AC EVO's own `fmod.dll`, pitch-matches and crossfades them into a compact 32 kHz PCM16 AC EVO FMOD 2.03 `.bank` bound to collision-free official event slots (with automatic fallback to 81 official sound banks).
- **Dashboard Gauges, Coherent UI Displays, 351 Shared Tyres & 201-Frame Driver IK**: Alpha-mask & emissive fixes for analog needles, multi-screen Coherent UI telemetry, 3D rim-fit guard, hybrid ERS/KERS & DRS, reverse-gear fixes, and analytical palm-on-rim steering animations.

### ⚖️ Disclaimer

- This repository contains only the open-source converter code — **no game files, SDK binaries, or copyrighted mod assets are included**.
- Converted packages are intended for personal study and offline single-player use. Please respect original mod authors' licenses and do not redistribute converted mods without permission.

---

<a id="中文说明"></a>

## 中文说明

> ⚠️ **提示：非完美，仅供参考和方便移植。**
> 个人原创开源工具，完全免费，持续更新。部分座舱仪表指针、赛道细节与特殊车型仍在完善中，支持导出官方 SDK 工程目录以便继续手工精修。

将未加密的 **Assetto Corsa (AC1)** 车辆与**赛道** Mod（目录或 `.zip`）一键转换为符合 **Assetto Corsa EVO (`0.10.0–0.10.2+`) 官方管线** 规范的 `.kspkg` 模组包，并在支持 **中英双语自动切换** 的原生 **ac2evo Studio** 桌面工坊内完成车辆调校、涂装材质编辑、独立变体克隆与全库管理。

📺 **演示视频**：[YouTube 英文版](https://youtu.be/mxaaX2TA7Po) ｜ [B 站中文版 BV1HcCmzFE8H](https://www.bilibili.com/video/BV1HcCmzFE8H/)

### 📦 使用前置（必看）

使用本转换器前，请确保本机已通过 Steam 安装：

1. **Assetto Corsa EVO**（适配 `0.10.0–0.10.2+`）
2. **Assetto Corsa EVO SDK**（推荐：在 Steam **「库 → 工具」** 中免费搜索安装，提供完整官方 Protobuf 协议、351 款官方轮胎、81 套官方声浪与 SDK 工程导出；未安装时也支持纯游戏本体自动回退）
3. **Assetto Corsa (AC1)**（可选：用于自动扫描本地 AC1 车辆与赛道库；也可直接手动选择或拖放任意未加密的 AC1 目录、`.zip` 或现成 `.kspkg`）

> 注意：仅支持**未加密**的 AC1 车辆与赛道 Mod（自动检测并跳过 CSP 加密 `.kn5`，不破解 DRM）。

### 🚀 快速开始

#### 方式一：下载绿色免安装 EXE（推荐，无需 Python）

1. 前往 **[Releases](https://github.com/ArakiW/ac2evo-converter/releases)** 下载最新 `AC2EVO_Converter_v0.16.1_win64.zip`。
2. **完整解压**到任意目录（保持 `AC2EVO_Converter.exe` 与同级 `_internal` 文件夹在一起）。
3. 双击 `AC2EVO_Converter.exe` 启动 **100% 纯原生 Qt 6 + OpenGL 3.3 桌面客户端** `ac2evo Studio`（零浏览器、零微软 Edge、零 WebView2、零本地端口；首次启动自动跟随 Windows 系统语言显示中文/英文，顶栏支持一键实时切换 **`EN / 中文`**；如需旧版 Tkinter 界面，可带 `--legacy-tk` 参数运行）。
4. 支持直接把 AC1 车辆/赛道**整个文件夹**、`.zip` 或成品 `.kspkg` / `.json` 拖进窗口安装或预选，也可在左侧本地库批量勾选一键转换。
5. 转换完成后自动写入 Windows「保存的游戏」目录 `<Saved Games>\ACE\mods\`（支持自定义重定向位置与 NTFS 目录联接迁移到 D 盘），点击「启动游戏」即可游玩。

#### 方式二：从源码一键启动（虚拟环境，Python 3.10+）

直接双击仓库根目录的 `run_gui_from_source.bat`（或在 PowerShell 运行 `.\run_gui_from_source.ps1`），脚本会自动创建 `.venv`、按 `requirements.txt` 安装依赖并启动 **ac2evo Studio**（也支持将 AC1 车辆/赛道目录直接拖到 `.bat` 图标上打开）。

手动命令行运行：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m ac2evo studio
```

常用命令行（CLI）：

```powershell
# 启动全新 ac2evo Studio 桌面工坊（支持 --lang zh / --lang en 指定界面语言）
python -m ac2evo studio
python -m ac2evo gui --legacy-tk

# 环境自检（自动识别 Steam AC1 / AC EVO / 官方 SDK / Saved Games mods 目录）
python -m ac2evo doctor

# 搜索本地已安装的 AC1 车辆与赛道
python -m ac2evo list-ac1 --filter ferrari
python -m ac2evo list-tracks --filter magione

# 一键批量转换并安装车辆（默认自动移植 AC1 原生引擎声浪）
python -m ac2evo convert ks_pagani_huayra_bc acfl_f1_2024_redbull

# 一键转换 AC1 赛道（多布局、物理碰撞体、AI 样条与赛道注册表）
python -m ac2evo convert-track magione

# 启用 / 一键还原 AC EVO 0.10.2+ 赛道注册表 Hook（可逐字节无损恢复原版 content.kspkg）
python -m ac2evo track-hook --enable
python -m ac2evo track-hook --restore

# 强制改为匹配 81 套官方 AC EVO 声浪
python -m ac2evo convert ks_pagani_huayra_bc --audio-mode official

# 导出未封包的官方 SDK 可编辑工程目录（便于进入官方 SDK 细调）
python -m ac2evo convert ks_pagani_huayra_bc --workspace

# 打包独立免安装 Windows EXE（需安装 pyinstaller）
python scripts/build_release_package.py
```

### ✨ 当前版本核心特性（v0.16.1）

- **赛道物理碰撞体、官方 `physics_only` 防闪烁与全精度 UV 修复（v0.16.1 新增）**：
  - 升级 `_classify_track_mesh_surface()`，完整支持 AC1 带前导 `0` 的正整数碰撞体前缀（`01ROAD`、`01PITS-VAL`、`02SAND`、`01WALL`、`001ROAD` 等）以及带连字符的 `surfaces.ini` 表面键名（`PITS-VAL`、`GRS-CUT-A`、`MONZA-ASPH`、`TARMAC-IMA`、`ASPH-SPA_BLACK_`、`PIT-SILV`、`ASPH-NURB`、`TRM-NRM`），彻底修复 Vallelunga 等赛道开出维修区掉进虚空问题。
  - 将 AC1 中标记为不可见的高精物理路面网格（`renderable=False` / `visible=False`）独立打包为官方规范的 **`physics_only = True`** 仅物理分块（`tags=["SMesh", "not_renderable", "collidable"]`、`editor/default.material`），彻底消除物理路面与视觉沥青重面导致的剧烈贴图闪烁（Z-fighting）。
  - 自动隐藏 AC1 不可见定位方块（`AC_PIT_*`、`AC_START_*`、`AC_HOTLAP_START*`、`AC_TIME_*`、`AC_AUDIO_*`）与重叠 `AC_CREW_*_LODB*`、出生点去重、同平面胎痕（`groove`/`skid`/`depth_mode=1`）自动抬升 `+1.5 cm` 防重面、启用赛道 `useFullPrecisionUvs=True` 与无限 `lodOut` 视距、修复 `ksGrass`/`ksTree` 双面与 `txMask` 防误用，并为与 AC EVO 原版重名的赛道自动消歧（如 `Monza (AC1)`、`Imola (AC1)`、`Laguna Seca (AC1)`）。已通过 14 条赛道/布局端到端转换与 100% 3D 射线碰撞覆盖校验。
- **完整中英双语界面（`中文 / English`）与源码 venv 一键启动（v0.16.0）**：首次启动自动检测 Windows 显示语言（中文系统默认中文、海外系统默认英文），顶栏提供一键实时切换 **`EN / 中文`** 并持久化保存到 `%LOCALAPPDATA%\ac2evo\settings.json`。完整吸纳社区 PR #1（[Jashen Low](https://github.com/jashenlow)）的英文 UI 翻译、Qt 缩窄窗口排版修复与 `run_gui_from_source.bat` / `.ps1` 虚拟环境启动脚本，同时保留 100% 完整中文界面与双语绿色版说明。
- **彻底修复 AC EVO `0.10.2+` Mod 赛道不显示（v0.16.0 新增）**：逆向定位 `AssettoCorsaEVO.exe` VFS 挂载顺序并同步修复三大根因：（1）补齐 `TrackContainersContentData` 必需的 `test_stage = Content_TestStage_LiveContent (10)` 与官方 5 行游戏模式记录（`No Game Mode` / `Race` / `Time Attack` / `Hotlap` / `Hotstint`）；（2）同步输出官方 `{track_slug}-{layout_slug}` 赛道缩略图与小地图命名；（3）在赛道工位新增原子化、零数据修改、可逐字节 SHA-256 无损还原的 3 条目 **Track Registry Hook**（仅在 `content.kspkg` 索引尾将内置 `system\track*.table` 重定向，避免覆盖 `mods\ac2evo_tracks_registry.kspkg`，支持一键「恢复原版 `content.kspkg`」，且当自定义赛道全部移除时自动恢复原版）。
- **修复软件内启动 AC EVO 报 Steam 权限错误（v0.16.0 新增）**：点击「启动游戏」改为通过 `steam://rungameid/3058630` 拉起游戏，彻底解决直接启动 `.exe` 触发的 `"User has not permission to run this product"` 报错。
- **修复 AC1 原厂车座舱数显不亮（v0.16.0 新增）**：升级 `discover_display_meshes()` 为基于 `DISPLAY_DATA` 3D 空间坐标的优先级邻近匹配，拦截玻璃、多层材质与机械表盘误绑，并在原车 LCD 被合并进大仪表台网格时自动在 `DISPLAY_DATA` 生成贴合平面的合成 Coherent UI `INT_DISPLAY` 屏幕（实测覆盖 Ferrari 458、LaFerrari、Aventador SV、SLS AMG、911 GT3 RS、Lotus Exige 240、BMW M3 E92、GT-R、MX-5 ND、Abarth 500 等原厂车）。
- **第三方 Mod 兼容性与 Windows Saved Games 路径修复（v0.16.0 新增）**：通过 Windows API `SHGetKnownFolderPath(FOLDERID_SavedGames)` 正确定位迁移后的「保存的游戏」目录；拖入缺失 `.json` 的成品 `.kspkg` 自动合成 `ListCarsResponse` 注册清单；为改名后的 AC1 车辆文件夹增加多候选 `data.acd` 密钥回退解密；修复拖放安装日志显示 bug，并在批量结果中清晰告知 CSP 加密 Mod 的跳过原因。
- **纯游戏本体免 SDK 容错兼容（v0.15.5）**：当未安装 Steam 官方 AC EVO SDK、回退读取 `AssettoCorsaEVO.exe` 协议时，自动兼容缺失的编辑器专用 `CarTestData` / `ListCarsResponse` 消息（彻底修复 `"Couldn't find message CarTestData"` 报错，仅安装游戏本体也能直接转换）。
- **轮位/刹车盘片父节点优先识别 + 3D 空间轮心防呆校验（v0.15.4）**：修复 `_match_corner_token()` 在原作者复制轮毂/卡钳子节点命名冲突时（例如丰田埃尔法/传祺 M8 的 `WHEEL_LR/_wheel_lf__009`、Kunos 官方 787B 的 `WHEEL_RR/RIM_RR/RIM_LR_MESH1`）误把四轮合并到 `WHEEL_LF` 导致轮子公转飞出轮拱的问题；新增基于四轮 3D 质心的空间自动纠偏（一次性修复本地实测 484 辆 AC1 车中的 35 辆问题车），并为 AC1 展厅轮心归零补齐外圈采样与 `<= 0.15 m` 安全上限。
- **AC1 展厅正确渲染、车灯壳恢复与悬挂/轮毂/刹车盘片精准对齐（v0.15.3）**：
  - **无预乘 Straight-Alpha 贴图管线**：修复 Pillow 缩放 RGBA 时自动用 `Alpha=0` 预乘抹黑 RGB 的问题（彻底修复奥迪 R8 LMS EVO2 GT3 等 BC7 涂装与车灯贴图变黑）。
  - **AC1 原车展厅渲染全面修复**：补齐 `data.acd` 回退读取 `lights.ini` / `blurred_objects.ini`、过滤皮肤目录 `preview.jpg`/`livery.png` 避免误盖、完整烘焙 `useDetail + txDetail` 车漆与真皮内饰、剔除 `ksBrokenGlass` 碎玻璃叠层、对齐倾角轮毂并绑定真实 `lights.ini` 车灯发光（Pagani、R34、R8、512TR、Countach 在 AC1 与 EVO 展厅中呈现 1:1 一致画质）。
  - **车灯壳与前后灯组完整恢复**：为透明/彩色/纹路车灯罩生成独立 Kunos 规范 `VehicleGlass`（`baseMaterialPath=""`、`Reflectance=0.5` 并保留 `txDiffuse` + `NormalMap`），新增 `blend_pbr` 着色修复透明灯壳遮挡尾灯（如 R34 四圆尾灯），支持前后合并灯带按 Z 轴自动切分（法拉利 499P 尾部贯穿式 LED 灯带）与纯刹车灯车型尾灯自动提升（兰博基尼 Countach）。
  - **悬挂 LookAt 骨骼轴向、轮内焊死件剥离与物理-网格零误差同步**：全部 `DIR_SUSP_*` 骨骼局部 `+X` 轴 100% 指向目标（`dot == +1.000`，与 Kunos 官方车一致），新增前上下叉臂 `SUSP_ARM_UP_*` / `SUSP_ARM_LOW_*` 骨骼并覆盖全部 10 支 ACFL F1 2024 车队与 Countach 转向拉杆；拦截 `SUSP_*` 下共享 `ksBrakeDisc` 的非圆形卡钳防自转（Shelby Cobra），自动剥离焊死在 `CAR_BODY` 内的轮内轮毂板/防尘罩/立柱支架（法拉利 499P `Object-18`），并将 `CarData` 轴距、轮距与 `bodyMeshOffset.z` 与 3D 网格同步至误差 `< 1.5 cm`。
- **真实 3D 倾斜主销轴 + 悬挂连杆实时运动学求解（v0.15.2）**：将前轮转向升级为包含真实主销后倾角（Caster）与内倾角（KPI）的 **3D 倾斜主销轴**（`HUB_LF`/`HUB_RF` 局部 `+Y` 轴完全对齐官方 `Giulia GTAm` / `RX-7 FD`），自动拆离并绑定前转向拉杆（`SUSP_STEER_*` + `DIR_SUSP_STEER_*`）与推杆/拉杆（`SUSP_PUSHROD_*` + `DIR_SUSP_PUSHROD_*`，完整覆盖全 10 支 ACFL F1 2024 车队、法拉利 312T、福特 GT40 等车型）；3D 展厅内置 60 FPS 两点纯轴向连杆实时求解，保证满舵时车鼻端与立柱端零缝隙、零穿模，并按每辆车真实机械满舵角自动匹配转向滑块范围（F1 `±20°`、312T `±18°`、房车/跑车 `±30°–32°`）。

- **官方跳灯动画全链路支持（v0.15.0 新增）**：自动解析 AC1 `animations/lights.ksanim`（v1/v2），转换为官方标准 AC EVO `<car>_ext_lights.animation` 并绑定 `ActorData.car.car_animations.lights` 与 `exterior.mesh` 跳灯骨骼，同时在 3D 展厅切换「车灯 / 跳灯开关」时实时平滑开合（已实测法拉利 512 TR、F40、兰博基尼 Countach、马自达 RX-7、丰田 AE86）。
- **转向轴 / 刹车卡钳（`SUSP_*`）/ 刹车盘（`DISC_*`）/ 轮毂轮胎 100% 同步联动（v0.15.0 修复）**：补齐官方 5 骨骼单轮结构（`HUB_*` → `SUSP_*`、`DISC_*`、`WHEEL_*`、`TYRE_*`），并自动将卡钳绑定到 `SUSP_*`、刹车盘绑定到 `DISC_*`，彻底解决游戏内与 3D 展厅中转向时卡钳/刹车盘与轮胎轮毂脱节及轮毂不转的问题。
- **第三方/自制原生 AC EVO Mod 兼容 + GPU 硬件 BC7 贴图直传（v0.15.0 新增）**：完整读取 `ActorData.car.base_meshes` 自定义轮毂与轮胎路径及偏移，支持 OpenGL 硬件 `glCompressedTexImage2D` 直传 BC1/BC3/BC4/BC5/BC7（85 张贴图解码提速 ~12 倍至 1.1 秒），并同步打通 Mod 车库缩略图与涂装室 BC7 解码。
- **精准车灯防误绑与清晰内饰渲染（v0.15.0 修复）**：重构 `lights.ini` 精确叶节点匹配与大车身防误绑保护、过滤 `COLOR=0,0,0` 与前后灯色校验（彻底修复 499P 整车泛白与 512TR 红头灯），优化内饰 AO×皮革烘焙、`diffuseMult` UV 平铺、后视镜镀铬与通透菲涅尔前挡玻璃着色。
- **100% 纯原生 Qt 6 + OpenGL 3.3 桌面客户端**：彻底移除任何网页、微软 Edge、WebView2 与本地 HTTP 端口依赖，基于开源 Qt 6 (`PySide6`) 与原生 `QPainter` 矢量控件打造，原生支持直接拖放文件夹 / `.zip` / `.kspkg` / `.json`。
- **硬件加速 OpenGL 3.3 Core 实时 3D PBR 展厅（4× MSAA）**：零拷贝直读内存网格，支持 GGX 金属粗糙度 + 汽车清漆层 + 棚拍柔光灯带反射 + 菲涅尔透明车窗 + ACES 色调映射；同时支持实时预览 **已安装 AC EVO `.kspkg` 模组**（涂装修改立即可见）与 **本地未转换 AC1 `.kn5` 原车**；内置 360° 自由视角与 6 档预设机位、转台自转、轮毂旋转与前轮转向（`-32° ~ +32°`）、真实 `VehicleLight` 车灯开关、硬件拓扑线框叠加、3 套棚拍光照与材质高亮检查。
- **六大原创 Pit-Wall 赛道遥测工位**：**车辆转换**、**赛道转换**、**Mod 车库**、**3D 展厅**、**动力工坊**、**涂装材质**。
- **AC1 → AC EVO 赛道转换器（v0.12.0 新增）**：支持单/多布局 AC1 赛道与实时 `fast_lane.ai` 矢量地图预览，自动转换空间分块静态网格、`surfaces.ini` 路面物理碰撞体（`SurfaceDefinitionData`）、发车格/维修区/计时门、`AISplineData`、SVG + 贴图赛道图与可选官方 SDK 工程目录，并生成**非破坏性** `ac2evo_tracks_registry.kspkg` 注册表覆盖包（绝不修改 Steam 原版 `content.kspkg`）。
- **动力与底盘工坊 + 独立变体克隆（v0.12.0 新增）**：直接读取已安装车辆 `.kspkg`，实时渲染双曲线马力机（琥珀马力 + 冰青扭矩 + 原厂虚线基准），支持动力倍率、断油红线、涡轮增压（支持外挂增压）、驱动形式（RWD/FWD/AWD）、主减速比、整备质量、刹车、弹簧、倾角、空力、351 套官方轮胎与 81 套官方声浪更换；支持**无损克隆独立变体**（原厂与改装版并存）及修改前自动创建 `.kspkg.bak` 一键还原。
- **涂装与 PBR 材质实验室（v0.12.0 新增）**：内置实时光学 PBR 材质球，自由调节车漆色调、粗糙度、金属度、清漆层，支持直接拖入 PNG/JPG/DDS 替换车身涂装并同步刷新展厅缩略图。
- **Mod 车库管理器（v0.12.0 新增）**：原生解码 AC EVO 64 KiB 分块 `.texture` / `.texturemips` 缩略图，展示 `NATIVE SFX` / `LIGHTS` / `LCD` / `TRACK` 状态徽标，支持一键启用/停用、恢复备份、删除以及快速打开游戏或官方 SDK。
- **轮胎旋转轴 3D 对齐与零重影**：自动消除 AC1 KN5 轮毂自带的静态倾角歪斜，外圈轮缘 YZ 质心同轴归零并同步补偿 `HUB_*` 骨骼；自动解析 `blurred_objects.ini` 彻底消除高速残影双轮重影问题。
- **完整官方车灯模块**：自动解析 AC1 `lights.ini`，生成官方 `VehicleLight` 材质与 `FunctionMask1`/`FunctionMask2` 分通道贴图、3 档 `CarLightingSystemData`（日行/近光/远光/刹车/倒车/转向双闪/雾灯与 F1 Pit 限速闪烁雨灯）及 3D 物理光源。
- **AC1 原生 FMOD 2.03 声浪自动移植**：调用本机 AC EVO 自带 `fmod.dll` 直接解码 AC1 `sfx/*.bank` 引擎声浪循环，按转速精准重采样并编译为符合 AC EVO FMOD 2.03 规范的原生 `.bank`（原车无声浪时自动回退至 81 套官方声浪）。
- **机械仪表指针、Coherent UI 数显、351 款官方轮胎与 201 帧车手双手 IK**：透明通道与自发光修复表盘指针、多屏座舱实时遥测、3D 轮毂防脱节保护、混动 ERS/DRS 与倒档修复。

### ⚖️ 免责声明

- 本工具为开源转换辅助工具，**不包含任何游戏本体、SDK 或 Mod 版权资产**。
- 转换结果仅供个人学习研究与单机游玩，请尊重原 Mod 作者版权，勿未经授权二次分发转换后的车辆与赛道包。
