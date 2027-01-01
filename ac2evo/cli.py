"""Command-line interface for ac2evo (AC1 -> AC EVO official-pipeline one-click mod converter)."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from .ac1_reader import EncryptedModError
from .car_assembler import ConvertOptions, convert_ac1_car_to_evo
from .i18n import set_lang
from .sdk_bridge import AceEnvironment, OfficialAssetCatalog, detect_environment, launch_sdk_editor
from .track_converter import (
    TrackConvertOptions,
    convert_ac1_track_to_evo,
    disable_track_registry_hook,
    enable_track_registry_hook,
    is_track_registry_hook_active,
    list_ac1_tracks,
    sync_track_registry_kspkg,
)


def _resolve_car_source(arg: str, env: AceEnvironment) -> Path:
    p = Path(arg)
    if p.exists():
        return p
    if env.ac1_cars_dir and (env.ac1_cars_dir / arg).is_dir():
        return env.ac1_cars_dir / arg
    raise FileNotFoundError(
        f"AC1 car not found: {arg!r} (checked direct path and {env.ac1_cars_dir})"
    )


def cmd_doctor(args: argparse.Namespace) -> int:
    env = detect_environment()
    print("=== ac2evo Environment Check ===")
    print(f"  Steam libraries : {[str(p) for p in env.steam_libraries]}")
    print(f"  Assetto Corsa 1 : {env.ac1_dir or 'NOT FOUND'}")
    if env.ac1_cars_dir:
        cnt = sum(1 for d in env.ac1_cars_dir.iterdir() if d.is_dir())
        print(f"    -> AC1 cars   : {cnt} installed")
    print(f"  AC EVO Game     : {env.evo_dir or 'NOT FOUND'}")
    print(f"  AC EVO SDK      : {env.sdk_dir or 'NOT FOUND'}")
    print(f"  ACE Mods Folder : {env.mods_dir} (exists={env.mods_dir.is_dir()})")
    if env.sdk_editor_exe or env.evo_game_exe:
        from .proto_loader import get_descriptor_pool

        pool = get_descriptor_pool(env.sdk_editor_exe or env.evo_game_exe)
        cat = OfficialAssetCatalog(env)
        print(f"  Official Protos : OK (ModdedCarContentData={pool.FindMessageTypeByName('ModdedCarContentData').name})")
        print(f"  Official Tyres  : {len(cat.tyres)} shared .tyre entries")
        print(f"  Official SFX    : {len(cat.audio_presets)} engine .bank presets")
    return 0


def cmd_list_ac1(args: argparse.Namespace) -> int:
    env = detect_environment()
    if not env.ac1_cars_dir:
        print("Error: Steam Assetto Corsa 1 installation not found.", file=sys.stderr)
        return 1
    flt = (args.filter or "").lower()
    cars = sorted(d.name for d in env.ac1_cars_dir.iterdir() if d.is_dir())
    if flt:
        cars = [c for c in cars if flt in c.lower()]
    for c in cars:
        print(c)
    print(f"\nTotal: {len(cars)} car(s)")
    return 0


def cmd_list_mods(args: argparse.Namespace) -> int:
    env = detect_environment()
    if not env.mods_dir.is_dir():
        print(f"Mods folder does not exist yet: {env.mods_dir}")
        return 0
    pkgs = sorted(env.mods_dir.glob("*.kspkg"))
    if not pkgs:
        print(f"No .kspkg mods installed in {env.mods_dir}")
        return 0
    for p in pkgs:
        mb = p.stat().st_size / (1024 * 1024)
        has_json = p.with_suffix(".json").is_file()
        print(f"  {p.name:42s}  {mb:6.1f} MB  json={'OK' if has_json else 'missing'}")
    return 0


def cmd_convert(args: argparse.Namespace) -> int:
    env = detect_environment()
    catalog = OfficialAssetCatalog(env)
    sources: List[str] = args.sources
    failures = 0

    for idx, raw_src in enumerate(sources, 1):
        print(f"\n=== [{idx}/{len(sources)}] Converting {raw_src} ===")
        try:
            src_path = _resolve_car_source(raw_src, env)
            opts = ConvertOptions(
                skin_name=args.skin,
                audio_mode=args.audio_mode,
                audio_override_car_id=args.audio,
                tyre_mesh_mode=args.tyre_mesh,
                max_texture_size=args.max_tex,
                max_lods=args.max_lods,
                install_to_mods=(args.output is None),
                output_dir=Path(args.output) if args.output else None,
                export_sdk_workspace=args.workspace,
                workspace_dir=Path(args.workspace_dir) if args.workspace_dir else None,
                custom_car_id=args.car_id if len(sources) == 1 else None,
            )
            res = convert_ac1_car_to_evo(
                src_path,
                options=opts,
                env=env,
                catalog=catalog,
                progress_cb=lambda p, m: print(f"  [{p:3d}%] {m}"),
            )
            print(f"  SUCCESS : {res.display_name} ({res.brand}, {res.year})")
            print(f"  Package : {res.kspkg_path} ({res.kspkg_size_mb} MB, {res.total_files_packed} entries)")
            print(f"  JSON    : {res.json_path}")
            if res.workspace_path:
                print(f"  SDK Dir : {res.workspace_path}")
            print(
                f"  Stats   : {res.traction_type} | {res.power_hp} HP | {res.mass_kg} kg | "
                f"Ext {res.exterior_tris:,} tris | Int {res.interior_tris:,} tris | "
                f"{res.materials_count} mats | {res.textures_count} tex"
            )
            print(f"  Matched : Tyres {res.front_tyre} / {res.rear_tyre} | Audio: {res.audio_bank}")
            if res.warnings:
                print("  Warnings:")
                for w in res.warnings:
                    print(f"    - {w}")
        except EncryptedModError as e:
            failures += 1
            print(f"  SKIPPED (Encrypted AC1 Mod): {e}", file=sys.stderr)
        except Exception as e:
            failures += 1
            print(f"  FAILED: {type(e).__name__}: {e}", file=sys.stderr)

    return 1 if failures else 0


def cmd_list_tracks(args: argparse.Namespace) -> int:
    env = detect_environment()
    tracks = list_ac1_tracks(env.ac1_dir)
    flt = (args.filter or "").lower()
    if flt:
        tracks = [t for t in tracks if flt in t.track_id.lower() or flt in t.display_name.lower()]
    for t in tracks:
        print(f"  {t.track_id:34s}  {t.display_name:30s}  {t.length_m:5d}m  layouts={len(t.layouts)}")
    print(f"\nTotal: {len(tracks)} track(s)")
    return 0


def cmd_convert_track(args: argparse.Namespace) -> int:
    env = detect_environment()
    failures = 0
    for idx, raw_src in enumerate(args.sources, 1):
        print(f"\n=== [{idx}/{len(args.sources)}] Converting AC1 track {raw_src} ===")
        try:
            p = Path(raw_src)
            if not p.exists() and env.ac1_dir:
                cand = env.ac1_dir / "content" / "tracks" / raw_src
                if cand.is_dir():
                    p = cand
            if not p.exists():
                raise FileNotFoundError(f"AC1 track not found: {raw_src!r}")
            opts = TrackConvertOptions(
                layout_id=args.layout,
                max_texture_size=args.max_tex,
                spatial_cell_m=args.cell_size,
                install_to_mods=(args.output is None),
                output_dir=Path(args.output) if args.output else None,
                export_sdk_workspace=args.workspace,
                update_track_registry=not args.no_registry,
            )
            res = convert_ac1_track_to_evo(p, options=opts, env=env, progress_cb=lambda pct, msg: print(f"  [{pct:3d}%] {msg}"))
            print(f"  SUCCESS : {res.display_name} ({res.country}, {res.length_m}m)")
            print(f"  Package : {res.kspkg_path} ({res.kspkg_size_mb} MB, {res.total_files_packed} entries)")
            print(f"  Geometry: {res.total_tris:,} tris | {res.mesh_chunks} chunks ({res.collider_chunks} colliders) | {res.materials_count} mats | {res.textures_count} tex")
            print(f"  Spawns  : {res.grid_slots} grid | {res.pitboxes} pitboxes | {res.spline_points} AI spline pts")
            if res.registry_kspkg_path:
                print(f"  Registry: {res.registry_kspkg_path}")
        except Exception as exc:
            failures += 1
            print(f"  FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 1 if failures else 0


def cmd_track_hook(args: argparse.Namespace) -> int:
    env = detect_environment()
    if args.restore:
        ok, msg = disable_track_registry_hook(env)
        print(f"Track hook restore: ok={ok} ({msg})")
        return 0 if ok else 1
    if args.enable:
        sync_track_registry_kspkg(env.mods_dir, env, auto_hook=True)
        active = is_track_registry_hook_active(env)
        print(f"Track hook enabled: active={active}")
        return 0 if active else 1
    active = is_track_registry_hook_active(env)
    print(f"Track registry hook active: {active} (content.kspkg={env.evo_content_kspkg})")
    return 0


def cmd_open_sdk(args: argparse.Namespace) -> int:
    env = detect_environment()
    if launch_sdk_editor(env):
        print(f"Launched {env.sdk_editor_exe}")
        return 0
    print("Error: Assetto Corsa EVO SDK Editor not found.", file=sys.stderr)
    return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ac2evo",
        description="One-click Assetto Corsa 1 -> Assetto Corsa EVO official-pipeline mod converter",
    )
    sub = p.add_subparsers(dest="command")

    # studio (default pure native Qt 6 + OpenGL 3.3 desktop workbench)
    ps = sub.add_parser("studio", help="Launch pure native Qt 6 + OpenGL 3.3 ac2evo Studio desktop workbench")
    ps.add_argument("sources", nargs="*", help="Optional AC1 car/track folder(s) or .zip archive(s)")
    ps.add_argument("--legacy-tk", action="store_true", help="Use legacy Tkinter desktop window")
    ps.add_argument("--lang", choices=("zh", "en"), default=None, help="Force UI language (zh or en)")

    # gui
    pg = sub.add_parser("gui", help="Launch pure native ac2evo Studio (or classic Tkinter GUI with --legacy-tk)")
    pg.add_argument("sources", nargs="*", help="Optional AC1 car folder(s) or .zip archive(s) to pre-select")
    pg.add_argument("--legacy-tk", action="store_true", help="Use legacy Tkinter desktop window")
    pg.add_argument("--lang", choices=("zh", "en"), default=None, help="Force UI language (zh or en)")

    # convert-track
    pt = sub.add_parser("convert-track", help="Convert one or more AC1 track folders/.zips into AC EVO .kspkg")
    pt.add_argument("sources", nargs="+", help="AC1 track folder path, .zip archive, or Steam AC1 track name")
    pt.add_argument("--layout", default=None, help="Specific AC1 layout ID for multi-layout tracks")
    pt.add_argument("--max-tex", type=int, choices=(512, 1024, 2048), default=1024, help="Max texture dimension")
    pt.add_argument("--cell-size", type=float, default=250.0, help="Spatial mesh chunk size in meters")
    pt.add_argument("--output", default=None, help="Custom output folder (defaults to Saved Games\\ACE\\mods)")
    pt.add_argument("--workspace", action="store_true", help="Export unpacked SDK Editor track workspace")
    pt.add_argument("--no-registry", action="store_true", help="Skip updating ac2evo_tracks_registry.kspkg")

    # list-tracks
    plt = sub.add_parser("list-tracks", help="List installed AC1 tracks")
    plt.add_argument("--filter", default="", help="Substring filter")

    # convert
    pc = sub.add_parser("convert", help="Convert one or more AC1 car folders/.zips and install into AC EVO")
    pc.add_argument("sources", nargs="+", help="AC1 car folder path, .zip archive, or Steam AC1 car folder name")
    pc.add_argument("--skin", default=None, help="Specific AC1 skin folder name to bake")
    pc.add_argument("--audio-mode", choices=("native", "official"), default="native", help="Engine audio mode: native AC1 .bank porting (default) or official ACE banks")
    pc.add_argument("--audio", default=None, help="Override AC EVO stock engine audio car ID (e.g. ks_audi_r8_v10_performance)")
    pc.add_argument("--tyre-mesh", choices=("auto", "evo", "ac1"), default="auto", help="Tyre mesh strategy")
    pc.add_argument("--max-tex", type=int, choices=(512, 1024, 2048), default=1024, help="Max texture dimension (default 1024)")
    pc.add_argument("--max-lods", type=int, default=3, help="Max LOD levels to convert (default 3)")
    pc.add_argument("--output", default=None, help="Custom output folder (defaults to Saved Games\\ACE\\mods)")
    pc.add_argument("--workspace", action="store_true", help="Also export unpacked official SDK workspace folder")
    pc.add_argument("--workspace-dir", default=None, help="Custom path for unpacked SDK workspace")
    pc.add_argument("--car-id", default=None, help="Custom output car ID (single-car mode)")

    # list-ac1
    pl = sub.add_parser("list-ac1", help="List installed AC1 cars")
    pl.add_argument("--filter", default="", help="Substring filter")

    # list-mods
    sub.add_parser("list-mods", help="List installed .kspkg mods in Saved Games\\ACE\\mods")

    # doctor
    sub.add_parser("doctor", help="Check Steam AC1, AC EVO, AC EVO SDK, and schema cache")

    # track-hook
    pth = sub.add_parser("track-hook", help="Check, enable, or restore the reversible content.kspkg track-table hook")
    pth.add_argument("--enable", action="store_true", help="Sync track registry and enable the reversible hook")
    pth.add_argument("--restore", action="store_true", help="Restore content.kspkg bit-for-bit to Steam vanilla state")

    # open-sdk
    sub.add_parser("open-sdk", help="Launch official AssettoCorsaEVOEditor.exe")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "lang", None):
        set_lang(args.lang, persist=False)
    if args.command is None or args.command in ("studio", "gui"):
        init_paths = [Path(s) for s in getattr(args, "sources", []) or [] if Path(s).exists()]
        if getattr(args, "legacy_tk", False):
            from .gui import launch_gui
            launch_gui(initial_sources=init_paths or None)
            return 0
        from .qt_studio import launch_qt_studio
        return launch_qt_studio(initial_sources=init_paths or None)
    if args.command == "convert":
        return cmd_convert(args)
    if args.command == "convert-track":
        return cmd_convert_track(args)
    if args.command == "track-hook":
        return cmd_track_hook(args)
    if args.command == "list-ac1":
        return cmd_list_ac1(args)
    if args.command == "list-tracks":
        return cmd_list_tracks(args)
    if args.command == "list-mods":
        return cmd_list_mods(args)
    if args.command == "doctor":
        return cmd_doctor(args)
    if args.command == "open-sdk":
        return cmd_open_sdk(args)
    parser.print_help()
    return 1
