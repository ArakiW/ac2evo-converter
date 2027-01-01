# ac2evo Studio — AC1 → Assetto Corsa EVO Converter & Workshop

Convert unencrypted **Assetto Corsa (AC1)** car & track mods (folder or `.zip`) into official **Assetto Corsa EVO (`0.10.0–0.10.2+`)** `.kspkg` + `.json` packages, installed directly to your Windows Saved Games `ACE\mods\` directory, with optional unpacked official SDK workspace export.

将未加密的 **Assetto Corsa (AC1)** 车辆与赛道 Mod（目录或 `.zip`）一键转换为符合 **Assetto Corsa EVO (`0.10.0–0.10.2+`) 官方规范** 的 `.kspkg` + `.json` 模组包，自动安装到 Windows「保存的游戏」`ACE\mods\` 目录，并支持导出官方 SDK 可编辑工程目录。

## Quick Start / 快速开始

- **Portable EXE / 绿色免安装版**: Double-click `AC2EVO_Converter.exe` (auto-detects system language `English / 中文`, live 1-click switcher in top bar).
- **From Source (Windows venv) / 源码一键启动**: Double-click [`run_gui_from_source.bat`](../run_gui_from_source.bat) or [`run_ac2evo.bat`](../run_ac2evo.bat), or run:

```powershell
python -m ac2evo studio          # Auto-detect language (or --lang en / --lang zh)
python -m ac2evo gui --legacy-tk # Classic Tkinter GUI
```

## CLI Commands / 命令行用法

```powershell
# Environment check (Steam AC1 / AC EVO / official SDK / Saved Games mods dir)
python -m ac2evo doctor

# List local AC1 cars or tracks
python -m ac2evo list-ac1 --filter ferrari
python -m ac2evo list-tracks --filter magione

# Convert & install AC1 cars (folder, ID, or .zip)
python -m ac2evo convert a3dr_ferrari_512tr_s1
python -m ac2evo convert a3dr_ferrari_512tr_s1 --skin Giallo_Modena --max-tex 2048 --workspace

# Convert & install AC1 tracks (multi-layout + colliders + AI splines + track registry)
python -m ac2evo convert-track magione

# Reversible Track Registry Hook (lets AC EVO 0.10.2+ read mods\ac2evo_tracks_registry.kspkg)
python -m ac2evo track-hook --enable
python -m ac2evo track-hook --restore

# List installed AC EVO mods / open official SDK editor
python -m ac2evo list-mods
python -m ac2evo open-sdk
```

## Notes / 注意事项

- Only supports **unencrypted** AC1 car & track mods (CSP-encrypted `.kn5` files are detected and skipped automatically; never bypasses DRM).
- Not perfect — for reference and easier porting. Please respect original mod authors' copyrights and do not redistribute converted mods without permission.
