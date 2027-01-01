"""ac2evo Studio Workshop Engine: Tuning, Livery & Material Lab, Variant Cloning, and Mod Library Manager.

Operates directly and non-destructively (automatic stock backup + atomic swap) on official AC EVO
0.10.0 .kspkg car and track packages inside Saved Games\\ACE\\mods\\.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from google.protobuf import json_format
from PIL import Image

from .kspkg import KsPkgReader, KsPkgWriter
from .material_converter import _set_res, _set_var_float, _set_var_vec4, sanitize_name
from .proto_loader import get_message_class
from .sdk_bridge import AceEnvironment, OfficialAssetCatalog, detect_environment
from .texture_converter import convert_raw_texture, make_car_thumbnail_texture
from .track_converter import sync_track_registry_kspkg


def _backup_dir(mods_dir: Path) -> Path:
    d = mods_dir / "_ac2evo_backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _ensure_backup(kspkg_path: Path, mods_dir: Path) -> Path:
    """Create a one-time original backup before first Workshop modification."""
    bdir = _backup_dir(mods_dir)
    bak = bdir / f"{kspkg_path.stem}.kspkg.bak"
    if not bak.is_file() and kspkg_path.is_file():
        shutil.copy2(kspkg_path, bak)
    return bak


def restore_mod_backup(mod_id: str, env: Optional[AceEnvironment] = None) -> bool:
    env = env or detect_environment()
    bak = _backup_dir(env.mods_dir) / f"{mod_id}.kspkg.bak"
    dst = env.mods_dir / f"{mod_id}.kspkg"
    if not bak.is_file():
        return False
    tmp = dst.with_suffix(".kspkg.tmp")
    shutil.copy2(bak, tmp)
    os.replace(tmp, dst)
    return True


def _repack_kspkg_with_overrides(kspkg_path: Path, overrides: Dict[str, Optional[bytes]]) -> int:
    """Atomically rewrite a .kspkg replacing/adding keys in `overrides` (None deletes a key)."""
    kr = KsPkgReader(kspkg_path)
    writer = KsPkgWriter()
    written = set()
    for ent in kr._entries.values():
        key = ent.path
        if key in overrides:
            val = overrides[key]
            if val is not None:
                writer.add_bytes(key, val)
            written.add(key)
        else:
            writer.add_bytes(key, kr.read_bytes(key))
    for key, val in overrides.items():
        if key not in written and val is not None:
            writer.add_bytes(key, val)
    tmp = kspkg_path.with_suffix(".kspkg.tmp")
    count, _ = writer.write(tmp)
    os.replace(tmp, kspkg_path)
    return count


def _decode_texture_to_png_bytes(kr: KsPkgReader, tex_path: str, max_dim: int = 384) -> Optional[bytes]:
    """Decode an AC EVO .texture (TextureMetadata) + 64 KiB tiled .texturemips pair back into a preview PNG."""
    mips_path = tex_path[:-8] + ".texturemips" if tex_path.lower().endswith(".texture") else ""
    if not kr.has(tex_path) or not mips_path or not kr.has(mips_path):
        return None
    try:
        TextureMetadata = get_message_class("TextureMetadata")
        tm = TextureMetadata()
        tm.ParseFromString(kr.read_bytes(tex_path))
        w = int(tm.width)
        h = int(tm.height)
        fmt = int(tm.format)
        if w <= 0 or h <= 0 or w > 8192 or h > 8192:
            return None
        raw = kr.read_bytes(mips_path)
        TILE_BYTES = 65536
        t0_off = int(tm.tilingInfo.tileOffsetForSubresource[0]) if tm.tilingInfo.tileOffsetForSubresource else 0

        # AC EVO PixelFormat: 2/3 = R8G8B8A8 (UNORM/SRGB), 5/6 = B8G8R8A8 (UNORM/SRGB)
        if fmt in (2, 3, 5, 6):
            if tm.isTiled:
                tw = int(tm.tilingInfo.tileWidthInTexels) or 128
                th = int(tm.tilingInfo.tileHeightInTexels) or 128
                tx_cnt = max(1, (w + tw - 1) // tw)
                ty_cnt = max(1, (h + th - 1) // th)
                out = np.zeros((h, w, 4), dtype=np.uint8)
                idx = t0_off
                for ty in range(ty_cnt):
                    y0 = ty * th
                    y1 = min(h, y0 + th)
                    rh = y1 - y0
                    for tx in range(tx_cnt):
                        x0 = tx * tw
                        x1 = min(w, x0 + tw)
                        rw = x1 - x0
                        off = idx * TILE_BYTES
                        idx += 1
                        if off + th * tw * 4 > len(raw):
                            return None
                        tile = np.frombuffer(raw[off : off + th * tw * 4], dtype=np.uint8).reshape(th, tw, 4)
                        out[y0:y1, x0:x1, :] = tile[:rh, :rw, :]
                buf = out
            else:
                row_stride = ((w * 4) + 255) & ~255
                if len(raw) < row_stride * h:
                    return None
                buf = np.frombuffer(raw[: row_stride * h], dtype=np.uint8).reshape(h, row_stride)[:, : w * 4].reshape(h, w, 4)
            if fmt in (5, 6):
                buf = buf[:, :, [2, 1, 0, 3]]
            img = Image.fromarray(buf, mode="RGBA")
        # AC EVO PixelFormat: 12/13 = BC1 (DXT1), 16/17 = BC3 (DXT5), 27 = BC4, 33/34 = BC7, 35 = BC5
        elif fmt in (12, 13, 16, 17, 27, 33, 34, 35):
            is_8b = fmt in (12, 13, 27)
            bpb = 8 if is_8b else 16
            bw = max(1, (w + 3) // 4)
            bh = max(1, (h + 3) // 4)
            if tm.isTiled:
                tw = int(tm.tilingInfo.tileWidthInTexels) or (512 if is_8b else 256)
                th = int(tm.tilingInfo.tileHeightInTexels) or 256
                tbw = max(1, tw // 4)
                tbh = max(1, th // 4)
                tx_cnt = max(1, (bw + tbw - 1) // tbw)
                ty_cnt = max(1, (bh + tbh - 1) // tbh)
                dst = np.zeros((bh, bw, bpb), dtype=np.uint8)
                idx = t0_off
                for ty in range(ty_cnt):
                    by0 = ty * tbh
                    by1 = min(bh, by0 + tbh)
                    rbh = by1 - by0
                    for tx in range(tx_cnt):
                        bx0 = tx * tbw
                        bx1 = min(bw, bx0 + tbw)
                        rbw = bx1 - bx0
                        off = idx * TILE_BYTES
                        idx += 1
                        if off + tbh * tbw * bpb > len(raw):
                            return None
                        tile = np.frombuffer(raw[off : off + tbh * tbw * bpb], dtype=np.uint8).reshape(tbh, tbw, bpb)
                        dst[by0:by1, bx0:bx1, :] = tile[:rbh, :rbw, :]
                tight = dst.tobytes()
            else:
                src_row = bw * bpb
                row_stride = (src_row + 255) & ~255
                if len(raw) < row_stride * bh:
                    return None
                tight = np.frombuffer(raw[: row_stride * bh], dtype=np.uint8).reshape(bh, row_stride)[:, :src_row].tobytes()
            if fmt in (33, 34):
                dds_hdr = bytearray(148)
                dds_hdr[0:4] = b"DDS "
                struct.pack_into("<IIIIIII", dds_hdr, 4, 124, 0x00081007, h, w, len(tight), 0, 1)
                struct.pack_into("<II4sIIIII", dds_hdr, 76, 32, 0x4, b"DX10", 0, 0, 0, 0, 0)
                struct.pack_into("<I", dds_hdr, 108, 0x1000)
                struct.pack_into("<5I", dds_hdr, 128, 98, 3, 0, 1, 0)
            else:
                fourcc = {12: b"DXT1", 13: b"DXT1", 16: b"DXT5", 17: b"DXT5", 27: b"ATI1", 35: b"ATI2"}[fmt]
                dds_hdr = bytearray(128)
                dds_hdr[0:4] = b"DDS "
                struct.pack_into("<IIIIIII", dds_hdr, 4, 124, 0x00081007, h, w, len(tight), 0, 1)
                struct.pack_into("<II4sIIIII", dds_hdr, 76, 32, 0x4, fourcc, 0, 0, 0, 0, 0)
                struct.pack_into("<I", dds_hdr, 108, 0x1000)
            img = Image.open(io.BytesIO(bytes(dds_hdr) + tight)).convert("RGBA")
        else:
            return None

        if max(img.width, img.height) > max_dim:
            img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        bio = io.BytesIO()
        img.save(bio, format="PNG")
        return bio.getvalue()
    except Exception:
        return None


def extract_mod_thumbnail_png(mod_id: str, env: Optional[AceEnvironment] = None) -> Optional[bytes]:
    """Return PNG bytes for a car or track mod's thumbnail from its .kspkg (or fallback AC1 preview)."""
    env = env or detect_environment()
    pkg = env.mods_dir / f"{mod_id}.kspkg"
    if not pkg.is_file():
        pkg = env.mods_dir / f"{mod_id}.kspkg.disabled"
    if not pkg.is_file():
        return None
    try:
        get_message_class("TextureMetadata", env.sdk_editor_exe or env.evo_game_exe)
        kr = KsPkgReader(pkg)
        candidates = [
            e.path for e in kr._entries.values()
            if e.path.lower().endswith(".texture") and ("thumbnails\\" in e.path.lower() or "uiresources\\images\\tracks\\" in e.path.lower())
        ]
        for tp in candidates:
            png = _decode_texture_to_png_bytes(kr, tp, max_dim=420)
            if png:
                return png
    except Exception:
        pass
    # Fallback to AC1 skin preview if present locally
    if env.ac1_cars_dir:
        cdir = env.ac1_cars_dir / mod_id / "skins"
        if cdir.is_dir():
            for p in cdir.rglob("preview.jpg"):
                return p.read_bytes()
    return None


def scan_installed_mods(env: Optional[AceEnvironment] = None) -> List[Dict[str, Any]]:
    """Scan Saved Games\\ACE\\mods\\ for all enabled & disabled car/track .kspkg packages."""
    env = env or detect_environment()
    mods_dir = env.mods_dir
    if not mods_dir.is_dir():
        return []
    get_message_class("ModdedCarContentData", env.sdk_editor_exe or env.evo_game_exe)
    bdir = _backup_dir(mods_dir)

    items: List[Dict[str, Any]] = []
    seen_ids = set()

    pkg_files = sorted(
        list(mods_dir.glob("*.kspkg")) + list(mods_dir.glob("*.kspkg.disabled")),
        key=lambda p: p.name.lower(),
    )
    for pkg in pkg_files:
        enabled = pkg.name.lower().endswith(".kspkg")
        mod_id = pkg.stem if enabled else pkg.name[: -len(".kspkg.disabled")]
        if mod_id.lower() == "ac2evo_tracks_registry" or mod_id in seen_ids:
            continue
        seen_ids.add(mod_id)

        size_mb = round(pkg.stat().st_size / (1024 * 1024), 1)
        mtime = int(pkg.stat().st_mtime)
        has_backup = (bdir / f"{mod_id}.kspkg.bak").is_file()

        # Check track meta JSON first
        tr_meta_p = mods_dir / f"{mod_id}.trackmod.json"
        if not tr_meta_p.is_file():
            tr_meta_p = mods_dir / f"{mod_id}.trackmod.json.disabled"
        if tr_meta_p.is_file():
            try:
                tm = json.loads(tr_meta_p.read_text(encoding="utf-8"))
                items.append(
                    {
                        "id": mod_id,
                        "kind": "track",
                        "display_name": tm.get("display_name") or mod_id,
                        "brand": tm.get("country") or "Circuit",
                        "subtitle": f"{tm.get('length_m', 0)} m · {tm.get('grid_slots', 0)} grid · {tm.get('pitboxes', 0)} pits",
                        "pi": 0,
                        "size_mb": size_mb,
                        "enabled": enabled,
                        "has_backup": has_backup,
                        "mtime": mtime,
                        "badges": ["TRACK", f"{tm.get('collider_chunks', 0)} COLLIDERS", "AI SPLINE" if tm.get("spline_points", 0) > 0 else "NO AI"],
                    }
                )
                continue
            except Exception:
                pass

        # Car mod JSON metadata
        car_json_p = mods_dir / f"{mod_id}.json"
        if not car_json_p.is_file():
            car_json_p = mods_dir / f"{mod_id}.json.disabled"
        display_name = mod_id
        pi = 0
        if car_json_p.is_file():
            try:
                cj = json.loads(car_json_p.read_text(encoding="utf-8"))
                cars = cj.get("cars") or []
                if cars:
                    display_name = cars[0].get("displayName") or cars[0].get("display_name") or mod_id
                    pi = int(cars[0].get("performanceIndicator") or cars[0].get("performance_indicator") or 0)
            except Exception:
                pass

        # Fast header peek inside .kspkg (reads hash table only — < 2 ms per file!)
        brand = ""
        badges: List[str] = []
        kind = "car"
        try:
            kr = KsPkgReader(pkg)
            car_root = f"content\\cars\\{mod_id}"
            has_native_sfx = kr.has(f"{car_root}\\sfx\\{mod_id}.bank")
            has_lights = kr.has(f"{car_root}\\instruments\\{mod_id}.carlightingsystem")
            has_display = kr.has(f"{car_root}\\displays\\display.html")
            if has_native_sfx:
                badges.append("NATIVE SFX")
            if has_lights:
                badges.append("LIGHTS")
            if has_display:
                badges.append("LCD")
            mc_p = f"{car_root}\\{mod_id}.moddedcarcontent"
            if kr.has(mc_p):
                MC = get_message_class("ModdedCarContentData")
                mc = MC()
                mc.ParseFromString(kr.read_bytes(mc_p))
                brand = mc.brand or ""
                if mc.display_name:
                    display_name = mc.display_name
        except Exception:
            pass

        items.append(
            {
                "id": mod_id,
                "kind": kind,
                "display_name": display_name,
                "brand": brand or "Custom Mod",
                "subtitle": f"PI {pi}" if pi > 0 else "Vehicle Package",
                "pi": pi,
                "size_mb": size_mb,
                "enabled": enabled,
                "has_backup": has_backup,
                "mtime": mtime,
                "badges": badges,
            }
        )
    return items


def toggle_mod_enabled(mod_id: str, enable: bool, env: Optional[AceEnvironment] = None) -> Dict[str, Any]:
    """Enable or disable an installed mod cleanly without deleting files."""
    env = env or detect_environment()
    mods_dir = env.mods_dir
    pairs = [
        (mods_dir / f"{mod_id}.kspkg", mods_dir / f"{mod_id}.kspkg.disabled"),
        (mods_dir / f"{mod_id}.json", mods_dir / f"{mod_id}.json.disabled"),
        (mods_dir / f"{mod_id}.trackmod.json", mods_dir / f"{mod_id}.trackmod.json.disabled"),
    ]
    moved = False
    is_track = False
    for en_p, dis_p in pairs:
        src, dst = (dis_p, en_p) if enable else (en_p, dis_p)
        if src.is_file():
            os.replace(src, dst)
            moved = True
            if "trackmod" in src.name:
                is_track = True
    if is_track:
        sync_track_registry_kspkg(mods_dir, env)
    return {"id": mod_id, "enabled": enable, "changed": moved}


def delete_installed_mod(mod_id: str, env: Optional[AceEnvironment] = None) -> Dict[str, Any]:
    env = env or detect_environment()
    mods_dir = env.mods_dir
    removed = []
    is_track = False
    for name in (
        f"{mod_id}.kspkg",
        f"{mod_id}.kspkg.disabled",
        f"{mod_id}.json",
        f"{mod_id}.json.disabled",
        f"{mod_id}.trackmod.json",
        f"{mod_id}.trackmod.json.disabled",
    ):
        p = mods_dir / name
        if p.is_file():
            p.unlink()
            removed.append(name)
            if "trackmod" in name:
                is_track = True
    if is_track:
        sync_track_registry_kspkg(mods_dir, env)
    return {"id": mod_id, "removed": removed}


def _synthesize_missing_car_json(kspkg_path: Path, env: AceEnvironment) -> Optional[Path]:
    """If a dropped car .kspkg lacks its companion .json (ListCarsResponse), build it from .moddedcarcontent."""
    json_path = kspkg_path.with_suffix(".json")
    if json_path.is_file() or kspkg_path.stem.lower() == "ac2evo_tracks_registry":
        return None
    try:
        kr = KsPkgReader(kspkg_path)
        mc_entries = [e for e in kr._entries.values() if not e.is_dir and e.path.lower().endswith(".moddedcarcontent")]
        if not mc_entries:
            return None
        fs_entries = [e for e in kr._entries.values() if not e.is_dir and e.path.lower().endswith(".carfinalstate")]
        get_message_class("ModdedCarContentData", env.sdk_editor_exe or env.evo_game_exe)
        MC = get_message_class("ModdedCarContentData")
        mc = MC()
        mc.ParseFromString(kr.read_bytes(mc_entries[0].path))

        pi = 500.0
        final_names: List[str] = []
        FS = get_message_class("CarFinalStateData")
        for fse in sorted(fs_entries, key=lambda e: e.path.lower()):
            stem = Path(fse.path).stem
            final_names.append(stem)
            try:
                fs = FS()
                fs.ParseFromString(kr.read_bytes(fse.path))
                if fs.performance_index > 0:
                    pi = float(fs.performance_index)
            except Exception:
                pass
        if not final_names:
            final_names.append(f"{kspkg_path.stem}_preset_mech_1_preset_visual_1")

        cars_payload = [
            {
                "name": fn,
                "displayName": mc.display_name or kspkg_path.stem,
                "performanceIndicator": round(pi, 3),
                "property1": int(mc.property_1),
                "property2": int(mc.property_2),
                "property3": int(mc.property_3),
            }
            for fn in final_names
        ]
        json_path.write_text(json.dumps({"cars": cars_payload}, indent=2, ensure_ascii=False), encoding="utf-8")
        return json_path
    except Exception:
        return None


def install_ready_kspkg_drop(paths: List[Path], env: Optional[AceEnvironment] = None) -> Dict[str, Any]:
    """Install dropped ready-made .kspkg / .json files or .zip containing .kspkg directly into mods_dir."""
    env = env or detect_environment()
    mods_dir = env.mods_dir
    mods_dir.mkdir(parents=True, exist_ok=True)
    installed: List[str] = []
    needs_convert: List[str] = []
    installed_pkgs: List[Path] = []
    touched_track = False

    for p in paths:
        if not p.exists():
            continue
        suf = p.suffix.lower()
        if suf in (".kspkg", ".json"):
            dst = mods_dir / p.name
            shutil.copy2(p, dst)
            installed.append(p.name)
            if suf == ".kspkg":
                installed_pkgs.append(dst)
            if p.name.lower().endswith(".trackmod.json"):
                touched_track = True
        elif suf == ".zip":
            with zipfile.ZipFile(p, "r") as zf:
                names = zf.namelist()
                kspkgs = [n for n in names if n.lower().endswith(".kspkg")]
                if kspkgs:
                    for n in names:
                        nl = n.lower()
                        if nl.endswith(".kspkg") or nl.endswith(".json"):
                            out_p = mods_dir / Path(n).name
                            out_p.write_bytes(zf.read(n))
                            installed.append(out_p.name)
                            if nl.endswith(".kspkg"):
                                installed_pkgs.append(out_p)
                            if nl.endswith(".trackmod.json"):
                                touched_track = True
                else:
                    needs_convert.append(str(p))
        elif p.is_dir():
            kspkgs = list(p.glob("*.kspkg"))
            if kspkgs:
                for kp in kspkgs:
                    dst_k = mods_dir / kp.name
                    shutil.copy2(kp, dst_k)
                    installed.append(kp.name)
                    installed_pkgs.append(dst_k)
                    for ext in (".json", ".trackmod.json"):
                        jp = kp.with_name(kp.stem + ext)
                        if jp.is_file():
                            shutil.copy2(jp, mods_dir / jp.name)
                            installed.append(jp.name)
                            if ext == ".trackmod.json":
                                touched_track = True
            else:
                needs_convert.append(str(p))

    # Auto-synthesize missing <car_id>.json for dropped car .kspkg mods so AC EVO lists them!
    for kp in installed_pkgs:
        gen_j = _synthesize_missing_car_json(kp, env)
        if gen_j is not None:
            installed.append(gen_j.name)
    if touched_track:
        sync_track_registry_kspkg(mods_dir, env)
    return {"installed": installed, "needs_convert": needs_convert}


def _find_car_root(kr: KsPkgReader, mod_id: str) -> str:
    cand = f"content\\cars\\{mod_id}"
    if kr.has(f"{cand}\\data\\CarData.car"):
        return cand
    for e in kr._entries.values():
        if e.path.lower().endswith("\\data\\cardata.car"):
            return e.path[: -len("\\data\\CarData.car")]
    return cand


def _read_curve_points(raw: bytes) -> List[List[float]]:
    CurveEx = get_message_class("CurveDataEx")
    c = CurveEx()
    c.ParseFromString(raw)
    return [[float(p.t), float(p.value)] for p in c.points]


def _write_curve_points(pts: List[Tuple[float, float]]) -> bytes:
    from .physics_converter import _make_curve_ex
    return _make_curve_ex(pts)


def inspect_car_workshop(mod_id: str, env: Optional[AceEnvironment] = None) -> Dict[str, Any]:
    """Read complete editable physics, dyno curve, tyres, audio, and PBR materials from an installed car .kspkg."""
    env = env or detect_environment()
    pkg = env.mods_dir / f"{mod_id}.kspkg"
    if not pkg.is_file():
        pkg = env.mods_dir / f"{mod_id}.kspkg.disabled"
    if not pkg.is_file():
        raise FileNotFoundError(f"Mod package not found: {mod_id}")

    get_message_class("CarData", env.sdk_editor_exe or env.evo_game_exe)
    CarData = get_message_class("CarData")
    ActorData = get_message_class("ActorData")
    MaterialData = get_message_class("MaterialData")
    ModContent = get_message_class("ModdedCarContentData")

    kr = KsPkgReader(pkg)
    car_root = _find_car_root(kr, mod_id)

    cd = CarData()
    cd.ParseFromString(kr.read_bytes(f"{car_root}\\data\\CarData.car"))

    # Read torque curve
    power_curve_path = cd.engine.powerCurve or f"{car_root}\\data\\HEADER_POWER.curve"
    torque_pts: List[List[float]] = []
    if kr.has(power_curve_path):
        torque_pts = _read_curve_points(kr.read_bytes(power_curve_path))

    boost_bar = float(cd.engine.max_turbo_boost) if cd.engine.max_turbo_boost > 0.01 else (
        sum(float(t.nominal_Boost) for t in cd.engine.turbos)
    )
    boost_mult = 1.0 + max(0.0, boost_bar)
    dyno = [
        {
            "rpm": round(x),
            "torque_nm": round(y * boost_mult, 1),
            "power_hp": round((x * y * boost_mult) / 7127.0, 1),
        }
        for x, y in torque_pts
    ]
    peak_tq = max((d["torque_nm"] for d in dyno), default=0.0)
    peak_hp = max((d["power_hp"] for d in dyno), default=0.0)

    # Read audio from ActorData
    actor_path = f"{car_root}\\{Path(car_root).name}.actor"
    audio_bank = ""
    audio_event_int = ""
    audio_event_ext = ""
    if kr.has(actor_path):
        ac = ActorData()
        ac.ParseFromString(kr.read_bytes(actor_path))
        for ev in ac.car.audio_events:
            if "engine_int" in ev.event:
                audio_bank = ev.bank
                audio_event_int = ev.event
            elif "engine_ext" in ev.event:
                audio_event_ext = ev.event

    # Read metadata
    mc_path = f"{car_root}\\{Path(car_root).name}.moddedcarcontent"
    brand = ""
    display_name = cd.general.screenName or mod_id
    year = 2024
    if kr.has(mc_path):
        mc = ModContent()
        mc.ParseFromString(kr.read_bytes(mc_path))
        brand = mc.brand
        display_name = mc.display_name or display_name
        year = int(mc.year or 2024)

    # Read materials summary
    materials: List[Dict[str, Any]] = []
    for ent in sorted(kr.find_by_prefix(f"{car_root}\\materials\\"), key=lambda x: x.path.lower()):
        if not ent.path.lower().endswith(".material"):
            continue
        md = MaterialData()
        md.ParseFromString(kr.read_bytes(ent.path))

        def _fvar(keys: Tuple[str, ...], default: float) -> float:
            for k in keys:
                if k in md.variables:
                    return float(md.variables[k].asFloat)
            return default

        def _cvar(keys: Tuple[str, ...], default=(1.0, 1.0, 1.0, 1.0)) -> List[float]:
            for k in keys:
                if k in md.variables:
                    v = md.variables[k].asVector4
                    if (v.x + v.y + v.z) > 1e-4 or v.w > 1e-4:
                        return [round(float(v.x), 3), round(float(v.y), 3), round(float(v.z), 3), round(float(v.w), 3)]
            return list(default)

        albedo_tex = ""
        for rk in ("Base_BaseColorMap", "txDiffuse", "Base_BaseMap"):
            if rk in md.resources and md.resources[rk].texture:
                albedo_tex = md.resources[rk].texture
                break

        materials.append(
            {
                "path": ent.path,
                "name": Path(ent.path).stem,
                "type": md.materialType,
                "blend_mode": int(md.blendMode),
                "roughness": round(_fvar(("Base_Roughness", "ksRoughness", "Roughness"), 0.35), 3),
                "metalness": round(_fvar(("Base_Metalness", "ksMetalness", "Metalness"), 0.0), 3),
                "clearcoat": round(_fvar(("ClearCoat_Weight", "Base_ClearCoatWeight", "ClearCoat"), 0.0), 3),
                "clearcoat_roughness": round(_fvar(("ClearCoat_Roughness", "Base_ClearCoatRoughness"), 0.08), 3),
                "color": _cvar(("Base_BaseColorTint", "Base_PaintColor", "colour", "Base_EmissiveColor"), (1.0, 1.0, 1.0, 1.0)),
                "albedo_texture": albedo_tex,
            }
        )

    traction_map = {0: "RWD", 1: "FWD", 2: "AWD"}
    gears = [{"name": g.name, "ratio": round(float(g.ratio), 4)} for g in cd.gearbox.gears]
    wings = [
        {
            "name": w.name,
            "cl_gain": round(float(w.cl_gain), 3),
            "cd_gain": round(float(w.cd_gain), 3),
            "angle": round(float(w.angle), 2),
        }
        for w in cd.aero.wings
    ]

    return {
        "mod_id": mod_id,
        "car_root": car_root,
        "brand": brand,
        "display_name": display_name,
        "year": year,
        "has_backup": (_backup_dir(env.mods_dir) / f"{mod_id}.kspkg.bak").is_file(),
        "physics": {
            "total_mass_kg": round(float(cd.general.totalMass), 1),
            "fuel_max_l": round(float(cd.general.maxFuel), 1),
            "redline_rpm": int(cd.engine.limiter),
            "idle_rpm": int(cd.engine.minimum),
            "turbo_boost_bar": round(boost_bar, 2),
            "peak_hp": round(peak_hp, 1),
            "peak_torque_nm": round(peak_tq, 1),
            "traction_type": traction_map.get(int(cd.drivetrain.tractionType), "RWD"),
            "final_drive": round(float(cd.gearbox.final_ratio), 3),
            "shift_up_ms": round(float(cd.gearbox.gear_up_time), 1),
            "shift_dn_ms": round(float(cd.gearbox.gear_dn_time), 1),
            "has_dual_clutch": bool(cd.gearbox.has_dual_clutch),
            "gears": gears,
            "brake_torque_nm": round(float(cd.brakes.totalTorque), 1),
            "brake_front_bias": round(float(cd.brakes.frontBias), 1),
            "front_spring_rate": round(float(cd.suspensions.coilover_front.springRate), 1),
            "rear_spring_rate": round(float(cd.suspensions.coilover_rear.springRate), 1),
            "front_arb": round(float(cd.suspensions.arbFront.stiffness), 1),
            "rear_arb": round(float(cd.suspensions.arbRear.stiffness), 1),
            "front_camber_deg": round(float(cd.suspensions.suspension_geometry_front.basic_data.staticCamber), 2),
            "rear_camber_deg": round(float(cd.suspensions.suspension_geometry_rear.basic_data.staticCamber), 2),
            "steer_lock_deg": round(float(cd.controls.steer_lock), 1),
            "ffb_mult": round(float(cd.controls.ffMult), 2),
            "has_ers": bool(cd.ers.hasButtonOverride or cd.ers.batteryChargeKj > 10.0),
            "has_drs": bool(len(cd.drs.wing_connections) > 0),
            "front_tyre": cd.frontTyreCompounds[0] if cd.frontTyreCompounds else "",
            "rear_tyre": cd.rearTyreCompounds[0] if cd.rearTyreCompounds else "",
            "wings": wings,
        },
        "dyno": dyno,
        "audio": {
            "bank": audio_bank,
            "event_int": audio_event_int,
            "event_ext": audio_event_ext,
            "is_native": audio_bank.lower().startswith("content\\cars\\"),
        },
        "materials": materials,
    }


def apply_car_tuning(
    mod_id: str,
    patch: Dict[str, Any],
    env: Optional[AceEnvironment] = None,
    catalog: Optional[OfficialAssetCatalog] = None,
) -> Dict[str, Any]:
    """Apply Workshop tuning parameters (power/turbo/gears/suspension/brakes/aero/tyres/audio) to a car .kspkg."""
    env = env or detect_environment()
    pkg = env.mods_dir / f"{mod_id}.kspkg"
    if not pkg.is_file():
        raise FileNotFoundError(f"Enabled mod package not found: {pkg}")

    _ensure_backup(pkg, env.mods_dir)
    get_message_class("CarData", env.sdk_editor_exe or env.evo_game_exe)
    CarData = get_message_class("CarData")
    ActorData = get_message_class("ActorData")
    TurboData = get_message_class("TurboData")
    ModContent = get_message_class("ModdedCarContentData")
    MechPreset = get_message_class("MechanicalCarPresetData")

    kr = KsPkgReader(pkg)
    car_root = _find_car_root(kr, mod_id)
    cname = Path(car_root).name
    overrides: Dict[str, Optional[bytes]] = {}

    cd = CarData()
    cd.ParseFromString(kr.read_bytes(f"{car_root}\\data\\CarData.car"))

    # 1. Power multiplier & Redline & Torque curve
    power_mult = max(0.35, min(3.5, float(patch.get("power_mult", 1.0))))
    power_curve_path = cd.engine.powerCurve or f"{car_root}\\data\\HEADER_POWER.curve"
    raw_pts: List[Tuple[float, float]] = []
    if kr.has(power_curve_path):
        raw_pts = [(x, y) for x, y in _read_curve_points(kr.read_bytes(power_curve_path))]
    if raw_pts and abs(power_mult - 1.0) > 1e-3:
        raw_pts = [(x, y * power_mult) for x, y in raw_pts]
        overrides[power_curve_path] = _write_curve_points(raw_pts)

    if "redline_rpm" in patch and patch["redline_rpm"]:
        new_red = max(3500, min(20000, int(patch["redline_rpm"])))
        old_red = max(3500, int(cd.engine.limiter))
        cd.engine.limiter = new_red
        cd.engine.nominal_rpm = float(new_red)
        cd.gearbox.autoshifter.up = max(int(cd.engine.minimum) + 800, int(new_red * 0.95))
        if raw_pts and new_red > old_red + 100:
            # Extend torque curve smoothly up to the new redline
            last_x, last_y = raw_pts[-1]
            if last_x < new_red:
                raw_pts.append((float(new_red), max(40.0, last_y * 0.92)))
                overrides[power_curve_path] = _write_curve_points(raw_pts)

    # 2. Turbo boost adjustment (or bolt-on turbo upgrade!)
    if "turbo_boost_bar" in patch and patch["turbo_boost_bar"] is not None:
        target_boost = max(0.0, min(4.5, float(patch["turbo_boost_bar"])))
        if target_boost <= 0.02:
            del cd.engine.turbos[:]
            del cd.engine.turbos_to_load[:]
            cd.engine.max_turbo_boost = 0.0
        else:
            if len(cd.engine.turbos) == 0:
                t = TurboData()
                t.max_boost = target_boost
                t.wastegate = target_boost
                t.nominal_Boost = target_boost
                t.lag_UP = 0.985
                t.lag_DN = 0.98
                t.rpm_Ref = max(2200.0, cd.engine.limiter * 0.45)
                t.gamma_Rpm = 2.4
                t.gamma_Gas = 1.0
                tp = f"{car_root}\\data\\{cname}0.turbo"
                overrides[tp] = t.SerializeToString()
                cd.engine.turbos.add().CopyFrom(t)
                cd.engine.turbos_to_load.append(tp)
            else:
                per_t = target_boost / len(cd.engine.turbos)
                for idx_t, t in enumerate(cd.engine.turbos):
                    t.max_boost = per_t
                    t.wastegate = per_t
                    t.nominal_Boost = per_t
                    if idx_t < len(cd.engine.turbos_to_load):
                        overrides[cd.engine.turbos_to_load[idx_t]] = t.SerializeToString()
            cd.engine.max_turbo_boost = target_boost

    # 3. Mass, Drivetrain, Gearbox, Brakes, Suspension, Steering, Aero
    if "total_mass_kg" in patch and patch["total_mass_kg"]:
        cd.general.totalMass = max(450.0, min(3500.0, float(patch["total_mass_kg"])))
    if "final_drive" in patch and patch["final_drive"]:
        cd.gearbox.final_ratio = max(1.8, min(7.5, float(patch["final_drive"])))
    if "shift_up_ms" in patch and patch["shift_up_ms"]:
        cd.gearbox.gear_up_time = max(15.0, min(450.0, float(patch["shift_up_ms"])))
    if "shift_dn_ms" in patch and patch["shift_dn_ms"]:
        cd.gearbox.gear_dn_time = max(15.0, min(450.0, float(patch["shift_dn_ms"])))
    if "brake_torque_nm" in patch and patch["brake_torque_nm"]:
        cd.brakes.totalTorque = max(1000.0, min(14000.0, float(patch["brake_torque_nm"])))
    if "brake_front_bias" in patch and patch["brake_front_bias"]:
        cd.brakes.frontBias = max(45.0, min(88.0, float(patch["brake_front_bias"])))
    if "front_spring_rate" in patch and patch["front_spring_rate"]:
        cd.suspensions.coilover_front.springRate = max(10000.0, min(450000.0, float(patch["front_spring_rate"])))
    if "rear_spring_rate" in patch and patch["rear_spring_rate"]:
        cd.suspensions.coilover_rear.springRate = max(10000.0, min(450000.0, float(patch["rear_spring_rate"])))
    if "front_arb" in patch and patch["front_arb"] is not None:
        cd.suspensions.arbFront.stiffness = max(0.0, min(250000.0, float(patch["front_arb"])))
    if "rear_arb" in patch and patch["rear_arb"] is not None:
        cd.suspensions.arbRear.stiffness = max(0.0, min(250000.0, float(patch["rear_arb"])))
    if "front_camber_deg" in patch and patch["front_camber_deg"] is not None:
        cd.suspensions.suspension_geometry_front.basic_data.staticCamber = max(-8.0, min(2.0, float(patch["front_camber_deg"])))
    if "rear_camber_deg" in patch and patch["rear_camber_deg"] is not None:
        cd.suspensions.suspension_geometry_rear.basic_data.staticCamber = max(-8.0, min(2.0, float(patch["rear_camber_deg"])))
    if "steer_lock_deg" in patch and patch["steer_lock_deg"]:
        cd.controls.steer_lock = max(180.0, min(900.0, float(patch["steer_lock_deg"])))
    if "ffb_mult" in patch and patch["ffb_mult"]:
        cd.controls.ffMult = max(0.3, min(4.0, float(patch["ffb_mult"])))

    if "downforce_mult" in patch and abs(float(patch["downforce_mult"]) - 1.0) > 1e-3:
        dfm = max(0.2, min(3.0, float(patch["downforce_mult"])))
        for w in cd.aero.wings:
            w.cl_gain = float(w.cl_gain) * dfm
    if "drag_mult" in patch and abs(float(patch["drag_mult"]) - 1.0) > 1e-3:
        drm = max(0.2, min(2.5, float(patch["drag_mult"])))
        for w in cd.aero.wings:
            w.cd_gain = float(w.cd_gain) * drm

    # Traction swap (RWD / FWD / AWD)
    if "traction_type" in patch and patch["traction_type"] in ("RWD", "FWD", "AWD"):
        tt = patch["traction_type"]
        cd.drivetrain.tractionType = {"RWD": 0, "FWD": 1, "AWD": 2}[tt]
        if tt == "AWD":
            cd.drivetrain.differential_data.front_share = 0.38
            cd.drivetrain.FourWD_differentials.centerDiff.type = 4

    # Official Tyre compound swap
    if patch.get("front_tyre"):
        del cd.frontTyreCompounds[:]
        cd.frontTyreCompounds.append(str(patch["front_tyre"]))
    if patch.get("rear_tyre"):
        del cd.rearTyreCompounds[:]
        cd.rearTyreCompounds.append(str(patch["rear_tyre"]))

    # Sync companion physics sub-files referenced by CarData
    if cd.engine_path:
        overrides[cd.engine_path] = cd.engine.SerializeToString()
    if cd.gearbox_path:
        overrides[cd.gearbox_path] = cd.gearbox.SerializeToString()
    if cd.brakes_path:
        overrides[cd.brakes_path] = cd.brakes.SerializeToString()
    if cd.drivetrain_path:
        overrides[cd.drivetrain_path] = cd.drivetrain.SerializeToString()
    if cd.suspensions.coilover_front_path:
        overrides[cd.suspensions.coilover_front_path] = cd.suspensions.coilover_front.SerializeToString()
    if cd.suspensions.coilover_rear_path:
        overrides[cd.suspensions.coilover_rear_path] = cd.suspensions.coilover_rear.SerializeToString()
    if cd.suspensions.front_suspension_path:
        overrides[cd.suspensions.front_suspension_path] = cd.suspensions.suspension_geometry_front.SerializeToString()
    if cd.suspensions.rear_suspension_path:
        overrides[cd.suspensions.rear_suspension_path] = cd.suspensions.suspension_geometry_rear.SerializeToString()
    overrides[f"{car_root}\\data\\CarData.car"] = cd.SerializeToString()

    # Optional official sound bank swap in ActorData
    if patch.get("audio_override_car_id"):
        catalog = catalog or OfficialAssetCatalog(env)
        aud = catalog.match_audio(override_car_id=str(patch["audio_override_car_id"]))
        actor_path = f"{car_root}\\{cname}.actor"
        if kr.has(actor_path):
            ac = ActorData()
            ac.ParseFromString(kr.read_bytes(actor_path))
            for ev in ac.car.audio_events:
                if "engine_int" in ev.event:
                    ev.event = aud.event_int
                    ev.bank = aud.bank_path
                elif "engine_ext" in ev.event:
                    ev.event = aud.event_ext
                    ev.bank = aud.bank_path
            overrides[actor_path] = ac.SerializeToString()

    # Optional display name update
    if patch.get("display_name"):
        new_name = str(patch["display_name"]).strip()
        if new_name:
            cd.general.screenName = new_name
            overrides[f"{car_root}\\data\\CarData.car"] = cd.SerializeToString()
            mc_path = f"{car_root}\\{cname}.moddedcarcontent"
            if kr.has(mc_path):
                mc = ModContent()
                mc.ParseFromString(kr.read_bytes(mc_path))
                mc.display_name = new_name
                overrides[mc_path] = mc.SerializeToString()
            jp = env.mods_dir / f"{mod_id}.json"
            if jp.is_file():
                try:
                    jobj = json.loads(jp.read_text(encoding="utf-8"))
                    if jobj.get("cars"):
                        jobj["cars"][0]["displayName"] = new_name
                    jp.write_text(json.dumps(jobj, indent=2, ensure_ascii=False), encoding="utf-8")
                except Exception:
                    pass

    _repack_kspkg_with_overrides(pkg, overrides)
    return inspect_car_workshop(mod_id, env=env)


def apply_material_and_livery_edit(
    mod_id: str,
    material_path: str,
    color_rgba: Optional[List[float]] = None,
    roughness: Optional[float] = None,
    metalness: Optional[float] = None,
    clearcoat: Optional[float] = None,
    clearcoat_roughness: Optional[float] = None,
    livery_image_bytes: Optional[bytes] = None,
    livery_filename: str = "custom_livery.png",
    update_thumbnail: bool = False,
    env: Optional[AceEnvironment] = None,
) -> Dict[str, Any]:
    """Edit any PBR material (paint tint, metallic, roughness, clearcoat) or swap custom livery texture inside .kspkg."""
    env = env or detect_environment()
    pkg = env.mods_dir / f"{mod_id}.kspkg"
    if not pkg.is_file():
        raise FileNotFoundError(f"Enabled mod package not found: {pkg}")

    _ensure_backup(pkg, env.mods_dir)
    get_message_class("MaterialData", env.sdk_editor_exe or env.evo_game_exe)
    MaterialData = get_message_class("MaterialData")
    kr = KsPkgReader(pkg)
    if not kr.has(material_path):
        raise FileNotFoundError(f"Material not found inside {pkg.name}: {material_path}")

    md = MaterialData()
    md.ParseFromString(kr.read_bytes(material_path))
    overrides: Dict[str, Optional[bytes]] = {}

    if color_rgba is not None and len(color_rgba) >= 3:
        r, g, b = float(color_rgba[0]), float(color_rgba[1]), float(color_rgba[2])
        a = float(color_rgba[3]) if len(color_rgba) >= 4 else 1.0
        for key in ("Base_BaseColorTint", "Base_PaintColor", "colour"):
            if key in md.variables or key == "Base_BaseColorTint":
                _set_var_vec4(md, key, r, g, b, a)
        # If no texture was bound or user explicitly applies solid paint color on body paint, also update Base_Color
        if "Base_Color" in md.variables:
            _set_var_vec4(md, "Base_Color", r, g, b, a)

    if roughness is not None:
        rv = max(0.02, min(1.0, float(roughness)))
        for key in ("Base_Roughness", "ksRoughness", "Roughness"):
            _set_var_float(md, key, rv)
    if metalness is not None:
        mv = max(0.0, min(1.0, float(metalness)))
        for key in ("Base_Metalness", "ksMetalness", "Metalness"):
            _set_var_float(md, key, mv)
    if clearcoat is not None:
        cv = max(0.0, min(1.0, float(clearcoat)))
        for key in ("ClearCoat_Weight", "Base_ClearCoatWeight"):
            _set_var_float(md, key, cv)
    if clearcoat_roughness is not None:
        crv = max(0.01, min(1.0, float(clearcoat_roughness)))
        for key in ("ClearCoat_Roughness", "Base_ClearCoatRoughness"):
            _set_var_float(md, key, crv)

    if livery_image_bytes:
        car_root = _find_car_root(kr, mod_id)
        ct = convert_raw_texture(livery_image_bytes, is_srgb=True, max_dim=2048, source_name=livery_filename)
        tex_stem = sanitize_name(f"livery_{Path(livery_filename).stem}", max_len=44)
        tp = f"{car_root}\\textures\\{tex_stem}.texture"
        overrides[tp] = ct.texture_meta_bytes
        overrides[tp[:-8] + ".texturemips"] = ct.texture_mips_bytes
        _set_res(md, "Base_BaseColorMap", tp, 0)
        _set_res(md, "txDiffuse", tp, 0)
        if update_thumbnail:
            thumb_ct = make_car_thumbnail_texture(livery_image_bytes, size=1024, source_name=livery_filename)
            cname = Path(car_root).name
            th_stem = f"{cname}-preset_mech_1-preset_visual_1"
            overrides[f"{car_root}\\generated\\thumbnails\\{th_stem}.texture"] = thumb_ct.texture_meta_bytes
            overrides[f"{car_root}\\generated\\thumbnails\\{th_stem}.texturemips"] = thumb_ct.texture_mips_bytes

    overrides[material_path] = md.SerializeToString()
    _repack_kspkg_with_overrides(pkg, overrides)
    return inspect_car_workshop(mod_id, env=env)


def clone_car_variant(
    src_mod_id: str,
    new_mod_id: str,
    new_display_name: str,
    env: Optional[AceEnvironment] = None,
) -> Dict[str, Any]:
    """Clone an existing car mod into an independent variant package (for Stock vs Tuned / Custom Livery side-by-side)."""
    env = env or detect_environment()
    src_pkg = env.mods_dir / f"{src_mod_id}.kspkg"
    if not src_pkg.is_file():
        raise FileNotFoundError(f"Source mod not found: {src_pkg}")
    clean_id = re.sub(r"[^a-z0-9_]", "_", new_mod_id.lower()).strip("_")
    if not clean_id or clean_id == src_mod_id:
        raise ValueError("New variant ID must be a distinct non-empty alphanumeric slug.")
    dst_pkg = env.mods_dir / f"{clean_id}.kspkg"
    if dst_pkg.exists():
        raise FileExistsError(f"Target variant already exists: {clean_id}")

    get_message_class("CarData", env.sdk_editor_exe or env.evo_game_exe)
    ModContent = get_message_class("ModdedCarContentData")

    kr = KsPkgReader(src_pkg)
    src_root = _find_car_root(kr, src_mod_id)
    old_name = Path(src_root).name
    dst_root = f"content\\cars\\{clean_id}"

    # Safely remap internal paths & filenames referencing old_name -> clean_id
    old_prefix_b = src_root.encode("utf-8")
    new_prefix_b = dst_root.encode("utf-8")

    # Note: Protobuf length-delimited strings cannot be raw-byte replaced unless lengths match,
    # so for full binary safety we clone via re-pathing entries AND updating protobuf string fields!
    def _remap_proto_strings(msg) -> None:
        for fd, val in msg.ListFields():
            if fd.type == fd.TYPE_STRING:
                if fd.is_repeated:
                    for i in range(len(val)):
                        if old_name in val[i]:
                            val[i] = val[i].replace(old_name, clean_id)
                else:
                    if old_name in val:
                        setattr(msg, fd.name, val.replace(old_name, clean_id))
            elif fd.type == fd.TYPE_MESSAGE:
                if fd.is_repeated:
                    if fd.message_type.GetOptions().map_entry:
                        vfd = fd.message_type.fields_by_name.get("value")
                        for mk in list(val.keys()):
                            if vfd is not None and vfd.type == fd.TYPE_STRING:
                                if old_name in val[mk]:
                                    val[mk] = val[mk].replace(old_name, clean_id)
                            elif vfd is not None and vfd.type == fd.TYPE_MESSAGE:
                                _remap_proto_strings(val[mk])
                    else:
                        for item in val:
                            _remap_proto_strings(item)
                else:
                    _remap_proto_strings(val)

    # Map file extensions to their official protobuf message class for lossless string path remapping
    ext_to_msg = {
        ".moddedcarcontent": "ModdedCarContentData",
        ".actor": "ActorData",
        ".scene": "SceneData",
        ".material": "MaterialData",
        ".mesh": "MeshData",
        ".car": "CarData",
        ".carengine": "EngineData",
        ".carfinalstate": "CarFinalStateData",
        ".mechanicalcarpreset": "MechanicalCarPresetData",
        ".visualcarpreset": "VisualCarPresetData",
        ".cardesign": "CarDesignData",
        ".design": "DesignData",
        ".compatiblerim": "CompatibleRimData",
        ".rimmesh": "RimMeshData",
        ".compatibletyres": "CompatibleTyresData",
        ".tyremesh": "TyreMeshData",
    }

    writer = KsPkgWriter()
    for ent in kr._entries.values():
        new_path = ent.path.replace(old_name, clean_id)
        raw = kr.read_bytes(ent.path)
        ext = Path(ent.path).suffix.lower()
        msg_name = ext_to_msg.get(ext)
        if msg_name:
            try:
                cls = get_message_class(msg_name)
                m = cls()
                m.ParseFromString(raw)
                _remap_proto_strings(m)
                if ext == ".moddedcarcontent":
                    m.display_name = new_display_name
                elif ext == ".car":
                    m.general.screenName = new_display_name
                raw = m.SerializeToString()
            except Exception:
                pass
        writer.add_bytes(new_path, raw)

    writer.write(dst_pkg)

    # Write companion .json
    src_json = env.mods_dir / f"{src_mod_id}.json"
    dst_json = env.mods_dir / f"{clean_id}.json"
    if src_json.is_file():
        jobj = json.loads(src_json.read_text(encoding="utf-8"))
        if jobj.get("cars"):
            jobj["cars"][0]["name"] = f"{clean_id}_preset_mech_1_preset_visual_1"
            jobj["cars"][0]["displayName"] = new_display_name
        dst_json.write_text(json.dumps(jobj, indent=2, ensure_ascii=False), encoding="utf-8")
    else:
        try:
            ListCarsResponse = get_message_class("ListCarsResponse")
            lcr = ListCarsResponse()
            ci = lcr.cars.add()
            ci.name = f"{clean_id}_preset_mech_1_preset_visual_1"
            ci.display_name = new_display_name
            dst_json.write_text(json_format.MessageToJson(lcr, always_print_fields_with_no_presence=True), encoding="utf-8")
        except KeyError:
            dst_json.write_text(
                json.dumps(
                    {"cars": [{"name": f"{clean_id}_preset_mech_1_preset_visual_1", "displayName": new_display_name, "performanceIndicator": 0.0, "property1": 0, "property2": 0, "property3": 0}]},
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

    return {"src_id": src_mod_id, "new_id": clean_id, "display_name": new_display_name, "kspkg_path": str(dst_pkg)}
