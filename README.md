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
  <a href="https://www.bilibili.com/video/BV1HcCmzFE8H/"><strong>Bilibili (Chinese demo · BV1HcCmzFE8H)</strong></a>
  &nbsp;|&nbsp;
  <a href="https://github.com/ArakiW/ac2evo-converter/releases"><strong>Download Portable EXE (v0.15.5)</strong></a>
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

## Overview

> ⚠️ **Note: Not perfect — for reference and easier porting.**
> Free, open-source personal tool under active development. Some cockpit gauge needles, track details, and edge-case car setups are still a work in progress; optional unpacked official SDK project export is built in so you can fine-tune cars and tracks directly in the official Assetto Corsa EVO SDK.

Convert unencrypted **Assetto Corsa (AC1)** cars **and tracks** (folder or `.zip`) into official **Assetto Corsa EVO 0.10.0** `.kspkg` packages, and tune, paint, clone, and manage your installed EVO mods inside the all-new **ac2evo Studio** desktop workbench.

### 📦 Prerequisites (Required)

Before running the converter, make sure you have installed via **Steam**:

1. **Assetto Corsa EVO** (`0.10.0+`)
2. **Assetto Corsa EVO SDK** (free in Steam: **Library → Tools** — required for reading official Protobuf schemas, 351 official tyres, 81 official FMOD sound banks, and packing official `.kspkg` archives)
3. **Assetto Corsa (AC1)** *(optional: for auto-scanning your local AC1 cars & tracks; you can also pick or drag-and-drop any unencrypted AC1 car/track folder, `.zip`, or ready `.kspkg`)*

> Only supports **unencrypted** AC1 car & track mods (automatically detects and skips CSP-encrypted `.kn5` files; never bypasses DRM).

### 🚀 Quick Start

#### Option 1: Portable Windows EXE (No Python Needed)

1. Download the latest `AC2EVO_Converter_v0.15.5_win64.zip` from **[Releases](https://github.com/ArakiW/ac2evo-converter/releases)**.
2. **Extract the full archive** to any folder (keep `AC2EVO_Converter.exe` next to its `_internal` folder).
3. Double-click `AC2EVO_Converter.exe` to launch **ac2evo Studio** — a **100% pure native Qt 6 + OpenGL 3.3 desktop application** (zero browser, zero Microsoft Edge, zero WebView2, zero local HTTP ports; pass `--legacy-tk` for classic Tkinter).
4. Drag-and-drop AC1 car/track **folders**, `.zip` archives, or ready `.kspkg` / `.json` mods directly onto the window, or pick from your scanned local AC1 library.
5. Packages are automatically installed to `%USERPROFILE%\Saved Games\ACE\mods\` (compatible with NTFS junctions to store mods on `D:` drive). Launch AC EVO and drive.

#### Option 2: Run from Source in a Virtual Environment (Recommended — Python 3.10+)

A virtual environment keeps this app's packages separate from your other Python projects.

**Easiest: use a launcher script.** Double-click `run_gui_from_source.bat`, or run `.\run_gui_from_source.ps1` in PowerShell. Each one creates `.venv` if it is missing, activates it, installs packages when `requirements.txt` has changed, and launches ac2evo Studio. You can also drop AC1 car or track folders onto the `.bat` file to open them.

**Manual setup:** run these commands in PowerShell from the repository root.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

**Manual launch** (activate the environment first in each new terminal):

```powershell
.\.venv\Scripts\Activate.ps1
python -m ac2evo studio
```

> **If PowerShell blocks scripts**, use `run_gui_from_source.bat`. For manual setup, skip activation and call the environment's Python directly: `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`, then `.\.venv\Scripts\python.exe -m ac2evo studio`. In Command Prompt, activate with `.venv\Scripts\activate.bat` instead.

CLI commands (with the virtual environment active):

```powershell
# Launch ac2evo Studio desktop workbench (or classic Tkinter GUI with --legacy-tk)
python -m ac2evo studio
python -m ac2evo gui --legacy-tk

# Environment check (Steam AC1 / AC EVO / official SDK / mods directory)
python -m ac2evo doctor

# Search locally installed AC1 cars & tracks
python -m ac2evo list-ac1 --filter ferrari
python -m ac2evo list-tracks --filter magione

# Batch convert AC1 cars (ports native AC1 FMOD 2.03 engine sound by default)
python -m ac2evo convert ks_pagani_huayra_bc acfl_f1_2024_redbull

# Convert an AC1 track (multi-layout support, colliders, AI splines & non-destructive track registry)
python -m ac2evo convert-track magione

# Force matching one of the 81 official AC EVO sound banks instead of native AC1 audio
python -m ac2evo convert ks_pagani_huayra_bc --audio-mode official

# Export unpacked official SDK workspace for manual fine-tuning
python -m ac2evo convert ks_pagani_huayra_bc --workspace

# Build standalone portable Windows EXE (requires pyinstaller)
python scripts/build_release_package.py
```

### ✨ Core Highlights (v0.15.5)

- **Base-Game-Only Schema Fallback (New in v0.15.5)**: Gracefully handles missing editor-only `CarTestData` / `ListCarsResponse` messages when falling back to retail `AssettoCorsaEVO.exe` (fixes `"Couldn't find message CarTestData"` for users who haven't installed the optional Steam AC EVO SDK yet).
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
