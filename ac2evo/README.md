# ac2evo — Assetto Corsa → Assetto Corsa EVO One-Click Mod Converter (Official Pipeline)

Converts unencrypted **Assetto Corsa (AC1)** car mods (folder or `.zip`) into `.kspkg` + `.json` mod packages that **100% follow the official Assetto Corsa EVO SDK specification**, and installs them directly to `Saved Games\ACE\mods\` so they are ready to drive in game. It can also export a complete unpacked official SDK project folder for fine-tuning in `AssettoCorsaEVOEditor.exe`.

## Quick Start (One-Click GUI)

First install the app in a virtual environment (recommended) by following the [setup steps in the main README](../README.md#-quick-start). Then double-click [`run_ac2evo.bat`](../run_ac2evo.bat) in the repository root, or activate the environment and run:

```powershell
python -m ac2evo
```

1. Search the local AC1 car list on the left and click a car (or click **Folder...** / **ZIP...**).
2. (Optional) Choose a skin, override the sound with an official bank, adjust the texture size limit, or tick **Also export editable SDK project**.
3. Click **Convert & Install to Assetto Corsa EVO**, wait a few seconds for it to finish, then launch AC EVO.

## Command Line (CLI) Usage

```powershell
# Environment check (auto-detects Steam AC1 / AC EVO / official SDK / mods directory)
python -m ac2evo doctor

# Search locally installed AC1 cars
python -m ac2evo list-ac1 --filter ferrari

# Convert and install to Saved Games\ACE\mods\ (accepts car name / folder path / .zip)
python -m ac2evo convert a3dr_ferrari_512tr_s1

# Batch convert multiple cars
python -m ac2evo convert a3dr_ferrari_512tr_s1 amy_honda_ek9_turbo abarth500

# Choose a skin + 2048 textures + also export an editable official SDK project folder
python -m ac2evo convert a3dr_ferrari_512tr_s1 --skin Giallo_Modena --max-tex 2048 --workspace

# List mods installed in AC EVO
python -m ac2evo list-mods

# Launch the official AC EVO SDK editor
python -m ac2evo open-sdk
```

## What Gets Converted

- **Official packaging and schemas**: Extracts the official Protobuf schemas directly from the locally installed `AssettoCorsaEVOEditor.exe` and generates `.moddedcarcontent`, `.actor`, `.scene`, `.carfinalstate`, `.mechanicalcarpreset`, `.visualcarpreset`, `.cardesign`, `.design`, `.compatiblerim`, `.rimmesh`, `.compatibletyres`, and the companion `.json` (`CarItem`) to the official specification. Everything is packed into a `.kspkg` using the official 64 MiB sorted hash table + 1 MiB alignment + raw `.texturemips` layout.
- **3D geometry, coaxial wheels, and bones**: Automatically separates the exterior (`<car>_exterior.mesh`), the interior and steering wheel bone (`<car>_interior.mesh` + `STEER_BASE`), four coaxially aligned wheels (removing KN5 static camber and `blurred_objects.ini` ghosting), and the collider (`<car>_collider.mesh`), and generates a 201-frame analytical IK animation of the driver's hands steering.
- **Full lighting system and material textures**: Parses `lights.ini` to generate official `VehicleLight` materials, `FunctionMask1`/`FunctionMask2` textures, `CarLightingSystemData` multi-stage light logic, and 3D physical light sources. Automatically maps `UberVehicleMaterial` / `UberVehicleInteriorMaterial` / `VehicleGlass` / `MIRROR.material` / `INT_DISPLAY.material` (Coherent UI telemetry displays). DDS data passes losslessly into 64 KB tiled `.texturemips`, preserving alpha channels and gauge emissives.
- **Native AC1 FMOD sound and physics assets**: Decodes AC1 `sfx/*.bank` through AC EVO's own `fmod.dll`, then resamples and compiles it into a native engine sound `.bank` that follows the FMOD 2.03 specification (falling back to 81 official sound banks). Converts `CarData.car`, torque / turbo / hybrid ERS / DRS / gearbox / suspension / aero, and AI curves, and matches 351 official shared tyres.

## Notes

- Only **unencrypted** AC1 car mods are supported (CSP-encrypted `.kn5` files are detected and skipped automatically; DRM is never bypassed).
- Converted results are intended for personal use only. Please respect the original mod authors' copyright and do not redistribute without permission.
