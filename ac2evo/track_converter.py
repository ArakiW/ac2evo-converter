"""Assetto Corsa (AC1) Track -> Assetto Corsa EVO 0.10.0 Official-Pipeline Track Converter.

Converts unencrypted AC1 tracks (single-layout or multi-layout folders / .zip archives) into
AC EVO 0.10.0 official track assets (.track, .scene, containers, spawnpoints, timelines,
AISplineData, track_limits splines, spatial static_meshes, UberMaterial PBR, 64KB tiled textures,
SVG/texture trackmaps & thumbnails), packed as official .kspkg + SDK Editor workspace +
non-destructive track-table registry overlay (`ac2evo_tracks_registry.kspkg`).
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import shutil
import struct
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

import numpy as np
from PIL import Image, ImageDraw

from . import __version__
from .ac1_reader import (
    Ac1Kn5,
    Ac1Material,
    Ac1Mesh,
    Ac1Node,
    Ac1ReadError,
    EncryptedModError,
    parse_float_str,
    parse_ini,
    parse_kn5_file,
    parse_vec3_str,
)
from .kspkg import (
    KSPKG_ENTRY_SIZE,
    KSPKG_MAX_PATH_LEN,
    KSPKG_TABLE_SIZE,
    KSPKG_XOR_KEY,
    KsPkgReader,
    KsPkgWriter,
    fnv1a64_utf16le_lower,
)
from .material_converter import (
    BLEND_ALPHA_BLEND,
    BLEND_ALPHA_TEST,
    BLEND_ALPHA_TO_COVERAGE,
    BLEND_OPAQUE,
    CULL_FRONT,
    CULL_NONE,
    _set_res,
    _set_var_float,
    _set_var_vec2,
    _set_var_vec4,
    sanitize_name,
)
from .mesh_converter import _LodAccumulator, _finalize_mesh_data
from .proto_loader import get_message_class
from .sdk_bridge import AceEnvironment, detect_environment
from .texture_converter import (
    convert_raw_texture,
    extract_alpha_mask_texture,
    is_flat_normal_map,
    make_car_thumbnail_texture,
    make_solid_texture,
)

# Built-in AC1 physics surface fallback table (matches standard AC1 surfaces.ini semantics)
_BUILTIN_AC1_SURFACES: Dict[str, Dict[str, float | bool | str]] = {
    "ROAD": {"grip": 1.00, "valid": True, "wall": False, "pit": False, "damping": 0.0, "dirt": 0.0, "vib_g": 0.0, "vib_l": 0.0},
    "TARMAC": {"grip": 0.99, "valid": True, "wall": False, "pit": False, "damping": 0.0, "dirt": 0.0, "vib_g": 0.0, "vib_l": 0.0},
    "ASPH": {"grip": 0.99, "valid": True, "wall": False, "pit": False, "damping": 0.0, "dirt": 0.0, "vib_g": 0.0, "vib_l": 0.0},
    "PIT": {"grip": 0.96, "valid": True, "wall": False, "pit": True, "damping": 0.0, "dirt": 0.02, "vib_g": 0.0, "vib_l": 0.0},
    "PITS": {"grip": 0.96, "valid": True, "wall": False, "pit": True, "damping": 0.0, "dirt": 0.02, "vib_g": 0.0, "vib_l": 0.0},
    "PITLANE": {"grip": 0.96, "valid": True, "wall": False, "pit": True, "damping": 0.0, "dirt": 0.02, "vib_g": 0.0, "vib_l": 0.0},
    "KERB": {"grip": 0.92, "valid": True, "wall": False, "pit": False, "damping": 0.0, "dirt": 0.0, "vib_g": 0.35, "vib_l": 0.45},
    "CURB": {"grip": 0.92, "valid": True, "wall": False, "pit": False, "damping": 0.0, "dirt": 0.0, "vib_g": 0.35, "vib_l": 0.45},
    "CONC": {"grip": 0.95, "valid": True, "wall": False, "pit": False, "damping": 0.0, "dirt": 0.01, "vib_g": 0.05, "vib_l": 0.5},
    "GRASS": {"grip": 0.62, "valid": False, "wall": False, "pit": False, "damping": 0.04, "dirt": 0.55, "vib_g": 0.15, "vib_l": 1.2},
    "SAND": {"grip": 0.52, "valid": False, "wall": False, "pit": False, "damping": 0.25, "dirt": 0.85, "vib_g": 0.20, "vib_l": 0.8},
    "GRAVEL": {"grip": 0.54, "valid": False, "wall": False, "pit": False, "damping": 0.22, "dirt": 0.80, "vib_g": 0.25, "vib_l": 0.7},
    "DIRT": {"grip": 0.68, "valid": False, "wall": False, "pit": False, "damping": 0.08, "dirt": 0.70, "vib_g": 0.18, "vib_l": 0.9},
    "ASTRO": {"grip": 0.80, "valid": False, "wall": False, "pit": False, "damping": 0.01, "dirt": 0.05, "vib_g": 0.05, "vib_l": 0.6},
    "WALL": {"grip": 1.00, "valid": True, "wall": True, "pit": False, "damping": 0.0, "dirt": 0.0, "vib_g": 0.0, "vib_l": 0.0},
    "OUT": {"grip": 0.85, "valid": False, "wall": False, "pit": False, "damping": 0.02, "dirt": 0.10, "vib_g": 0.0, "vib_l": 0.0},
}


@dataclass
class Ac1TrackLayoutInfo:
    layout_id: str          # "" for default layout, or subfolder name like "gp" / "magione_osrw"
    display_name: str
    country: str = ""
    city: str = ""
    length_m: int = 0
    pitboxes: int = 16
    models_ini: Optional[Path] = None
    surfaces_ini: Optional[Path] = None
    fast_lane_ai: Optional[Path] = None
    pit_lane_ai: Optional[Path] = None
    preview_png: Optional[Path] = None
    outline_png: Optional[Path] = None


@dataclass
class Ac1TrackSummary:
    track_id: str
    display_name: str
    country: str
    city: str
    length_m: int
    pitboxes: int
    root_dir: Path
    layouts: List[Ac1TrackLayoutInfo] = field(default_factory=list)
    preview_path: Optional[Path] = None
    outline_path: Optional[Path] = None


@dataclass
class Ac1AiSpline:
    points: np.ndarray        # (N, 3) float32 world XYZ
    distances: np.ndarray     # (N,) float32 cumulative distance in meters
    side_left: np.ndarray     # (N,) float32 meters to left track edge
    side_right: np.ndarray    # (N,) float32 meters to right track edge
    total_length_m: float
    is_closed: bool


@dataclass
class TrackConvertOptions:
    layout_id: Optional[str] = None
    custom_track_id: Optional[str] = None
    max_texture_size: int = 1024
    spatial_cell_m: float = 250.0
    install_to_mods: bool = True
    output_dir: Optional[Path] = None
    export_sdk_workspace: bool = False
    workspace_dir: Optional[Path] = None
    update_track_registry: bool = True
    enable_content_hook: bool = True


@dataclass
class TrackConversionResult:
    track_id: str
    display_name: str
    layout_name: str
    country: str
    length_m: int
    pitboxes: int
    grid_slots: int
    kspkg_path: Path
    meta_json_path: Path
    registry_kspkg_path: Optional[Path]
    workspace_path: Optional[Path]
    kspkg_size_mb: float
    total_files_packed: int
    mesh_chunks: int
    collider_chunks: int
    total_tris: int
    materials_count: int
    textures_count: int
    spline_points: int
    elapsed_sec: float
    hook_active: bool = False
    warnings: List[str] = field(default_factory=list)


def _deterministic_u64(seed: str) -> int:
    return int.from_bytes(hashlib.sha256(seed.encode("utf-8")).digest()[:8], "little") & ((1 << 63) - 1)


def _read_json_lenient(path: Path) -> Dict:
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    # Strip trailing commas common in AC1 mod ui_track.json files
    cleaned = re.sub(r",\s*([}\]])", r"\1", raw)
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _parse_int_lenient(val, default: int = 0) -> int:
    if val is None:
        return default
    m = re.search(r"(\d+)", str(val))
    return int(m.group(1)) if m else default


def _discover_track_layouts(track_dir: Path) -> List[Ac1TrackLayoutInfo]:
    """Discover all valid layouts in an AC1 track directory (root default + multi-layout subdirs)."""
    layouts: List[Ac1TrackLayoutInfo] = []
    ui_dir = track_dir / "ui"

    # Multi-layout tracks place ui/<layout>/ui_track.json + models_<layout>.ini
    sub_ui_jsons: List[Tuple[str, Path]] = []
    if ui_dir.is_dir():
        for sub in sorted(ui_dir.iterdir()):
            if sub.is_dir() and (sub / "ui_track.json").is_file():
                sub_ui_jsons.append((sub.name, sub / "ui_track.json"))
        if (ui_dir / "ui_track.json").is_file():
            sub_ui_jsons.insert(0, ("", ui_dir / "ui_track.json"))

    if not sub_ui_jsons:
        sub_ui_jsons = [("", ui_dir / "ui_track.json")]

    for lid, uj_path in sub_ui_jsons:
        info = _read_json_lenient(uj_path)
        name = str(info.get("name") or "").strip() or (
            f"{track_dir.name.replace('_', ' ').title()} ({lid})" if lid else track_dir.name.replace("_", " ").title()
        )
        country = str(info.get("country") or "").strip()
        city = str(info.get("city") or "").strip()
        length_m = _parse_int_lenient(info.get("length"), 0)
        pitboxes = max(1, _parse_int_lenient(info.get("pitboxes"), 16))

        if lid:
            models_ini = track_dir / f"models_{lid}.ini"
            if not models_ini.is_file():
                models_ini = track_dir / "models.ini"
            base_sub = track_dir / lid
            surf_ini = base_sub / "data" / "surfaces.ini"
            if not surf_ini.is_file():
                surf_ini = track_dir / "data" / "surfaces.ini"
            fl_ai = base_sub / "ai" / "fast_lane.ai"
            if not fl_ai.is_file():
                fl_ai = track_dir / "ai" / "fast_lane.ai"
            pl_ai = base_sub / "ai" / "pit_lane.ai"
            if not pl_ai.is_file():
                pl_ai = track_dir / "ai" / "pit_lane.ai"
            prev = ui_dir / lid / "preview.png"
            outl = ui_dir / lid / "outline.png"
        else:
            models_ini = track_dir / "models.ini"
            surf_ini = track_dir / "data" / "surfaces.ini"
            fl_ai = track_dir / "ai" / "fast_lane.ai"
            pl_ai = track_dir / "ai" / "pit_lane.ai"
            prev = ui_dir / "preview.png"
            outl = ui_dir / "outline.png"

        if not prev.is_file():
            for cand in (ui_dir / "preview.png", ui_dir / "preview.jpg", track_dir / "preview.png"):
                if cand.is_file():
                    prev = cand
                    break
        if not outl.is_file():
            for cand in (ui_dir / "outline.png", track_dir / "map.png"):
                if cand.is_file():
                    outl = cand
                    break

        layouts.append(
            Ac1TrackLayoutInfo(
                layout_id=lid,
                display_name=name,
                country=country,
                city=city,
                length_m=length_m,
                pitboxes=pitboxes,
                models_ini=models_ini if models_ini.is_file() else None,
                surfaces_ini=surf_ini if surf_ini.is_file() else None,
                fast_lane_ai=fl_ai if fl_ai.is_file() else None,
                pit_lane_ai=pl_ai if pl_ai.is_file() else None,
                preview_png=prev if prev.is_file() else None,
                outline_png=outl if outl.is_file() else None,
            )
        )
    return layouts


def inspect_ac1_track(track_dir: Path) -> Optional[Ac1TrackSummary]:
    if not track_dir.is_dir():
        return None
    # Must contain at least one .kn5 or models*.ini
    if not any(track_dir.glob("*.kn5")) and not any(track_dir.glob("models*.ini")):
        return None
    layouts = _discover_track_layouts(track_dir)
    if not layouts:
        return None
    main = layouts[0]
    return Ac1TrackSummary(
        track_id=track_dir.name,
        display_name=main.display_name,
        country=main.country,
        city=main.city,
        length_m=main.length_m,
        pitboxes=main.pitboxes,
        root_dir=track_dir,
        layouts=layouts,
        preview_path=main.preview_png,
        outline_path=main.outline_png,
    )


def list_ac1_tracks(ac1_dir: Optional[Path]) -> List[Ac1TrackSummary]:
    if not ac1_dir:
        return []
    tdir = ac1_dir / "content" / "tracks"
    if not tdir.is_dir():
        return []
    out: List[Ac1TrackSummary] = []
    for sub in sorted(tdir.iterdir(), key=lambda p: p.name.lower()):
        if not sub.is_dir():
            continue
        info = inspect_ac1_track(sub)
        if info is not None:
            out.append(info)
    return out


def read_ac1_ai_spline(ai_path: Optional[Path]) -> Optional[Ac1AiSpline]:
    """Read AC1 binary .ai spline file (fast_lane.ai / pit_lane.ai, format v7)."""
    if not ai_path or not ai_path.is_file():
        return None
    raw = ai_path.read_bytes()
    if len(raw) < 36:
        return None
    ver, count, _lap_time, _sample_cnt = struct.unpack_from("<iiii", raw, 0)
    if count < 4 or count > 200000 or 16 + count * 20 > len(raw):
        return None

    # Points block: count * (float x, float y, float z, float dist, int32 id) = 20 bytes/entry
    dt_pt = np.dtype([("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("dist", "<f4"), ("id", "<i4")])
    pts_arr = np.frombuffer(raw, dtype=dt_pt, count=count, offset=16)
    pts = np.stack([pts_arr["x"], pts_arr["y"], pts_arr["z"]], axis=1).astype(np.float32)
    dists = pts_arr["dist"].astype(np.float32).copy()

    if not np.all(np.isfinite(pts)):
        valid = np.all(np.isfinite(pts), axis=1)
        pts = pts[valid]
        dists = dists[valid]
        count = len(pts)
        if count < 4:
            return None

    # Detail block (18 floats = 72 bytes per point, preceded by 4-byte extraCount)
    side_l = np.full(count, 5.5, dtype=np.float32)
    side_r = np.full(count, 5.5, dtype=np.float32)
    detail_off = 16 + count * 20
    if detail_off + 4 <= len(raw):
        extra_cnt = struct.unpack_from("<i", raw, detail_off)[0]
        if extra_cnt == count and detail_off + 4 + count * 72 <= len(raw):
            extras = np.frombuffer(raw, dtype="<f4", count=count * 18, offset=detail_off + 4).reshape(count, 18)
            # AC1 AI detail floats: index 5 = sideLeft, index 6 = sideRight (meters)
            sl = extras[:, 5]
            sr = extras[:, 6]
            if np.all(np.isfinite(sl)) and np.all(np.isfinite(sr)) and float(np.median(sl)) > 0.5:
                side_l = np.clip(sl, 1.5, 25.0).astype(np.float32)
                side_r = np.clip(sr, 1.5, 25.0).astype(np.float32)

    seg_lens = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    total_len = float(seg_lens.sum())
    if float(dists[-1]) < 1.0:
        dists = np.concatenate([[0.0], np.cumsum(seg_lens)]).astype(np.float32)
    end_gap = float(np.linalg.norm(pts[-1] - pts[0]))
    is_closed = end_gap < max(40.0, total_len * 0.05)
    if is_closed:
        total_len += end_gap

    return Ac1AiSpline(
        points=pts,
        distances=dists,
        side_left=side_l,
        side_right=side_r,
        total_length_m=total_len,
        is_closed=is_closed,
    )


def _matrix_to_euler_deg(mat4: np.ndarray) -> Tuple[float, float, float]:
    """Extract AC EVO XYZ Euler rotation (degrees) from an AC1 KN5 4x4 row-vector transform."""
    r = np.asarray(mat4[:3, :3], dtype=np.float64)
    # Orthonormalize columns
    for i in range(3):
        n = float(np.linalg.norm(r[i]))
        if n > 1e-6:
            r[i] /= n
    # Row-vector forward vector is row 2 (+Z)
    fwd = r[2]
    yaw = math.degrees(math.atan2(float(fwd[0]), float(fwd[2])))
    pitch = math.degrees(math.asin(max(-1.0, min(1.0, float(-fwd[1])))))
    return (pitch, yaw, 0.0)


def _set_scene_transform(t_msg, pos=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0), scale=(1.0, 1.0, 1.0)) -> None:
    t_msg.position.x, t_msg.position.y, t_msg.position.z = float(pos[0]), float(pos[1]), float(pos[2])
    t_msg.rotation.x, t_msg.rotation.y, t_msg.rotation.z = float(rot[0]), float(rot[1]), float(rot[2])
    t_msg.scale.x, t_msg.scale.y, t_msg.scale.z = float(scale[0]), float(scale[1]), float(scale[2])


def _parse_surfaces(surfaces_ini: Optional[Path]) -> Dict[str, Dict[str, float | bool | str]]:
    """Build surface definition table from AC1 data/surfaces.ini + built-in AC1 defaults."""
    out = {k: dict(v) for k, v in _BUILTIN_AC1_SURFACES.items()}
    if surfaces_ini and surfaces_ini.is_file():
        ini = parse_ini(surfaces_ini.read_text(encoding="utf-8-sig", errors="replace"))
        for sec_k, sec in ini.items():
            if not sec_k.upper().startswith("SURFACE_"):
                continue
            key = (sec.get("KEY") or "").strip().upper()
            if not key:
                continue
            is_wall = "WALL" in key or "BARRIER" in key or "FENCE" in key
            out[key] = {
                "grip": max(0.35, min(1.25, parse_float_str(sec.get("FRICTION"), 0.98))),
                "valid": bool(parse_float_str(sec.get("IS_VALID_TRACK"), 1.0) >= 0.5),
                "wall": is_wall,
                "pit": bool(parse_float_str(sec.get("IS_PITLANE"), 0.0) >= 0.5) or ("PIT" in key),
                "damping": max(0.0, min(1.0, parse_float_str(sec.get("DAMPING"), 0.0))),
                "dirt": max(0.0, min(1.0, parse_float_str(sec.get("DIRT_ADDITIVE"), 0.0))),
                "sin_h": max(0.0, parse_float_str(sec.get("SIN_HEIGHT"), 0.0)),
                "sin_l": max(0.0, parse_float_str(sec.get("SIN_LENGTH"), 0.0)),
                "vib_g": max(0.0, parse_float_str(sec.get("VIBRATION_GAIN"), 0.0)),
                "vib_l": max(0.0, parse_float_str(sec.get("VIBRATION_LENGTH"), 0.0)),
            }
    return out


def _classify_track_mesh_surface(mesh_name: str, surface_keys: List[str]) -> Optional[str]:
    """Return surfaceId if mesh is an AC1 physics surface (numeric prefix >= 1 + KEY), else None.

    Matches official AC1 atoi() rules: leading-zero positive integers like `01ROAD`, `01PITS-VAL`,
    `02SAND`, `001WALL` ARE valid colliders, while literal `0` alone (e.g. `0_building`) is visual-only.
    Preserves hyphenated/alphanumeric surfaces.ini keys (`PITS-VAL`, `GRS-CUT-A`, `TARMAC-IMA`, etc.).
    """
    up = mesh_name.upper().strip()
    m = re.match(r"^(0*[1-9]\d*)([A-Z0-9_-]+)", up)
    if not m:
        return None
    rest = m.group(2)
    # Longest key match first so PITS-VAL / PITLANE beats PIT and TARMAC-IMA beats TARMAC
    for key in sorted(surface_keys, key=len, reverse=True):
        if rest.startswith(key):
            return key
    for fallback in (
        "ROAD", "TARMAC", "ASPH", "PITLANE", "PITS", "PIT",
        "KERB", "CURB", "CONC", "GRASS", "SAND", "GRAVEL", "DIRT", "ASTRO", "WALL", "OUT",
    ):
        if fallback in rest:
            return fallback
    return "ROAD"


_AC1_HIDDEN_LOCATOR_PREFIXES = (
    "AC_PIT_",
    "AC_START_",
    "AC_HOTLAP_START",
    "AC_TIME_",
    "AC_AB_START",
    "AC_AB_FINISH",
    "AC_AUDIO_",
)


def _is_ac1_hidden_visual_mesh(mesh_name: str) -> bool:
    """Return True for AC1 engine locator cubes / duplicate pit-crew LODs never rendered in-game."""
    up = mesh_name.upper().strip()
    if any(up.startswith(pref) for pref in _AC1_HIDDEN_LOCATOR_PREFIXES):
        return True
    if up.startswith("AC_CREW_") and "_LODB" in up:
        return True
    return False


def _is_coplanar_road_decal(mesh: Ac1Mesh, mat: Optional[Ac1Material]) -> bool:
    """Return True for AC1 road grooves, skidmarks, scratches and depth-write-off ground overlays."""
    if mat is None:
        return False
    if mat.depth_mode != 0:
        return True
    if mat.blend_mode == 1:
        hint = f"{mesh.name} {mat.name} {mat.shader}".lower()
        if any(k in hint for k in ("groove", "skid", "scratch", "rubber", "decal", "tiremark", "tyremark", "road_line", "whiteline")):
            return True
    return False


def _transform_track_mesh(
    mesh: Ac1Mesh,
    extra_offset: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Transform AC1 track KN5 mesh to world space (no small-car clamp; supports km-scale circuits)."""
    empty = (
        np.zeros((0, 3), dtype=np.float32),
        np.zeros((0, 3), dtype=np.float32),
        np.zeros((0, 2), dtype=np.float32),
        np.zeros((0, 4), dtype=np.float32),
        np.zeros((0,), dtype=np.uint32),
    )
    if len(mesh.positions) < 3 or len(mesh.indices) < 3:
        return empty
    m = mesh.world_matrix
    if not np.all(np.isfinite(m)) or not np.all(np.isfinite(mesh.positions)):
        return empty

    rot = m[:3, :3]
    trans = m[3, :3] + extra_offset
    pos = mesh.positions @ rot + trans
    if not np.all(np.isfinite(pos)):
        return empty
    # Guard only against absurd NaN/corrupt multi-hundred-km coordinates
    if float(np.max(np.abs(pos))) > 100000.0:
        return empty

    det = float(np.linalg.det(rot))
    nmat = np.linalg.inv(rot).T if (math.isfinite(det) and abs(det) > 1e-8) else rot
    raw_nrm = np.where(np.isfinite(mesh.normals), mesh.normals, 0.0)
    nrm = raw_nrm @ nmat
    nrm = np.where(np.isfinite(nrm), nrm, 0.0)
    nlen = np.linalg.norm(nrm, axis=1, keepdims=True)
    nrm = np.where(nlen > 1e-6, nrm / np.maximum(nlen, 1e-6), np.array([0.0, 1.0, 0.0], dtype=np.float32))

    raw_tan = np.where(np.isfinite(mesh.tangents), mesh.tangents, 0.0)
    tan3 = raw_tan @ rot
    tan3 = np.where(np.isfinite(tan3), tan3, 0.0)
    tlen = np.linalg.norm(tan3, axis=1, keepdims=True)
    fb = np.cross(nrm, np.array([0.0, 1.0, 0.0], dtype=np.float32))
    fb_l = np.linalg.norm(fb, axis=1, keepdims=True)
    fb = np.where(fb_l > 1e-4, fb / np.maximum(fb_l, 1e-6), np.array([1.0, 0.0, 0.0], dtype=np.float32))
    tan3 = np.where(tlen > 1e-5, tan3 / np.maximum(tlen, 1e-6), fb)
    handedness = -1.0 if (not math.isfinite(det) or det >= 0.0) else 1.0
    tan4 = np.concatenate([tan3, np.full((len(tan3), 1), handedness, dtype=np.float32)], axis=1)

    uvs = np.where(np.isfinite(mesh.uvs), mesh.uvs, 0.0)
    indices = mesh.indices.copy()
    if math.isfinite(det) and det < 0.0:
        tri = indices.reshape(-1, 3)
        indices = np.ascontiguousarray(tri[:, [0, 2, 1]]).reshape(-1)
    return pos.astype(np.float32), nrm.astype(np.float32), uvs.astype(np.float32), tan4.astype(np.float32), indices.astype(np.uint32)


def _convert_track_materials(
    track_id: str,
    kn5_list: List[Ac1Kn5],
    max_tex_dim: int = 1024,
    used_mat_keys: Optional[Set[Tuple[int, int]]] = None,
) -> Tuple[Dict[str, bytes], Dict[Tuple[int, int], Tuple[str, str]], int, int]:
    """Convert all materials & textures across all loaded track KN5 files into ACE UberMaterial + 64KB textures."""
    MaterialData = get_message_class("MaterialData")
    track_root = f"content\\tracks\\{track_id}"
    files: Dict[str, bytes] = {}
    tex_cache: Dict[str, str] = {}
    mat_lookup: Dict[Tuple[int, int], Tuple[str, str]] = {}
    used_mat_names: Dict[str, int] = {}

    # Shared fallback neutral textures
    def _ensure_solid(key: str, rgba: Tuple[int, int, int, int], srgb: bool) -> str:
        if key not in tex_cache:
            ct = make_solid_texture(rgba, is_srgb=srgb, size=16)
            tp = f"{track_root}\\textures\\{key}.texture"
            files[tp] = ct.texture_meta_bytes
            files[tp[:-8] + ".texturemips"] = ct.texture_mips_bytes
            tex_cache[key] = tp
        return tex_cache[key]

    def _ensure_tex(raw_bytes: bytes, raw_name: str, is_srgb: bool, is_normal: bool = False) -> Optional[str]:
        stem = sanitize_name(Path(raw_name).stem, max_len=48)
        ckey = f"{stem}_{'s' if is_srgb else 'l'}{'n' if is_normal else ''}"
        if ckey in tex_cache:
            return tex_cache[ckey]
        try:
            ct = convert_raw_texture(
                raw_bytes,
                is_srgb=is_srgb,
                max_dim=max_tex_dim,
                source_name=raw_name,
            )
            tp = f"{track_root}\\textures\\{ckey}.texture"
            files[tp] = ct.texture_meta_bytes
            files[tp[:-8] + ".texturemips"] = ct.texture_mips_bytes
            tex_cache[ckey] = tp
            return tp
        except Exception:
            return None

    default_normal = _ensure_solid("_flat_normal", (128, 128, 255, 255), False)
    default_rough = _ensure_solid("_default_rough", (215, 215, 215, 255), False)

    # Combine all textures by lowercase name across KN5s so cross-file references resolve too
    global_tex_pool: Dict[str, bytes] = {}
    for kn5 in kn5_list:
        for tname, tobj in kn5.textures.items():
            if tobj.data:
                global_tex_pool.setdefault(tname.lower(), tobj.data)

    for ki, kn5 in enumerate(kn5_list):
        local_tex = {k.lower(): v.data for k, v in kn5.textures.items() if v.data}
        for mi, mat in enumerate(kn5.materials):
            if used_mat_keys is not None and (ki, mi) not in used_mat_keys:
                continue
            base_stem = sanitize_name(mat.name or f"tmat_{ki}_{mi}", max_len=44)
            cnt = used_mat_names.get(base_stem, 0)
            used_mat_names[base_stem] = cnt + 1
            m_stem = base_stem if cnt == 0 else f"{base_stem}_{cnt}"
            mat_path = f"{track_root}\\materials\\{m_stem}.material"

            sh = mat.shader.lower()
            nm = mat.name.lower()
            is_fence = any(k in nm or k in sh for k in ("fence", "net", "wire", "mesh_alpha"))
            is_foliage = any(
                k in nm or k in sh
                for k in ("kstree", "ksgrass", "bbgrass", "tree", "leaf", "leaves", "bush", "foliage", "grass_billboard", "hedge", "shrub")
            )
            is_alpha_blend = mat.blend_mode == 1 or "alpha" in sh or "transparent" in sh
            is_alpha_test = mat.alpha_tested or mat.blend_mode == 2 or is_foliage or is_fence

            def _lookup_slot(*slots: str) -> Tuple[Optional[str], Optional[bytes]]:
                for s in slots:
                    tname = mat.textures.get(s)
                    if not tname:
                        # case-insensitive slot lookup
                        sl = s.lower()
                        for tk, tv in mat.textures.items():
                            if tk.lower() == sl:
                                tname = tv
                                break
                    if tname:
                        raw = local_tex.get(tname.lower()) or global_tex_pool.get(tname.lower())
                        if raw:
                            return tname, raw
                return None, None

            # Never use RGB splatmap txMask as visible BaseColorMap!
            diff_name, diff_raw = _lookup_slot("txDiffuse", "txDetail", "txDetailR")
            nrm_name, nrm_raw = _lookup_slot("txNormal", "txNormalDetail")
            maps_name, maps_raw = _lookup_slot("txMaps", "txRoughness")

            albedo_tp = (
                _ensure_tex(diff_raw, diff_name, is_srgb=True) if (diff_raw and diff_name) else None
            ) or _ensure_solid("_grey_albedo", (150, 150, 150, 255), True)
            normal_tp = default_normal
            has_nrm = False
            if nrm_raw and nrm_name and not is_flat_normal_map(nrm_raw):
                ntp = _ensure_tex(nrm_raw, nrm_name, is_srgb=False, is_normal=True)
                if ntp:
                    normal_tp = ntp
                    has_nrm = True

            rough_tp = default_rough
            if maps_raw and maps_name:
                rtp = _ensure_tex(maps_raw, maps_name, is_srgb=False)
                if rtp:
                    rough_tp = rtp

            md = MaterialData()
            md.materialType = "Fence" if is_fence else "UberMaterial"
            if is_alpha_test:
                md.blendMode = BLEND_ALPHA_TO_COVERAGE if is_foliage else BLEND_ALPHA_TEST
            elif is_alpha_blend:
                md.blendMode = BLEND_ALPHA_BLEND
            else:
                md.blendMode = BLEND_OPAQUE
            md.cullMode = CULL_NONE if (is_foliage or is_fence) else CULL_FRONT

            _set_res(md, "Base_BaseColorMap", albedo_tp, 0)
            _set_res(md, "txDiffuse", albedo_tp, 0)
            _set_res(md, "Base_NormalMap", normal_tp, 0)
            _set_res(md, "NormalMap", normal_tp, 0)
            _set_res(md, "txNormal", normal_tp, 0)
            _set_res(md, "Base_RoughnessMap", rough_tp, 0)
            _set_res(md, "RoughnessMap", rough_tp, 0)
            _set_res(md, "txRoughness", rough_tp, 0)

            # Extract alpha opacity mask when material uses alpha cut/blend
            has_opac = False
            if (is_alpha_test or is_alpha_blend) and diff_raw and diff_name:
                op_key = f"{sanitize_name(Path(diff_name).stem, 44)}_opac"
                if op_key in tex_cache:
                    op_tp = tex_cache[op_key]
                    has_opac = True
                else:
                    try:
                        octex = extract_alpha_mask_texture(diff_raw, max_dim=max_tex_dim)
                        if octex is not None:
                            op_tp = f"{track_root}\\textures\\{op_key}.texture"
                            files[op_tp] = octex.texture_meta_bytes
                            files[op_tp[:-8] + ".texturemips"] = octex.texture_mips_bytes
                            tex_cache[op_key] = op_tp
                            has_opac = True
                    except Exception:
                        pass
                if has_opac:
                    _set_res(md, "Base_OpacityMap", op_tp, 0)
                    _set_res(md, "OpacityMap", op_tp, 0)

            _set_var_float(md, "Reflectance", 0.45)
            _set_var_float(md, "Base_Reflectance", 0.45)
            _set_var_float(md, "ksRoughness", 0.78 if not is_fence else 0.55)
            _set_var_float(md, "ksMetalness", 0.15 if is_fence else 0.0)
            _set_var_float(md, "Base_Metalness", 0.15 if is_fence else 0.0)
            _set_var_float(md, "HasNormalMap", 1.0 if has_nrm else 0.0)
            _set_var_float(md, "ksHasNormalMap", 1.0 if has_nrm else 0.0)
            _set_var_float(md, "Base_NormalScale", 0.85 if has_nrm else 0.0)
            _set_var_float(md, "ksNormalScale", 0.85 if has_nrm else 0.0)
            _set_var_float(md, "ksHasRoughnessMap", 1.0)
            _set_var_float(md, "Base_HasOpacityMap", 1.0 if has_opac else 0.0)
            _set_var_float(md, "ksTransparancy", 1.0)
            _set_var_vec2(md, "UVscale", 1.0, 1.0)
            _set_var_vec2(md, "Base_UVscale", 1.0, 1.0)
            _set_var_vec4(md, "Base_EmissiveColor", 0.0, 0.0, 0.0, 1.0)

            files[mat_path] = md.SerializeToString()
            mat_lookup[(ki, mi)] = (m_stem.upper(), mat_path)

    mat_count = sum(1 for k in files if k.endswith(".material"))
    tex_count = sum(1 for k in files if k.endswith(".texture"))
    return files, mat_lookup, mat_count, tex_count


def _build_ai_spline_proto(spline: Ac1AiSpline, layout_path: str) -> bytes:
    """Serialize an AC1 AI spline into AC EVO 0.10.0 AISplineData (.aisplinedata)."""
    AISplineData = get_message_class("AISplineData")
    msg = AISplineData()
    msg.layout_path = layout_path
    msg.recorded_half_car_width = 1.0
    msg.spline_data.is_closed = spline.is_closed
    msg.spline_data.length = float(spline.total_length_m)
    msg.camber_signs_repaired = True

    pts = spline.points
    n = len(pts)
    for i in range(n):
        p = pts[i]
        p_next = pts[(i + 1) % n] if spline.is_closed else pts[min(n - 1, i + 1)]
        p_prev = pts[(i - 1) % n] if spline.is_closed else pts[max(0, i - 1)]
        dv = p_next - p_prev
        dlen = float(np.linalg.norm(dv))
        fwd = dv / dlen if dlen > 1e-5 else np.array([0.0, 0.0, 1.0], dtype=np.float32)

        sp_pt = msg.spline_data.points.add()
        sp_pt.point.x, sp_pt.point.y, sp_pt.point.z = float(p[0]), float(p[1]), float(p[2])
        sp_pt.point_length = float(spline.distances[i])

        pl = msg.payloads.add()
        pl.speedMS = 42.0
        pl.radius = 500.0
        pl.sides_0 = float(spline.side_left[i])
        pl.sides_1 = float(spline.side_right[i])
        pl.sides_with_curbs_0 = float(spline.side_left[i]) + 0.8
        pl.sides_with_curbs_1 = float(spline.side_right[i]) + 0.8
        pl.boundaries_0 = -1.0
        pl.boundaries_1 = -1.0
        pl.walls_0 = float(spline.side_left[i]) + 4.0
        pl.walls_1 = float(spline.side_right[i]) + 4.0
        pl.direction = 1.0
        pl.normal.x, pl.normal.y, pl.normal.z = 0.0, 1.0, 0.0
        pl.forwardVector.x, pl.forwardVector.y, pl.forwardVector.z = float(fwd[0]), float(fwd[1]), float(fwd[2])
        pl.length = float(np.linalg.norm(p_next - p))
        pl.gas = 0.85
        pl.grip = 0.98
        pl.grade = float(fwd[1])

    return msg.SerializeToString()


def _build_track_layout_bin(spline: Optional[Ac1AiSpline]) -> bytes:
    """Build compact binary .track_layout polyline matching official AC EVO layout_1.track_layout header."""
    if spline is None or len(spline.points) < 2:
        pts = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 100.0]], dtype=np.float32)
        dists = np.array([0.0, 100.0], dtype=np.float32)
    else:
        step = max(1, len(spline.points) // 250)
        pts = spline.points[::step]
        dists = spline.distances[::step]
    p0 = pts[0]
    p1 = pts[-1]
    buf = bytearray()
    buf += struct.pack("<I", 1)
    buf += struct.pack("<ffffff", float(p0[0]), float(p0[1]), float(p0[2]), float(p1[0]), float(p1[1]), float(p1[2]))
    buf += struct.pack("<II", 0, len(pts))
    for i in range(len(pts)):
        buf += struct.pack("<ffff", float(pts[i, 0]), float(pts[i, 1]), float(pts[i, 2]), float(dists[i]))
    return bytes(buf)


def _build_trackmap_svg_and_png(spline: Optional[Ac1AiSpline], outline_png: Optional[Path]) -> Tuple[bytes, bytes]:
    """Generate clean SVG + 512x512 RGBA PNG trackmap for AC EVO UI & ac2evo Studio."""
    if spline is not None and len(spline.points) >= 4:
        xz = spline.points[:, [0, 2]]
        mn = xz.min(axis=0)
        mx = xz.max(axis=0)
        span = max(float(mx[0] - mn[0]), float(mx[1] - mn[1]), 1.0)
        pad = 48.0
        scale = (512.0 - 2.0 * pad) / span
        ox = pad + (512.0 - 2.0 * pad - float(mx[0] - mn[0]) * scale) * 0.5
        oy = pad + (512.0 - 2.0 * pad - float(mx[1] - mn[1]) * scale) * 0.5

        step = max(1, len(xz) // 240)
        coords = [(ox + float(p[0] - mn[0]) * scale, oy + float(p[1] - mn[1]) * scale) for p in xz[::step]]
        d_str = "M " + " L ".join(f"{x:.1f},{y:.1f}" for x, y in coords) + (" Z" if spline.is_closed else "")
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">\n'
            f'  <path d="{d_str}" fill="none" stroke="#FFFFFF" stroke-width="10" stroke-linecap="round" stroke-linejoin="round"/>\n'
            f'  <circle cx="{coords[0][0]:.1f}" cy="{coords[0][1]:.1f}" r="9" fill="#FF3B30"/>\n'
            "</svg>\n"
        ).encode("utf-8")

        img = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        pts_draw = coords + ([coords[0]] if spline.is_closed else [])
        draw.line(pts_draw, fill=(255, 255, 255, 255), width=10, joint="curve")
        x0, y0 = coords[0]
        draw.ellipse((x0 - 8, y0 - 8, x0 + 8, y0 + 8), fill=(255, 59, 48, 255))
        bio = io.BytesIO()
        img.save(bio, format="PNG")
        return svg, bio.getvalue()

    if outline_png and outline_png.is_file():
        png_bytes = outline_png.read_bytes()
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><circle cx="256" cy="256" r="180" fill="none" stroke="#FFF" stroke-width="12"/></svg>'
        return svg, png_bytes

    img = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((96, 96, 416, 416), outline=(255, 255, 255, 255), width=10)
    bio = io.BytesIO()
    img.save(bio, format="PNG")
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><circle cx="256" cy="256" r="160" fill="none" stroke="#FFF" stroke-width="10"/></svg>'
    return svg, bio.getvalue()


def _extract_ac1_empties(
    kn5_list: List[Ac1Kn5],
    offsets: List[np.ndarray],
) -> Dict[str, List[Tuple[str, Tuple[float, float, float], Tuple[float, float, float]]]]:
    """Extract AC_START_*, AC_PIT_*, AC_HOTLAP_START_*, AC_TIME_* empty transforms across KN5 files."""
    found: Dict[str, List[Tuple[str, Tuple[float, float, float], Tuple[float, float, float]]]] = {
        "grid": [],
        "pit": [],
        "hotlap": [],
        "time": [],
    }
    seen_keys: Set[Tuple[str, str]] = set()
    for kn5, off in zip(kn5_list, offsets):
        for node in kn5.nodes:
            up = node.name.upper().strip()
            if not up.startswith("AC_"):
                continue
            m = node.world_matrix
            if not np.all(np.isfinite(m)):
                continue
            p = m[3, :3] + off
            pos = (float(p[0]), float(p[1]), float(p[2]))
            rot = _matrix_to_euler_deg(m)
            kind: Optional[str] = None
            if up.startswith("AC_START_"):
                kind = "grid"
            elif up.startswith("AC_PIT_"):
                kind = "pit"
            elif up.startswith("AC_HOTLAP_START"):
                kind = "hotlap"
            elif up.startswith("AC_TIME_") or up.startswith("AC_AB_START") or up.startswith("AC_AB_FINISH"):
                kind = "time"
            if kind and (kind, up) not in seen_keys:
                seen_keys.add((kind, up))
                found[kind].append((up, pos, rot))

    def _num_key(item: Tuple[str, Tuple[float, float, float], Tuple[float, float, float]]) -> Tuple[int, str]:
        m = re.search(r"(\d+)", item[0])
        return (int(m.group(1)) if m else 9999, item[0])

    for k in found:
        found[k].sort(key=_num_key)
    return found


def _build_spawn_scene(
    kind: str,
    entries: List[Tuple[str, Tuple[float, float, float], Tuple[float, float, float]]],
    track_id: str,
) -> bytes:
    """Build official AC EVO spawnpoints_*.scene (Grid / Pit / Hotlap OnTrack)."""
    SceneData = get_message_class("SceneData")
    sc = SceneData()
    sc.tags.append("Start Pos")
    if kind == "hotlap":
        sc.tags.extend(["hotlap", "hotstint"])

    # Look up StartingPositionType enum dynamically from descriptor
    sa_tmp = sc.scene_actors.add()
    sp_enum = sa_tmp.actor.starting_position.DESCRIPTOR.fields_by_name["types"].enum_type
    sp_vals = {v.name: v.number for v in sp_enum.values}
    sc.scene_actors.pop()

    type_map = {
        "grid": sp_vals.get("StartingPositionType_Grid", 1),
        "pit": sp_vals.get("StartingPositionType_Pit", 2),
        "hotlap": sp_vals.get("StartingPositionType_OnTrack", 0),
    }
    t_val = type_map.get(kind, 0)

    for idx, (raw_name, pos, rot) in enumerate(entries):
        sa = sc.scene_actors.add()
        sa.name = f"starting_{kind}_{idx}"
        sa.enabled = True
        sa.tags.append("Start Pos")
        if kind == "hotlap":
            sa.tags.extend(["hotlap", "hotstint"])
        _set_scene_transform(sa.transform, pos=pos, rot=rot)
        sa.guid = _deterministic_u64(f"ac2evo:track:{track_id}:spawn:{kind}:{idx}:{raw_name}")
        sa.bounds.active_distance = 250.0
        sa.actor.starting_position.slot_number = idx + 1 if kind == "grid" else idx
        sa.actor.starting_position.types.append(t_val)
    return sc.SerializeToString()


def _build_layout_limits_scene(spline: Optional[Ac1AiSpline], track_id: str) -> bytes:
    """Build containers/layout_main.scene containing left & right track limits + ideal_line spline actors."""
    SceneData = get_message_class("SceneData")
    sc = SceneData()
    sc.tags.extend(["Spline", "center_spline", "ideal_line", "track_layout"])
    if spline is None or len(spline.points) < 4:
        return sc.SerializeToString()

    pts = spline.points
    n = len(pts)
    step = max(1, n // 300)
    idxs = list(range(0, n, step))

    def _add_spline_actor(name: str, tags: List[str], side_offset_sign: float) -> None:
        sa = sc.scene_actors.add()
        sa.name = name
        sa.enabled = True
        sa.tags.extend(tags)
        _set_scene_transform(sa.transform)
        sa.guid = _deterministic_u64(f"ac2evo:track:{track_id}:spline:{name}")
        sa.active_distance_override = 100000.0
        sdata = sa.actor.spline.data
        sdata.is_closed = spline.is_closed
        sdata.recorded_half_car_width = 1.0
        for i in idxs:
            p = pts[i]
            p_next = pts[(i + 1) % n] if spline.is_closed else pts[min(n - 1, i + 1)]
            fwd = p_next - p
            fl = float(np.linalg.norm(fwd))
            fwd = fwd / fl if fl > 1e-5 else np.array([0.0, 0.0, 1.0], dtype=np.float32)
            # Horizontal left normal in AC left-handed / Y-up space
            left = np.array([-fwd[2], 0.0, fwd[0]], dtype=np.float32)
            ll = float(np.linalg.norm(left))
            if ll > 1e-5:
                left /= ll
            off_m = float(spline.side_left[i]) if side_offset_sign > 0 else float(spline.side_right[i])
            wp = p + left * (side_offset_sign * off_m) if side_offset_sign != 0.0 else p
            nd = sdata.nodes.add()
            if hasattr(nd, "position"):
                nd.position.x, nd.position.y, nd.position.z = float(wp[0]), float(wp[1]), float(wp[2])
            elif hasattr(nd, "point"):
                nd.point.x, nd.point.y, nd.point.z = float(wp[0]), float(wp[1]), float(wp[2])

    _add_spline_actor("layout_main_track_limits_left", ["Spline", "track_limits_left"], +1.0)
    _add_spline_actor("layout_main_track_limits_right", ["Spline", "track_limits_right"], -1.0)
    _add_spline_actor("layout_main_center_spline", ["Spline", "center_spline", "ideal_line"], 0.0)
    return sc.SerializeToString()


def _build_timelines_scene(
    time_empties: List[Tuple[str, Tuple[float, float, float], Tuple[float, float, float]]],
    spline: Optional[Ac1AiSpline],
    track_id: str,
) -> bytes:
    """Build containers/timelines_main.scene from AC_TIME_*_L/R gates or spline start/finish."""
    SceneData = get_message_class("SceneData")
    sc = SceneData()
    sc.tags.append("Zone")

    # Group L/R pairs by prefix (AC_TIME_0, AC_TIME_1, AC_TIME_2, AC_AB_START, AC_AB_FINISH)
    pairs: Dict[str, Dict[str, Tuple[float, float, float]]] = {}
    for name, pos, _ in time_empties:
        if name.endswith("_L"):
            pairs.setdefault(name[:-2], {})["L"] = pos
        elif name.endswith("_R"):
            pairs.setdefault(name[:-2], {})["R"] = pos

    gates: List[Tuple[Tuple[float, float, float], Tuple[float, float, float]]] = []
    for key in sorted(pairs.keys()):
        d = pairs[key]
        if "L" in d and "R" in d:
            gates.append((d["L"], d["R"]))

    if not gates and spline is not None and len(spline.points) >= 3:
        p0 = spline.points[0]
        fwd = spline.points[1] - p0
        fl = float(np.linalg.norm(fwd))
        fwd = fwd / fl if fl > 1e-5 else np.array([0.0, 0.0, 1.0], dtype=np.float32)
        left = np.array([-fwd[2], 0.0, fwd[0]], dtype=np.float32)
        ll = float(np.linalg.norm(left))
        if ll > 1e-5:
            left /= ll
        w = max(8.0, float(spline.side_left[0] + spline.side_right[0]) * 0.6)
        p_l = p0 + left * w
        p_r = p0 - left * w
        gates.append(((float(p_l[0]), float(p_l[1]), float(p_l[2])), (float(p_r[0]), float(p_r[1]), float(p_r[2]))))

    if gates:
        sa = sc.scene_actors.add()
        sa.name = "timelines_layout_main"
        sa.enabled = True
        sa.tags.append("Zone")
        _set_scene_transform(sa.transform)
        sa.guid = _deterministic_u64(f"ac2evo:track:{track_id}:timelines")
        sa.active_distance_override = 1000.0
        for p_l, p_r in gates:
            g = sa.actor.zones.data.geometrics.add()
            t1 = g.points.add()
            _set_scene_transform(t1, pos=p_l)
            t2 = g.points.add()
            _set_scene_transform(t2, pos=p_r)
    return sc.SerializeToString()


_TRACK_TABLE_PATHS = (
    r"system\tracks.table",
    r"system\track_containers.table",
    r"system\track_layouts.table",
)
_TRACK_HOOK_SUFFIX = ".ac2evo_orig"


def _slug_ui_name(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")
    return s or "track"


def _is_evo_process_running() -> bool:
    if os.name != "nt":
        return False
    try:
        import subprocess

        cp = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq AssettoCorsaEVO.exe", "/NH"],
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="replace",
            timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "AssettoCorsaEVO.exe" in (cp.stdout or "")
    except Exception:
        return False


def _patch_kspkg_table_renames(pkg_path: Path, rename_map: Dict[str, str]) -> int:
    """In-place, 100% reversible path rename inside a .kspkg 64 MiB footer table (zero payload edits).

    Because active entries are kept strictly sorted by 64-bit FNV-1a hash, applying the inverse
    rename map restores the 64 MiB table bit-for-bit (identical SHA-256) to the original package.
    """
    norm_map = {k.replace("/", "\\").lower(): v.replace("/", "\\").lower() for k, v in rename_map.items()}
    sz = pkg_path.stat().st_size
    if sz < KSPKG_TABLE_SIZE:
        raise ValueError(f"{pkg_path}: invalid .kspkg size ({sz})")

    with open(pkg_path, "r+b") as f:
        f.seek(sz - KSPKG_TABLE_SIZE)
        raw = f.read(KSPKG_TABLE_SIZE)
        dec = bytearray((np.frombuffer(raw, dtype=np.uint64) ^ KSPKG_XOR_KEY).view(np.uint8).tobytes())

        entries: List[Tuple[int, bytearray]] = []
        changed = 0
        for pos in range(0, KSPKG_TABLE_SIZE, KSPKG_ENTRY_SIZE):
            if dec[pos] == 0:
                break
            plen = struct.unpack_from("<H", dec, pos + 230)[0]
            if plen == 0 or plen > KSPKG_MAX_PATH_LEN:
                break
            rec = bytearray(dec[pos : pos + KSPKG_ENTRY_SIZE])
            epath = rec[:plen].decode("utf-8", errors="replace").lower()
            h = struct.unpack_from("<Q", rec, 232)[0]
            if epath in norm_map:
                new_path = norm_map[epath]
                nb = new_path.encode("utf-8")
                if len(nb) > KSPKG_MAX_PATH_LEN:
                    raise ValueError(f"Renamed path too long: {new_path}")
                rec[0:228] = nb + b"\x00" * (228 - len(nb))
                struct.pack_into("<H", rec, 230, len(nb))
                h = fnv1a64_utf16le_lower(new_path)
                struct.pack_into("<Q", rec, 232, h)
                changed += 1
            entries.append((h, rec))

        if changed == 0:
            return 0

        entries.sort(key=lambda item: item[0])
        out_table = bytearray(KSPKG_TABLE_SIZE)
        for idx, (_h, rec) in enumerate(entries):
            base = idx * KSPKG_ENTRY_SIZE
            out_table[base : base + KSPKG_ENTRY_SIZE] = rec

        enc = (np.frombuffer(out_table, dtype=np.uint64) ^ KSPKG_XOR_KEY).tobytes()
        f.seek(sz - KSPKG_TABLE_SIZE)
        f.write(enc)
        f.flush()
        os.fsync(f.fileno())
        return changed


def is_track_registry_hook_active(env: Optional[AceEnvironment] = None, content_pkg: Optional[Path] = None) -> bool:
    """Return True when content.kspkg's 3 track tables are redirected to .ac2evo_orig so mods/ overrides win."""
    pkg = content_pkg or ((env.evo_content_kspkg if env else detect_environment().evo_content_kspkg))
    if not pkg or not pkg.is_file():
        return False
    try:
        kr = KsPkgReader(pkg)
        return kr.has(_TRACK_TABLE_PATHS[0] + _TRACK_HOOK_SUFFIX) and not kr.has(_TRACK_TABLE_PATHS[0])
    except Exception:
        return False


def enable_track_registry_hook(
    env: Optional[AceEnvironment] = None,
    content_pkg: Optional[Path] = None,
) -> Tuple[bool, str]:
    """Redirect content.kspkg's 3 track table paths to *.ac2evo_orig so AC EVO loads ac2evo_tracks_registry.kspkg.

    AC EVO 0.10.x mounts content.kspkg before Saved Games\\ACE\\mods\\*.kspkg and uses first-match
    binary search by path hash; without redirecting those 3 table entries, content.kspkg shadows
    every track registry overlay in mods/. Zero asset payloads are touched and restore is bit-exact.
    """
    pkg = content_pkg or ((env.evo_content_kspkg if env else detect_environment().evo_content_kspkg))
    if not pkg or not pkg.is_file():
        return False, "content.kspkg not found"
    if content_pkg is None and _is_evo_process_running():
        return False, "Assetto Corsa EVO is currently running; close the game before updating the track hook."
    if is_track_registry_hook_active(content_pkg=pkg):
        return True, "already_active"
    try:
        changed = _patch_kspkg_table_renames(pkg, {p: p + _TRACK_HOOK_SUFFIX for p in _TRACK_TABLE_PATHS})
        return (changed > 0), ("enabled" if changed > 0 else "no_matching_entries")
    except PermissionError as exc:
        return False, f"Permission denied modifying content.kspkg: {exc}"
    except Exception as exc:
        return False, str(exc)


def disable_track_registry_hook(
    env: Optional[AceEnvironment] = None,
    content_pkg: Optional[Path] = None,
) -> Tuple[bool, str]:
    """Restore content.kspkg's 3 track table entries bit-for-bit back to Steam vanilla state."""
    pkg = content_pkg or ((env.evo_content_kspkg if env else detect_environment().evo_content_kspkg))
    if not pkg or not pkg.is_file():
        return False, "content.kspkg not found"
    if content_pkg is None and _is_evo_process_running():
        return False, "Assetto Corsa EVO is currently running; close the game before restoring content.kspkg."
    if not is_track_registry_hook_active(content_pkg=pkg):
        return True, "already_vanilla"
    try:
        changed = _patch_kspkg_table_renames(pkg, {p + _TRACK_HOOK_SUFFIX: p for p in _TRACK_TABLE_PATHS})
        return (changed > 0), ("restored" if changed > 0 else "no_matching_entries")
    except PermissionError as exc:
        return False, f"Permission denied restoring content.kspkg: {exc}"
    except Exception as exc:
        return False, str(exc)


def _is_same_dir(a: Path, b: Optional[Path]) -> bool:
    if b is None:
        return False
    try:
        if os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b))):
            return True
        if a.exists() and b.exists():
            return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))
    except Exception:
        pass
    return False


def sync_track_registry_kspkg(
    mods_dir: Path,
    env: AceEnvironment,
    auto_hook: bool = True,
) -> Optional[Path]:
    """Build `ac2evo_tracks_registry.kspkg` merging vanilla content.kspkg tables + installed track mods.

    Reads every enabled `*.trackmod.json` in `mods_dir`, builds complete AC EVO 0.10.x table rows
    (`test_stage = Content_TestStage_LiveContent`, Base Layout + Race + Time Attack + Hotlap + Hotstint),
    and activates the reversible 3-entry `content.kspkg` table redirect hook when tracks are installed
    into the live `env.mods_dir` (or automatically restores vanilla `content.kspkg` when no custom tracks remain).
    """
    content_pkg = env.evo_content_kspkg
    if not content_pkg or not content_pkg.is_file():
        return None
    should_hook = bool(auto_hook and _is_same_dir(mods_dir, env.mods_dir))
    track_metas = sorted(mods_dir.glob("*.trackmod.json"))
    reg_path = mods_dir / "ac2evo_tracks_registry.kspkg"

    # Filter to metas whose .kspkg is actually enabled on disk
    active_metas: List[Tuple[Path, Dict]] = []
    for mp in track_metas:
        meta = _read_json_lenient(mp)
        tid = str(meta.get("track_id") or "").strip()
        if tid and (mods_dir / f"{tid}.kspkg").is_file():
            active_metas.append((mp, meta))

    if not active_metas:
        if reg_path.exists():
            reg_path.unlink(missing_ok=True)
        # Always restore vanilla content.kspkg when 0 track mods remain in live mods_dir!
        if should_hook and is_track_registry_hook_active(env):
            disable_track_registry_hook(env)
        return None

    get_message_class("TableData", env.sdk_editor_exe or env.evo_game_exe)
    TableData = get_message_class("TableData")
    kr = KsPkgReader(content_pkg)

    def _read_vanilla_table(base_path: str) -> bytes:
        orig_p = base_path + _TRACK_HOOK_SUFFIX
        if kr.has(orig_p):
            return kr.read_bytes(orig_p)
        return kr.read_bytes(base_path)

    tracks_td = TableData()
    tracks_td.ParseFromString(_read_vanilla_table(r"system\tracks.table"))
    containers_td = TableData()
    containers_td.ParseFromString(_read_vanilla_table(r"system\track_containers.table"))
    layouts_td = TableData()
    layouts_td.ParseFromString(_read_vanilla_table(r"system\track_layouts.table"))

    # Look up Content_TestStage_LiveContent (10) dynamically so release AC EVO never hides mod tracks!
    TCData = get_message_class("TrackContainersContentData")
    stage_enum = TCData.DESCRIPTOR.fields_by_name["test_stage"].enum_type
    live_stage = next((v.number for v in stage_enum.values if v.name == "Content_TestStage_LiveContent"), 10)

    vanilla_track_names = {ln.track_content.name.lower() for ln in tracks_td.preset.lines if ln.HasField("track_content")}
    registered_track_names = set(vanilla_track_names)
    next_backend_id = 5000

    for _mp, meta in active_metas:
        tid = str(meta.get("track_id") or "").strip()
        base_tname = str(meta.get("display_name") or tid)
        lname = str(meta.get("layout_name") or "Main")
        length_m = max(500, int(meta.get("length_m") or 2500))
        max_drv = max(2, int(meta.get("grid_slots") or meta.get("pitboxes") or 16))
        nation = (str(meta.get("country") or "ITA")[:3]).upper()
        t_root = f"content\\tracks\\{tid}"
        min_x = float(meta.get("bounds_min_x", -500.0))
        min_z = float(meta.get("bounds_min_z", -500.0))
        k_mult = max(100.0, float(meta.get("bounds_span", 1000.0)))

        # Disambiguate if display_name collides with a vanilla AC EVO track (e.g. Monza / Imola / Laguna Seca)
        # or another installed AC1 track package so AC EVO always loads the converted .scene!
        tname = base_tname
        if tname.lower() in registered_track_names:
            cand_ac1 = f"{base_tname} (AC1)"
            if cand_ac1.lower() not in registered_track_names:
                tname = cand_ac1
            else:
                tname = f"{base_tname} ({tid})"

        if tname.lower() not in registered_track_names:
            line = tracks_td.preset.lines.add()
            tc = line.track_content
            tc.name = tname
            tc.folder_path = t_root
            tc.file_path = f"{t_root}\\{tid}.scene"
            tc.track_data_path = f"{t_root}\\{tid}.track"
            tc.nation = nation
            tc.continent = "Europe"
            tc.coordinates.latitude = 45.6
            tc.coordinates.longitude = 9.28
            tc.timezone = 2  # TimeZone_Italy
            tc.is_release = True
            tc.is_testing_disabled = False
            registered_track_names.add(tname.lower())

        bid = next_backend_id
        next_backend_id += 1

        # Match official 5-row TrackContainersContentData layout (Monza / Imola / Brands Hatch):
        # 1. Base layout ("No Game Mode") — supplies track limits & timing gates
        base_line = containers_td.preset.lines.add()
        bc = base_line.track_containers_content
        bc.track_name = tname
        bc.layout_name = lname
        bc.event_name = "No Game Mode"
        bc.track_length = length_m
        bc.is_base_layout = True
        bc.test_stage = live_stage
        bc.ui_priority = 1
        bc.backend_id = bid
        bc.container_paths_to_add.extend(
            [
                f"{t_root}\\containers\\layout_main.scene",
                f"{t_root}\\containers\\timelines_main.scene",
            ]
        )

        # 2..5. Playable game mode rows (all marked Content_TestStage_LiveContent & sharing backend_id)
        mode_defs = (
            (f"{lname} Race", "is_instant_race", max_drv, ["spawnpoints_pitlane.scene", "spawnpoints_grid.scene"]),
            (f"{lname} Time Attack", "is_time_attack", max_drv, ["spawnpoints_pitlane.scene"]),
            (f"{lname} Hotlap", "is_hotlap", 1, ["spawnpoints_pitlane.scene", "spawnpoints_hotlap.scene"]),
            (f"{lname} Hotstint", "is_hot_stint", 1, ["spawnpoints_hotlap.scene", "spawnpoints_pitlane.scene"]),
        )
        for ev_name, mode_flag, drv_cnt, spawn_scenes in mode_defs:
            cline = containers_td.preset.lines.add()
            cc = cline.track_containers_content
            cc.track_name = tname
            cc.layout_name = lname
            cc.event_name = ev_name
            cc.track_length = length_m
            cc.max_drivers = drv_cnt
            cc.is_default = True
            cc.test_stage = live_stage
            cc.backend_id = bid
            if hasattr(cc, mode_flag):
                setattr(cc, mode_flag, True)
            cc.layout_image.margin = 10
            cc.layout_image.min_x = min_x
            cc.layout_image.min_y = min_z
            cc.layout_image.k_multiplier = k_mult
            cc.layout_image.offset_x = 0.0
            cc.container_paths_to_add.extend(f"{t_root}\\containers\\{sc_name}" for sc_name in spawn_scenes)

        lline = layouts_td.preset.lines.add()
        lc = lline.track_layout_content
        lc.track_name = tname
        lc.layout_name = lname
        lc.is_polesitter_on_left = True

    writer = KsPkgWriter()
    writer.add_bytes(r"system\tracks.table", tracks_td.SerializeToString())
    writer.add_bytes(r"system\track_containers.table", containers_td.SerializeToString())
    writer.add_bytes(r"system\track_layouts.table", layouts_td.SerializeToString())
    tmp_reg = reg_path.with_suffix(".kspkg.tmp")
    writer.write(tmp_reg)
    os.replace(tmp_reg, reg_path)

    # Activate reversible 3-entry content.kspkg redirect AFTER registry .kspkg is safely written
    # (only when installing to AC EVO's live mods directory, never for isolated/temp exports)!
    if should_hook:
        enable_track_registry_hook(env)
    return reg_path


def convert_ac1_track_to_evo(
    source_path: Path | str,
    options: Optional[TrackConvertOptions] = None,
    env: Optional[AceEnvironment] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> TrackConversionResult:
    """One-click end-to-end conversion of an AC1 track folder or .zip into an AC EVO 0.10.0 .kspkg track package."""
    t0 = time.perf_counter()
    opts = options or TrackConvertOptions()
    env = env or detect_environment()

    def report(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(pct, msg)

    src = Path(source_path)
    tmp_extract: Optional[Path] = None
    try:
        if src.is_file() and src.suffix.lower() == ".zip":
            report(4, f"Extracting track archive {src.name}...")
            tmp_extract = Path(tempfile.mkdtemp(prefix="ac2evo_track_"))
            with zipfile.ZipFile(src, "r") as zf:
                zf.extractall(tmp_extract)
            # Locate directory containing *.kn5 or models.ini
            found_dir = None
            for p in [tmp_extract] + [d for d in sorted(tmp_extract.rglob("*")) if d.is_dir()]:
                if any(p.glob("*.kn5")) or (p / "models.ini").is_file():
                    found_dir = p
                    break
            if found_dir is None:
                raise Ac1ReadError(f"No AC1 track (.kn5 / models.ini) found inside {src.name}")
            track_dir = found_dir
        elif src.is_dir():
            track_dir = src
        else:
            raise Ac1ReadError(f"Track source not found: {src}")

        report(8, "Loading official AC EVO track protobuf schemas...")
        get_message_class("TrackData", env.sdk_editor_exe or env.evo_game_exe)

        summary = inspect_ac1_track(track_dir)
        if summary is None:
            raise Ac1ReadError(f"Directory is not a valid AC1 track: {track_dir}")

        layout = summary.layouts[0]
        if opts.layout_id is not None:
            for ly in summary.layouts:
                if ly.layout_id.lower() == opts.layout_id.lower():
                    layout = ly
                    break

        raw_tid = opts.custom_track_id or (
            f"{summary.track_id}_{layout.layout_id}" if layout.layout_id else summary.track_id
        )
        track_id = re.sub(r"[^a-z0-9_]", "_", raw_tid.lower()).strip("_") or "converted_track"
        if len(track_id) > 48:
            track_id = f"{track_id[:39]}_{hashlib.sha1(track_id.encode('utf-8')).hexdigest()[:8]}"
        track_root = f"content\\tracks\\{track_id}"
        warnings: List[str] = []

        # 1. Determine KN5 files & offsets from models.ini (or all *.kn5)
        kn5_entries: List[Tuple[Path, np.ndarray]] = []
        if layout.models_ini and layout.models_ini.is_file():
            mini = parse_ini(layout.models_ini.read_text(encoding="utf-8-sig", errors="replace"))
            for sec_k in sorted(mini.keys()):
                if not sec_k.upper().startswith("MODEL_"):
                    continue
                sec = mini[sec_k]
                fname = (sec.get("FILE") or "").strip()
                if not fname:
                    continue
                kp = track_dir / fname
                if kp.is_file():
                    off = np.array(parse_vec3_str(sec.get("POSITION"), (0.0, 0.0, 0.0)), dtype=np.float32)
                    kn5_entries.append((kp, off))
        if not kn5_entries:
            for kp in sorted(track_dir.glob("*.kn5")):
                kn5_entries.append((kp, np.zeros(3, dtype=np.float32)))
        if not kn5_entries:
            raise Ac1ReadError(f"No .kn5 files found in track {track_dir}")

        report(16, f"Parsing {len(kn5_entries)} AC1 track KN5 model(s)...")
        kn5_list: List[Ac1Kn5] = []
        kn5_offsets: List[np.ndarray] = []
        for kp, off in kn5_entries:
            try:
                kn5_list.append(parse_kn5_file(kp, is_track=True))
                kn5_offsets.append(off)
            except EncryptedModError:
                raise
            except Exception as exc:
                warnings.append(f"Skipped KN5 {kp.name}: {exc}")
        if not kn5_list:
            raise Ac1ReadError("Failed to parse any KN5 files from track.")

        # 2. Surfaces & AI splines
        report(26, "Parsing track surfaces, AI racing line & pitlane splines...")
        surfaces = _parse_surfaces(layout.surfaces_ini)
        surface_keys = list(surfaces.keys())
        fast_spline = read_ac1_ai_spline(layout.fast_lane_ai)
        pit_spline = read_ac1_ai_spline(layout.pit_lane_ai)
        if fast_spline is None:
            warnings.append("No fast_lane.ai found; synthesized fallback track center line.")

        # Pre-scan which (kn5_idx, mat_id) pairs are actually used by renderable meshes so dummy
        # collider-only materials (e.g. wall02 on 1.kn5) don't bloat VRAM or .kspkg size!
        renderable_mat_keys: Set[Tuple[int, int]] = set()
        for ki, kn5 in enumerate(kn5_list):
            for mesh in kn5.meshes:
                if len(mesh.positions) < 3 or len(mesh.indices) < 3:
                    continue
                if not mesh.visible or not mesh.renderable:
                    continue
                if _is_ac1_hidden_visual_mesh(mesh.name):
                    continue
                renderable_mat_keys.add((ki, mesh.material_id))

        # 3. Convert materials & textures (UberMaterial + 64KB linear-tiled .texturemips)
        report(36, "Converting track PBR materials & 64KB tiled textures...")
        pkg_files, mat_lookup, mat_count, tex_count = _convert_track_materials(
            track_id=track_id,
            kn5_list=kn5_list,
            max_tex_dim=opts.max_texture_size,
            used_mat_keys=renderable_mat_keys,
        )

        # 4. Partition track meshes into:
        #    (a) invisible physics-only surface colliders (`physics_only=True`, zero Z-fighting!)
        #    (b) visible + collidable surface chunks
        #    (c) visual scenery chunks
        report(54, "Partitioning 3D track geometry & physics surface colliders into spatial chunks...")
        cell_m = max(80.0, float(opts.spatial_cell_m))
        # (is_collider, is_physics_only, surface_id_or_vis, gx, gz) -> _LodAccumulator
        chunk_accs: Dict[Tuple[bool, bool, str, int, int], _LodAccumulator] = {}

        for ki, (kn5, off) in enumerate(zip(kn5_list, kn5_offsets)):
            for mesh in kn5.meshes:
                if len(mesh.positions) < 3 or len(mesh.indices) < 3:
                    continue
                surf_id = _classify_track_mesh_surface(mesh.name, surface_keys)
                is_col = surf_id is not None
                is_rend = bool(mesh.visible and mesh.renderable)
                # Skip invisible non-collidable helpers and AC1 engine locator cubes (AC_PIT_*, AC_START_*, etc.)
                if not is_col:
                    if not is_rend or _is_ac1_hidden_visual_mesh(mesh.name):
                        continue
                is_phys_only = bool(is_col and not is_rend)

                pos, nrm, uv, tan4, idx = _transform_track_mesh(mesh, off)
                if len(pos) < 3 or len(idx) < 3:
                    continue

                # Lift coplanar AC1 road decals (groove / skidmarks / depth_mode=1) by +1.5 cm along normal
                # so they never Z-fight against visual asphalt in AC EVO!
                if not is_col and 0 <= mesh.material_id < len(kn5.materials):
                    ac_mat = kn5.materials[mesh.material_id]
                    if _is_coplanar_road_decal(mesh, ac_mat) and float(np.mean(nrm[:, 1])) > 0.5:
                        pos = pos + nrm * np.float32(0.015)

                cx = float(pos[:, 0].mean())
                cz = float(pos[:, 2].mean())
                gx = int(math.floor(cx / cell_m))
                gz = int(math.floor(cz / cell_m))

                if is_phys_only:
                    # Match official Kunos physics_only colliders (box_phys_floor / box_wall_race)
                    bname, mat_path = (f"PHYS_{surf_id}", "editor/default.material")
                else:
                    bname, mat_path = mat_lookup.get((ki, mesh.material_id), ("TRACK_MAT", ""))
                    if not mat_path:
                        continue
                key = (is_col, is_phys_only, surf_id or "VIS", gx, gz)
                if key not in chunk_accs:
                    chunk_accs[key] = _LodAccumulator([])
                chunk_accs[key].add(bname, mat_path, pos, nrm, uv, tan4, idx)

        # Serialize spatial chunk .mesh files and collect scene static_mesh specs
        # (m_stem, m_rel, surf_id, is_physics_only, bmin, bmax)
        mesh_actors: List[Tuple[str, str, Optional[str], bool, Tuple[float, float, float], Tuple[float, float, float]]] = []
        total_tris = 0
        g_min = np.array([1e9, 1e9, 1e9], dtype=np.float32)
        g_max = np.array([-1e9, -1e9, -1e9], dtype=np.float32)
        collider_chunks = 0

        for idx_c, ((is_col, is_phys_only, tag, gx, gz), acc) in enumerate(sorted(chunk_accs.items())):
            if acc.is_empty:
                continue
            mbytes, _nv, nt, bmin, bmax = _finalize_mesh_data(
                [(0.0, acc)],
                is_collider=is_phys_only,
                use_full_precision_uvs=not is_phys_only,
                lod_out=None,
                is_ground=is_col and not is_phys_only,
            )
            total_tris += nt
            g_min = np.minimum(g_min, np.array(bmin, dtype=np.float32))
            g_max = np.maximum(g_max, np.array(bmax, dtype=np.float32))
            if is_phys_only:
                prefix = f"phys_{sanitize_name(tag.lower(), 20)}"
            elif is_col:
                prefix = f"col_{sanitize_name(tag.lower(), 20)}"
            else:
                prefix = "vis"
            m_stem = f"{prefix}_{idx_c:03d}"
            m_rel = f"{track_root}\\static_meshes\\{m_stem}.mesh"
            pkg_files[m_rel] = mbytes
            mesh_actors.append((m_stem, m_rel, tag if is_col else None, is_phys_only, bmin, bmax))
            if is_col:
                collider_chunks += 1

        if g_min[0] > 1e8:
            g_min = np.array([-250.0, 0.0, -250.0], dtype=np.float32)
            g_max = np.array([250.0, 50.0, 250.0], dtype=np.float32)

        # 5. Extract spawn points & timing gates (with spline fallback)
        report(72, "Building spawn grids, pitlane, timing zones, AI splines & track scene...")
        empties = _extract_ac1_empties(kn5_list, kn5_offsets)
        if not empties["grid"]:
            if fast_spline is not None and len(fast_spline.points) >= 4:
                p0 = fast_spline.points[0]
                fwd = fast_spline.points[1] - p0
                yaw = math.degrees(math.atan2(float(fwd[0]), float(fwd[2])))
                for gi in range(16):
                    row = gi // 2
                    side = -2.2 if (gi % 2 == 0) else 2.2
                    fl = max(1e-5, float(np.linalg.norm(fwd)))
                    fn = fwd / fl
                    lf = np.array([-fn[2], 0.0, fn[0]], dtype=np.float32)
                    gp = p0 - fn * (8.0 + row * 8.0) + lf * side + np.array([0.0, 0.25, 0.0], dtype=np.float32)
                    empties["grid"].append((f"AC_START_{gi}", (float(gp[0]), float(gp[1]), float(gp[2])), (0.0, yaw, 0.0)))
            else:
                empties["grid"].append(("AC_START_0", (0.0, 0.5, 0.0), (0.0, 0.0, 0.0)))
        if not empties["pit"]:
            empties["pit"] = [(f"AC_PIT_{i}", p, r) for i, (_, p, r) in enumerate(empties["grid"][:16])]
        if not empties["hotlap"]:
            empties["hotlap"] = [("AC_HOTLAP_START_0", empties["grid"][0][1], empties["grid"][0][2])]

        # Containers
        pkg_files[f"{track_root}\\containers\\spawnpoints_grid.scene"] = _build_spawn_scene("grid", empties["grid"], track_id)
        pkg_files[f"{track_root}\\containers\\spawnpoints_pitlane.scene"] = _build_spawn_scene("pit", empties["pit"], track_id)
        pkg_files[f"{track_root}\\containers\\spawnpoints_hotlap.scene"] = _build_spawn_scene("hotlap", empties["hotlap"], track_id)
        pkg_files[f"{track_root}\\containers\\layout_main.scene"] = _build_layout_limits_scene(fast_spline, track_id)
        pkg_files[f"{track_root}\\containers\\timelines_main.scene"] = _build_timelines_scene(empties["time"], fast_spline, track_id)

        # Layouts & AI Splines
        if fast_spline is not None:
            pkg_files[f"{track_root}\\layouts\\layout_main.ideal_line.aisplinedata"] = _build_ai_spline_proto(
                fast_spline, f"{track_root}\\containers\\layout_main"
            )
        if pit_spline is not None:
            pkg_files[f"{track_root}\\layouts\\layout_main.pitlane.aisplinedata"] = _build_ai_spline_proto(
                pit_spline, f"{track_root}\\containers\\layout_main"
            )
        elif fast_spline is not None:
            pkg_files[f"{track_root}\\layouts\\layout_main.pitlane.aisplinedata"] = _build_ai_spline_proto(
                fast_spline, f"{track_root}\\containers\\layout_main"
            )
        pkg_files[f"{track_root}\\layouts\\layout_1.track_layout"] = _build_track_layout_bin(fast_spline)

        # TrackData (.track)
        TrackData = get_message_class("TrackData")
        td = TrackData()
        center = 0.5 * (g_min + g_max)
        extent = float(np.linalg.norm(g_max - g_min))
        td.dynamicTrack.enabled = True
        td.dynamicTrack.baseGrip = 0.98
        td.dynamicTrack.track_center.x, td.dynamicTrack.track_center.y, td.dynamicTrack.track_center.z = (
            float(center[0]), float(center[1]), float(center[2])
        )
        td.dynamicTrack.track_extension_m = max(1500.0, extent * 1.35)
        td.track_altitude_m = max(0.0, float(center[1]))
        pkg_files[f"{track_root}\\{track_id}.track"] = td.SerializeToString()

        # Master Track SceneData (<track_id>.scene)
        SceneData = get_message_class("SceneData")
        sc = SceneData()
        sc.tags.extend(["Container", "GlobalIllumination Bounds", "Macro Irradiance Volume", "SMesh", "Surface Def", "Track Info", "Track Layout", "collidable"])

        # 5a. SurfaceDefinitionActorData
        sa_surf = sc.scene_actors.add()
        sa_surf.name = "Track Surfaces"
        sa_surf.enabled = True
        sa_surf.tags.append("Surface Def")
        _set_scene_transform(sa_surf.transform, pos=(float(center[0]), float(center[1]), float(center[2])))
        sa_surf.guid = _deterministic_u64(f"ac2evo:track:{track_id}:surfaces")
        sa_surf.active_distance_override = 100000.0
        col_cat_enum = (
            sa_surf.actor.surfaces.DESCRIPTOR.fields_by_name["SurfaceDefinitionData"]
            .message_type.fields_by_name["collisionCategory"]
            .enum_type
        )
        cc_vals = {v.name: v.number for v in col_cat_enum.values}
        cat_surface = cc_vals.get("ColliderCategorySurface", 0)
        cat_wall = cc_vals.get("ColliderCategoryWall", 1)
        for skey, sval in surfaces.items():
            sd = sa_surf.actor.surfaces.SurfaceDefinitionData.add()
            sd.surfaceId = skey
            sd.collisionCategory = cat_wall if sval.get("wall") else cat_surface
            sd.gripMod = float(sval.get("grip", 0.98))
            sd.isValidTrack = bool(sval.get("valid", True))
            sd.damping = float(sval.get("damping", 0.0))
            sd.dirtAdditiveK = float(sval.get("dirt", 0.0))
            sd.sinHeight = float(sval.get("sin_h", 0.0))
            sd.sinLength = float(sval.get("sin_l", 0.0))
            sd.vibrationGain = float(sval.get("vib_g", 0.0))
            sd.vibrationLength = float(sval.get("vib_l", 0.0))
            sd.wearMult = 1.05
            sd.frictionRain = -1.0
            sd.frictionRainGamma = 1.0

        # 5b. SceneTrackInfoActorData
        sa_info = sc.scene_actors.add()
        sa_info.name = "Track Info"
        sa_info.enabled = True
        sa_info.tags.append("Track Info")
        _set_scene_transform(sa_info.transform)
        sa_info.guid = _deterministic_u64(f"ac2evo:track:{track_id}:info")
        sa_info.active_distance_override = 100000.0
        sa_info.actor.track_info.sceneInfo.displayName = layout.display_name
        sa_info.actor.track_info.sceneInfo.coordinates.latitude = 45.6
        sa_info.actor.track_info.sceneInfo.coordinates.longitude = 9.28

        # 5c. Macro Irradiance Volume covering entire circuit
        sa_gi = sc.scene_actors.add()
        sa_gi.name = "Global Illumination Bounds"
        sa_gi.enabled = True
        sa_gi.tags.extend(["GlobalIllumination Bounds", "Macro Irradiance Volume"])
        span_xyz = np.maximum(g_max - g_min, np.array([200.0, 120.0, 200.0], dtype=np.float32))
        _set_scene_transform(
            sa_gi.transform,
            pos=(float(center[0]), float(center[1]), float(center[2])),
            scale=(float(span_xyz[0] * 0.65), float(span_xyz[1] * 1.5), float(span_xyz[2] * 0.65)),
        )
        sa_gi.guid = _deterministic_u64(f"ac2evo:track:{track_id}:macro_gi")
        sa_gi.active_distance_override = 100000.0
        sa_gi.actor.macro_irradiance_volume.SetInParent()

        # 5d. Track Layout Actor
        sa_tl = sc.scene_actors.add()
        sa_tl.name = "layout_1"
        sa_tl.enabled = True
        sa_tl.tags.append("Track Layout")
        _set_scene_transform(sa_tl.transform)
        sa_tl.guid = _deterministic_u64(f"ac2evo:track:{track_id}:layout_1")
        sa_tl.active_distance_override = 100000.0
        sa_tl.actor.track_layout.path = f"{track_root}\\layouts\\layout_1.track_layout"
        sa_tl.actor.track_layout.is_closed = fast_spline.is_closed if fast_spline else True
        if fast_spline is not None and len(fast_spline.points) >= 2:
            sp0, sp1 = fast_spline.points[0], fast_spline.points[-1]
            sa_tl.actor.track_layout.start_position.x, sa_tl.actor.track_layout.start_position.y, sa_tl.actor.track_layout.start_position.z = float(sp0[0]), float(sp0[1]), float(sp0[2])
            sa_tl.actor.track_layout.end_position.x, sa_tl.actor.track_layout.end_position.y, sa_tl.actor.track_layout.end_position.z = float(sp1[0]), float(sp1[1]), float(sp1[2])

        # 5e. StaticMesh actors (visual, visible+collidable, and invisible physics_only collider chunks)
        for m_stem, m_rel, surf_id, is_phys_only, bmin, bmax in mesh_actors:
            sa = sc.scene_actors.add()
            sa.name = m_stem
            sa.enabled = True
            sa.tags.append("SMesh")
            if is_phys_only:
                sa.tags.append("not_renderable")
            if surf_id:
                sa.tags.append("collidable")
            _set_scene_transform(sa.transform)
            sa.guid = _deterministic_u64(f"ac2evo:track:{track_id}:mesh:{m_stem}")
            sa.bounds.bounds_min.x, sa.bounds.bounds_min.y = float(bmin[0]), float(bmin[2])
            sa.bounds.bounds_max.x, sa.bounds.bounds_max.y = float(bmax[0]), float(bmax[2])
            sa.bounds.active_distance = 1200.0
            sa.active_distance_override = 100000.0
            sa.actor.static_mesh.mesh_path = m_rel
            if surf_id:
                sa.actor.static_mesh.surface_id = surf_id
                if is_phys_only:
                    sa.actor.static_mesh.physics_only = True
                sa.actor.static_mesh.collider.SetInParent()

        # 5f. Container references (default loaded layout + spawns + timelines)
        for cname in ("layout_main.scene", "spawnpoints_grid.scene", "spawnpoints_pitlane.scene", "spawnpoints_hotlap.scene", "timelines_main.scene"):
            sa_c = sc.scene_actors.add()
            sa_c.name = Path(cname).stem
            sa_c.enabled = True
            sa_c.tags.append("Container")
            _set_scene_transform(sa_c.transform)
            sa_c.guid = _deterministic_u64(f"ac2evo:track:{track_id}:container:{cname}")
            sa_c.active_distance_override = 100000.0
            sa_c.actor.container.scene_path = f"{track_root}\\containers\\{cname}"
            sa_c.actor.container.loaded_on_demand = False

        pkg_files[f"{track_root}\\{track_id}.scene"] = sc.SerializeToString()

        # 6. UI Track Thumbnail & Vector/PNG Track Map (emit official {track_slug}-{layout_slug}, AC1 disambiguated slug & {track_id}-main)
        report(84, "Generating UI trackmap SVG/texture & showroom thumbnail...")
        layout_label = layout.layout_id.upper() if layout.layout_id else "Main"
        l_slug = _slug_ui_name(layout_label)
        ui_slug = f"{_slug_ui_name(layout.display_name)}-{l_slug}"
        ui_slug_ac1 = f"{_slug_ui_name(layout.display_name + ' (AC1)')}-{l_slug}"
        ui_slugs = list(dict.fromkeys([ui_slug, ui_slug_ac1, f"{track_id}-main"]))

        svg_bytes, map_png_bytes = _build_trackmap_svg_and_png(fast_spline, layout.outline_png)
        tm_ct = convert_raw_texture(map_png_bytes, is_srgb=True, max_dim=512, source_name="trackmap.png")
        for sl in ui_slugs:
            pkg_files[f"uiresources\\images\\trackmaps\\{sl}.svg"] = svg_bytes
            pkg_files[f"uiresources\\images\\trackmaps\\{sl}.texture"] = tm_ct.texture_meta_bytes
            pkg_files[f"uiresources\\images\\trackmaps\\{sl}.texturemips"] = tm_ct.texture_mips_bytes

        if layout.preview_png and layout.preview_png.is_file():
            prev_ct = make_car_thumbnail_texture(layout.preview_png.read_bytes(), size=1024, source_name="preview.png")
            for sl in ui_slugs:
                pkg_files[f"uiresources\\images\\tracks\\{sl}.texture"] = prev_ct.texture_meta_bytes
                pkg_files[f"uiresources\\images\\tracks\\{sl}.texturemips"] = prev_ct.texture_mips_bytes

        # Optional unpacked official SDK Editor workspace
        workspace_path: Optional[Path] = None
        if opts.export_sdk_workspace:
            report(88, "Exporting unpacked SDK Editor track workspace...")
            ws_base = opts.workspace_dir or (env.mods_dir.parent.parent / "ACE-Modder" / "mods")
            workspace_path = ws_base
            for rel_p, raw in pkg_files.items():
                dest = ws_base / Path(rel_p)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw)

        # Pack official .kspkg + .trackmod.json descriptor
        out_dir = Path(opts.output_dir) if opts.output_dir is not None else env.mods_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        kspkg_path = out_dir / f"{track_id}.kspkg"
        meta_json_path = out_dir / f"{track_id}.trackmod.json"

        report(92, f"Packing official {kspkg_path.name} ({len(pkg_files)} assets)...")
        writer = KsPkgWriter()
        for rel_p, raw in pkg_files.items():
            writer.add_bytes(rel_p, raw)
        total_entries, total_bytes = writer.write(kspkg_path)

        length_m = layout.length_m or (int(round(fast_spline.total_length_m)) if fast_spline else 2500)
        if fast_spline is not None and len(fast_spline.points) >= 4:
            xz = fast_spline.points[:, [0, 2]]
            b_min_x = float(xz[:, 0].min())
            b_min_z = float(xz[:, 1].min())
            b_span = max(float(xz[:, 0].max() - b_min_x), float(xz[:, 1].max() - b_min_z), 100.0)
        else:
            b_min_x = float(g_min[0])
            b_min_z = float(g_min[2])
            b_span = max(float(g_max[0] - g_min[0]), float(g_max[2] - g_min[2]), 100.0)

        meta_obj = {
            "kind": "track",
            "track_id": track_id,
            "display_name": layout.display_name,
            "layout_name": layout_label,
            "country": layout.country or "Unknown",
            "city": layout.city,
            "length_m": length_m,
            "pitboxes": len(empties["pit"]),
            "grid_slots": len(empties["grid"]),
            "mesh_chunks": len(mesh_actors),
            "collider_chunks": collider_chunks,
            "total_tris": total_tris,
            "spline_points": len(fast_spline.points) if fast_spline else 0,
            "bounds_min_x": round(b_min_x, 3),
            "bounds_min_z": round(b_min_z, 3),
            "bounds_span": round(b_span, 3),
            "converter_version": __version__,
        }
        meta_json_path.write_text(json.dumps(meta_obj, indent=2, ensure_ascii=False), encoding="utf-8")

        registry_path: Optional[Path] = None
        hook_active = False
        if opts.update_track_registry:
            report(97, "Updating AC EVO track registry & content.kspkg track-table hook...")
            registry_path = sync_track_registry_kspkg(out_dir, env, auto_hook=opts.enable_content_hook)
            hook_active = is_track_registry_hook_active(env)
            if opts.enable_content_hook and _is_same_dir(out_dir, env.mods_dir) and not hook_active:
                warnings.append(
                    "Track registry .kspkg created, but content.kspkg track-table hook could not be enabled "
                    "(close AC EVO and click 'Sync Track Hook' so the game displays custom tracks)."
                )

        elapsed = time.perf_counter() - t0
        report(100, f"Track ready! {kspkg_path.name} ({round(total_bytes / (1024 * 1024), 2)} MB) in {elapsed:.1f}s")
        return TrackConversionResult(
            track_id=track_id,
            display_name=layout.display_name,
            layout_name=layout_label,
            country=layout.country or "Unknown",
            length_m=length_m,
            pitboxes=len(empties["pit"]),
            grid_slots=len(empties["grid"]),
            kspkg_path=kspkg_path,
            meta_json_path=meta_json_path,
            registry_kspkg_path=registry_path,
            workspace_path=workspace_path,
            kspkg_size_mb=round(total_bytes / (1024 * 1024), 2),
            total_files_packed=total_entries,
            mesh_chunks=len(mesh_actors),
            collider_chunks=collider_chunks,
            total_tris=total_tris,
            materials_count=mat_count,
            textures_count=tex_count,
            spline_points=len(fast_spline.points) if fast_spline else 0,
            elapsed_sec=round(elapsed, 2),
            hook_active=hook_active,
            warnings=warnings,
        )
    finally:
        if tmp_extract and tmp_extract.exists():
            shutil.rmtree(tmp_extract, ignore_errors=True)
