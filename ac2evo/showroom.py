"""Real-time 3D Showroom geometry, PBR material, wheel-hub & texture extractor for ac2evo Studio.

Builds compact zero-copy binary WebGL2 scene packages from:
  1. Installed AC EVO 0.10.0 `.kspkg` car mods (exterior + interior + 4 wheel hubs + rims + official tyres)
  2. Unconverted local AC1 car folders (`.kn5` + skin overrides) for instant pre-conversion 3D preview
"""
from __future__ import annotations

import io
import math
import re
import struct
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

from .ac1_reader import Ac1Kn5, Ac1Material, Ac1Mesh, EncryptedModError, parse_ini, parse_kn5_file
from .kspkg import KsPkgReader
from .proto_loader import get_message_class
from .sdk_bridge import AceEnvironment, detect_environment
from .texture_converter import _open_image_fast
from .workshop import _decode_texture_to_png_bytes, _find_car_root


@dataclass
class ShowroomScene:
    key: str
    manifest: Dict[str, Any]
    mesh_blob: bytes
    # Lazy texture decoders: list of (kind, payload) where payload yields PNG bytes
    texture_sources: List[Tuple[str, Any]] = field(default_factory=list)
    texture_cache: Dict[int, bytes] = field(default_factory=dict)
    created_at: float = field(default_factory=time.monotonic)


class ShowroomCache:
    """Thread-safe bounded LRU cache of extracted 3D scenes & decoded PNG textures."""

    def __init__(self, max_scenes: int = 4) -> None:
        self._max = max_scenes
        self._lock = threading.Lock()
        self._scenes: "OrderedDict[str, ShowroomScene]" = OrderedDict()

    def get(self, key: str) -> Optional[ShowroomScene]:
        with self._lock:
            sc = self._scenes.get(key)
            if sc is not None:
                self._scenes.move_to_end(key)
            return sc

    def put(self, scene: ShowroomScene) -> None:
        with self._lock:
            self._scenes[scene.key] = scene
            self._scenes.move_to_end(scene.key)
            while len(self._scenes) > self._max:
                self._scenes.popitem(last=False)

    def invalidate(self, prefix_or_id: str) -> None:
        with self._lock:
            dead = [k for k in self._scenes if prefix_or_id in k]
            for k in dead:
                self._scenes.pop(k, None)


def _decode_texture_pil(kr: KsPkgReader, tex_path: str, max_dim: int = 512) -> Optional[Image.Image]:
    png = _decode_texture_to_png_bytes(kr, tex_path, max_dim=max_dim)
    if not png:
        return None
    try:
        return Image.open(io.BytesIO(png)).convert("RGBA")
    except Exception:
        return None


def _decode_evo_texture_with_opacity(
    pkg_path: Path,
    base_tex_path: str,
    opacity_tex_path: str,
    env: AceEnvironment,
    max_dim: int = 512,
) -> Optional[bytes]:
    """Decode AC EVO BaseColor .texture (+ optional Base_OpacityMap alpha) to compact PNG bytes."""
    try:
        get_message_class("TextureMetadata", env.sdk_editor_exe or env.evo_game_exe)
        kr = KsPkgReader(pkg_path)
        img = _decode_texture_pil(kr, base_tex_path, max_dim=max_dim) if base_tex_path else None
        if img is None and env.evo_content_kspkg and env.evo_content_kspkg.is_file() and base_tex_path:
            kr_evo = KsPkgReader(env.evo_content_kspkg)
            img = _decode_texture_pil(kr_evo, base_tex_path, max_dim=max_dim)
        if img is None:
            return None

        if opacity_tex_path:
            op = _decode_texture_pil(kr, opacity_tex_path, max_dim=max_dim)
            if op is not None:
                if op.size != img.size:
                    op = op.resize(img.size, Image.Resampling.BILINEAR)
                r_ch = op.split()[0]
                img.putalpha(r_ch)

        bio = io.BytesIO()
        img.save(bio, format="PNG", optimize=True)
        return bio.getvalue()
    except Exception:
        return None


def _decode_raw_image_bytes_to_png(raw: bytes, max_dim: int = 512) -> Optional[bytes]:
    try:
        img = _open_image_fast(raw, target_max_dim=max_dim).convert("RGBA")
        if max(img.width, img.height) > max_dim:
            img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        bio = io.BytesIO()
        img.save(bio, format="PNG", optimize=True)
        return bio.getvalue()
    except Exception:
        return None


def get_showroom_texture_png(scene: ShowroomScene, idx: int, env: AceEnvironment) -> Optional[bytes]:
    if idx < 0 or idx >= len(scene.texture_sources):
        return None
    cached = scene.texture_cache.get(idx)
    if cached is not None:
        return cached
    kind, payload = scene.texture_sources[idx]
    data: Optional[bytes] = None
    if kind == "evo":
        pkg_path, base_tex, op_tex = payload
        data = _decode_evo_texture_with_opacity(pkg_path, base_tex, op_tex, env, max_dim=512)
    elif kind == "raw":
        data = _decode_raw_image_bytes_to_png(payload, max_dim=512)
    elif kind == "file":
        p = Path(payload)
        if p.is_file():
            data = _decode_raw_image_bytes_to_png(p.read_bytes(), max_dim=512)
    if data:
        scene.texture_cache[idx] = data
    return data


def _classify_evo_light_role(mat_name: str, mat_type: str, md: Any) -> Tuple[str, List[float]]:
    if mat_type != "VehicleLight":
        return ("", [0.0, 0.0, 0.0])
    nm = mat_name.lower()

    def _c(key: str, default: List[float]) -> List[float]:
        if key in md.variables:
            v = md.variables[key].asVector4
            if (v.x + v.y + v.z) > 0.05:
                return [round(float(v.x), 3), round(float(v.y), 3), round(float(v.z), 3)]
        return default

    if any(k in nm for k in ("brake", "stop")):
        return ("brake", _c("BrakeLightColor", [1.0, 0.04, 0.01]))
    if any(k in nm for k in ("rear", "tail", "rain", "fog")):
        return ("rear", _c("RearLightColor", [1.0, 0.05, 0.02]))
    if any(k in nm for k in ("drl", "day")):
        return ("drl", _c("DaylightColor", [0.92, 0.96, 1.0]))
    if any(k in nm for k in ("ind", "turn", "blink")):
        return ("blink", _c("FrontIndicatorColor", [1.0, 0.42, 0.02]))
    return ("head", _c("LowBeamColor", [1.0, 0.97, 0.90]))


def _parse_evo_material(
    kr: KsPkgReader,
    kr_evo: Optional[KsPkgReader],
    mat_path: str,
    pkg_path: Path,
    tex_map: Dict[Tuple[str, str], int],
    tex_sources: List[Tuple[str, Any]],
) -> Dict[str, Any]:
    MaterialData = get_message_class("MaterialData")
    name = Path(mat_path).stem if mat_path else "default"
    raw = None
    src_pkg = pkg_path
    if mat_path and kr.has(mat_path):
        raw = kr.read_bytes(mat_path)
    elif mat_path and kr_evo is not None and kr_evo.has(mat_path):
        raw = kr_evo.read_bytes(mat_path)
        src_pkg = kr_evo.path

    if raw is None:
        return {
            "name": name,
            "path": mat_path,
            "type": "UberVehicleMaterial",
            "color": [0.55, 0.58, 0.62, 1.0],
            "roughness": 0.42,
            "metalness": 0.15,
            "clearcoat": 0.0,
            "alpha_mode": "opaque",
            "double_sided": False,
            "tex_idx": None,
            "light_role": "",
            "light_color": [0.0, 0.0, 0.0],
        }

    md = MaterialData()
    md.ParseFromString(raw)
    mtype = md.materialType or "UberVehicleMaterial"
    blend = int(md.blendMode)

    def _fvar(keys: Tuple[str, ...], default: float) -> float:
        for k in keys:
            if k in md.variables and md.variables[k].WhichOneof("value") == "asFloat":
                return float(md.variables[k].asFloat)
        return default

    def _cvar(keys: Tuple[str, ...], default: Tuple[float, float, float, float]) -> List[float]:
        for k in keys:
            if k in md.variables and md.variables[k].WhichOneof("value") == "asVector4":
                v = md.variables[k].asVector4
                if (v.x + v.y + v.z) > 1e-4 or v.w > 1e-4:
                    return [
                        round(max(0.0, min(1.0, float(v.x))), 3),
                        round(max(0.0, min(1.0, float(v.y))), 3),
                        round(max(0.0, min(1.0, float(v.z))), 3),
                        round(max(0.0, min(1.0, float(v.w) if v.w > 1e-4 else 1.0)), 3),
                    ]
        return list(default)

    # Prefer explicit user/paint tint if present, else Base_Basecolor / Basecolor
    color = _cvar(
        ("Base_BaseColorTint", "Base_PaintColor", "colour", "Base_Basecolor", "Basecolor", "ksBaseColor"),
        (0.82, 0.84, 0.86, 1.0),
    )

    has_r_map = "Base_RoughnessMap" in md.resources and bool(md.resources["Base_RoughnessMap"].texture)
    has_m_map = "Base_MetalnessMap" in md.resources and bool(md.resources["Base_MetalnessMap"].texture)
    # When a map is bound, AC EVO sets Base_Roughness=1.0 multiplier while ksRoughness stores the real scalar
    if has_r_map:
        roughness = _fvar(("ksRoughness", "Roughness", "Base_Roughness"), 0.35)
    else:
        roughness = _fvar(("Base_Roughness", "ksRoughness", "Roughness"), 0.35)
    if has_m_map:
        metalness = _fvar(("ksMetalness", "Metalness", "Base_Metalness"), 0.15)
    else:
        metalness = _fvar(("Base_Metalness", "ksMetalness", "Metalness"), 0.15)
    clearcoat = _fvar(("ClearCoat_Weight", "Base_ClearCoatWeight", "ClearCoat"), 0.0)

    # Detect car paint heuristic for glossy automotive clearcoat look when not explicitly set
    lname = name.lower()
    if clearcoat <= 0.01 and any(k in lname for k in ("skin", "paint", "body", "carpaint", "livery")):
        if roughness < 0.45:
            clearcoat = 0.72

    base_tex = ""
    for rk in ("Base_BaseColorMap", "txDiffuse", "Base_BaseMap"):
        if rk in md.resources and md.resources[rk].texture:
            base_tex = md.resources[rk].texture
            break
    op_tex = ""
    if "Base_OpacityMap" in md.resources and md.resources["Base_OpacityMap"].texture:
        op_tex = md.resources["Base_OpacityMap"].texture

    tex_idx: Optional[int] = None
    if base_tex and not base_tex.lower().startswith("editor\\"):
        tk = (base_tex.lower(), op_tex.lower())
        if tk not in tex_map:
            tex_map[tk] = len(tex_sources)
            tex_sources.append(("evo", (src_pkg, base_tex, op_tex)))
        tex_idx = tex_map[tk]

    # Alpha / glass classification
    alpha_mode = "opaque"
    if mtype == "VehicleGlass" or "glass" in lname and blend == 2:
        alpha_mode = "blend"
        roughness = 0.06
        metalness = 0.08
        clearcoat = 0.9
        op_ov = _fvar(("OpacityOverride",), 0.28)
        color = [
            min(0.28, color[0] * 0.45 + 0.06),
            min(0.32, color[1] * 0.45 + 0.08),
            min(0.36, color[2] * 0.45 + 0.10),
            max(0.18, min(0.55, op_ov)),
        ]
    elif blend == 1 or blend == 4 or (op_tex and blend != 0):
        alpha_mode = "mask"
    elif blend == 2:
        alpha_mode = "blend"
        if color[3] > 0.92:
            color[3] = 0.38

    # Cockpit Coherent UI display screen gets dark subtle cyan-tinted instrument sheen
    if mtype == "CoherentDisplay" or "display" in lname and "int_" in lname:
        color = [0.06, 0.10, 0.14, 1.0]
        roughness = 0.12
        metalness = 0.1

    light_role, light_color = _classify_evo_light_role(name, mtype, md)
    return {
        "name": name,
        "path": mat_path,
        "type": mtype,
        "color": color,
        "roughness": round(max(0.04, min(0.98, roughness)), 3),
        "metalness": round(max(0.0, min(1.0, metalness)), 3),
        "clearcoat": round(max(0.0, min(1.0, clearcoat)), 3),
        "alpha_mode": alpha_mode,
        "double_sided": int(md.cullMode) == 2 or alpha_mode != "opaque",
        "tex_idx": tex_idx,
        "light_role": light_role,
        "light_color": light_color,
    }


def _pack_mesh_lod_into_blob(
    lod: Any,
    part: str,
    mesh_id: str,
    pivot: Tuple[float, float, float],
    blob_parts: List[bytes],
    blob_cursor: List[int],
    resolve_mat_fn,
    skip_batch_names: Tuple[str, ...] = ("EXT_RIM_BLUR", "EXT_RIM_BLUR_STATIC"),
) -> Optional[Dict[str, Any]]:
    """Pack one MeshLodData into interleaved [pos3, nrm3, uv2] float32 + uint32 index stream."""
    pos_raw = np.asarray(lod.positions, dtype=np.float32)
    n_verts = len(pos_raw) // 3
    if n_verts < 3 or len(lod.indices) < 3:
        return None
    pos = pos_raw[: n_verts * 3].reshape(n_verts, 3)

    nrm_raw = np.asarray(lod.normals, dtype=np.float32)
    if len(nrm_raw) >= n_verts * 3:
        nrm = nrm_raw[: n_verts * 3].reshape(n_verts, 3)
    else:
        nrm = np.tile(np.array([[0.0, 1.0, 0.0]], dtype=np.float32), (n_verts, 1))

    uv_raw = np.asarray(lod.texcoords, dtype=np.float32)
    if len(uv_raw) >= n_verts * 2:
        uv = uv_raw[: n_verts * 2].reshape(n_verts, 2)
    else:
        uv = np.zeros((n_verts, 2), dtype=np.float32)

    idx = np.asarray(lod.indices, dtype=np.uint32)

    # Guard against NaN/Inf vertices
    pos = np.nan_to_num(pos, nan=0.0, posinf=0.0, neginf=0.0)
    nrm = np.nan_to_num(nrm, nan=0.0, posinf=0.0, neginf=0.0)
    uv = np.nan_to_num(uv, nan=0.0, posinf=0.0, neginf=0.0)

    interleaved = np.empty((n_verts, 8), dtype=np.float32)
    interleaved[:, 0:3] = pos
    interleaved[:, 3:6] = nrm
    interleaved[:, 6:8] = uv

    batches: List[Dict[str, Any]] = []
    for bt in lod.batches:
        if bt.indexCount < 3:
            continue
        bnu = bt.name.upper()
        if any(sk in bnu for sk in skip_batch_names):
            continue
        mat_idx = resolve_mat_fn(bt.material or bt.name)
        batches.append(
            {
                "name": bt.name,
                "start": int(bt.startIndex),
                "count": int(bt.indexCount),
                "mat_idx": mat_idx,
            }
        )
    if not batches:
        return None

    v_bytes = interleaved.tobytes()
    i_bytes = idx.tobytes()
    v_off = blob_cursor[0]
    blob_parts.append(v_bytes)
    blob_cursor[0] += len(v_bytes)
    i_off = blob_cursor[0]
    blob_parts.append(i_bytes)
    blob_cursor[0] += len(i_bytes)

    bmin = pos.min(axis=0) + np.array(pivot, dtype=np.float32)
    bmax = pos.max(axis=0) + np.array(pivot, dtype=np.float32)

    return {
        "id": mesh_id,
        "part": part,
        "pivot": [round(float(pivot[0]), 4), round(float(pivot[1]), 4), round(float(pivot[2]), 4)],
        "v_off": v_off,
        "v_count": n_verts,
        "i_off": i_off,
        "i_count": int(len(idx)),
        "bmin": [float(bmin[0]), float(bmin[1]), float(bmin[2])],
        "bmax": [float(bmax[0]), float(bmax[1]), float(bmax[2])],
        "batches": batches,
    }


def _select_lod(mesh_msg: Any, max_tris_pref: int = 180000) -> Any:
    if not mesh_msg.lods:
        return None
    # Prefer LOD0 unless LOD0 is massive and a cleaner LOD1 exists
    lod0 = mesh_msg.lods[0]
    if len(lod0.indices) // 3 <= max_tris_pref or len(mesh_msg.lods) == 1:
        return lod0
    for lod in mesh_msg.lods[1:]:
        if 5000 <= len(lod.indices) // 3 <= max_tris_pref:
            return lod
    return lod0


def build_evo_car_showroom(mod_id: str, env: Optional[AceEnvironment] = None) -> ShowroomScene:
    """Extract full 3D WebGL2 showroom scene from an installed AC EVO car `.kspkg`."""
    env = env or detect_environment()
    pkg = env.mods_dir / f"{mod_id}.kspkg"
    if not pkg.is_file():
        pkg = env.mods_dir / f"{mod_id}.kspkg.disabled"
    if not pkg.is_file():
        raise FileNotFoundError(f"Car mod package not found: {mod_id}")

    get_message_class("MeshData", env.sdk_editor_exe or env.evo_game_exe)
    MeshData = get_message_class("MeshData")
    ModContent = get_message_class("ModdedCarContentData")
    CompatTyres = get_message_class("CompatibleTyresData")
    TyreMeshData = get_message_class("TyreMeshData")

    kr = KsPkgReader(pkg)
    kr_evo = KsPkgReader(env.evo_content_kspkg) if (env.evo_content_kspkg and env.evo_content_kspkg.is_file()) else None
    car_root = _find_car_root(kr, mod_id)
    cname = Path(car_root).name

    display_name = mod_id
    brand = ""
    mc_path = f"{car_root}\\{cname}.moddedcarcontent"
    if kr.has(mc_path):
        mc = ModContent()
        mc.ParseFromString(kr.read_bytes(mc_path))
        display_name = mc.display_name or display_name
        brand = mc.brand or ""

    materials: List[Dict[str, Any]] = []
    mat_idx_map: Dict[str, int] = {}
    tex_map: Dict[Tuple[str, str], int] = {}
    tex_sources: List[Tuple[str, Any]] = []

    def resolve_mat(mp: str) -> int:
        k = (mp or "").lower()
        if k not in mat_idx_map:
            mat_idx_map[k] = len(materials)
            materials.append(_parse_evo_material(kr, kr_evo, mp, pkg, tex_map, tex_sources))
        return mat_idx_map[k]

    blob_parts: List[bytes] = []
    blob_cursor = [0]
    mesh_entries: List[Dict[str, Any]] = []
    wheel_hubs: Dict[str, Tuple[float, float, float]] = {
        "lf": (0.80, 0.33, 1.35),
        "rf": (-0.80, 0.33, 1.35),
        "lr": (0.82, 0.34, -1.35),
        "rr": (-0.82, 0.34, -1.35),
    }

    # 1. Exterior mesh (+ extract real HUB_LF / RF / LR / RR wheel pivots!)
    ext_path = f"{car_root}\\meshes\\{cname}_exterior.mesh"
    if not kr.has(ext_path):
        # Fallback for native non-AC1 mods with arbitrary mesh names
        cands = [e.path for e in kr.find_by_prefix(f"{car_root}\\meshes\\") if e.path.lower().endswith(".mesh") and "collider" not in e.path.lower() and "rim" not in e.path.lower() and "blur" not in e.path.lower()]
        if cands:
            ext_path = sorted(cands, key=lambda s: ("exterior" not in s.lower(), len(s)))[0]

    if kr.has(ext_path):
        ext_m = MeshData()
        ext_m.ParseFromString(kr.read_bytes(ext_path))
        lod = _select_lod(ext_m, max_tris_pref=260000)
        if lod is not None:
            # Resolve hierarchical bone world positions for HUB_LF/RF/LR/RR & WHEEL_*
            bone_pos: Dict[str, np.ndarray] = {}
            bone_parent: Dict[str, str] = {}
            for b in lod.bones:
                bone_pos[b.name.upper()] = np.array([b.transform.m30, b.transform.m31, b.transform.m32], dtype=np.float32)
                bone_parent[b.name.upper()] = b.parent.upper()

            def _world_bone(bname: str) -> Optional[Tuple[float, float, float]]:
                cur = bname.upper()
                if cur not in bone_pos:
                    return None
                acc = np.zeros(3, dtype=np.float32)
                seen = set()
                while cur and cur in bone_pos and cur not in seen:
                    seen.add(cur)
                    acc += bone_pos[cur]
                    cur = bone_parent.get(cur, "")
                if float(np.linalg.norm(acc)) > 0.05:
                    return (float(acc[0]), float(acc[1]), float(acc[2]))
                return None

            for suf in ("lf", "rf", "lr", "rr"):
                pos_w = _world_bone(f"WHEEL_{suf.upper()}") or _world_bone(f"HUB_{suf.upper()}")
                if pos_w is not None:
                    wheel_hubs[suf] = pos_w

            ent = _pack_mesh_lod_into_blob(lod, "exterior", "exterior", (0.0, 0.0, 0.0), blob_parts, blob_cursor, resolve_mat)
            if ent:
                mesh_entries.append(ent)

    # 2. Interior mesh
    int_path = f"{car_root}\\meshes\\{cname}_interior.mesh"
    if kr.has(int_path):
        int_m = MeshData()
        int_m.ParseFromString(kr.read_bytes(int_path))
        lod = _select_lod(int_m, max_tris_pref=160000)
        if lod is not None:
            ent = _pack_mesh_lod_into_blob(lod, "interior", "interior", (0.0, 0.0, 0.0), blob_parts, blob_cursor, resolve_mat)
            if ent:
                mesh_entries.append(ent)

    # 3. Four wheels (rim meshes mounted at HUB pivots so they spin & steer in real time!)
    for suf in ("lf", "rf", "lr", "rr"):
        rp = f"{car_root}\\meshes\\{cname}_rim_{suf}.mesh"
        if not kr.has(rp):
            rp = f"{car_root}\\meshes\\{cname}_rim_lf.mesh"
        if kr.has(rp):
            rm = MeshData()
            rm.ParseFromString(kr.read_bytes(rp))
            lod = _select_lod(rm, max_tris_pref=60000)
            if lod is not None:
                ent = _pack_mesh_lod_into_blob(lod, f"wheel_{suf}", f"rim_{suf}", wheel_hubs[suf], blob_parts, blob_cursor, resolve_mat)
                if ent:
                    mesh_entries.append(ent)

    # 4. Check if car uses real official shared AC EVO tyre meshes (from content.kspkg) rather than embedded AC1 tyre
    if kr_evo is not None:
        tyre_paths: Dict[str, str] = {}
        for e in kr._entries.values():
            if e.path.lower().endswith(".tyremesh") and "dummy" not in e.path.lower():
                try:
                    tm = TyreMeshData()
                    tm.ParseFromString(kr.read_bytes(e.path))
                    if tm.mesh_path and "dummy" not in tm.mesh_path.lower() and kr_evo.has(tm.mesh_path):
                        ln = e.path.lower()
                        if "rear" in ln or "_r" in ln:
                            tyre_paths["rear"] = tm.mesh_path
                        else:
                            tyre_paths["front"] = tm.mesh_path
                except Exception:
                    pass
        for suf in ("lf", "rf", "lr", "rr"):
            tp = tyre_paths.get("front" if suf in ("lf", "rf") else "rear")
            if tp and kr_evo.has(tp):
                try:
                    tmsg = MeshData()
                    tmsg.ParseFromString(kr_evo.read_bytes(tp))
                    lod = _select_lod(tmsg, max_tris_pref=30000)
                    if lod is not None:
                        ent = _pack_mesh_lod_into_blob(lod, f"wheel_{suf}", f"tyre_{suf}", wheel_hubs[suf], blob_parts, blob_cursor, resolve_mat)
                        if ent:
                            mesh_entries.append(ent)
                except Exception:
                    pass

    if not mesh_entries:
        raise ValueError(f"No renderable meshes found inside {pkg.name}")

    return _finalize_showroom_scene(
        key=f"evo:{mod_id}",
        source_kind="evo",
        source_id=mod_id,
        display_name=display_name,
        brand=brand,
        mesh_entries=mesh_entries,
        materials=materials,
        wheel_hubs=wheel_hubs,
        blob_parts=blob_parts,
        tex_sources=tex_sources,
    )


def build_ac1_car_showroom(car_id_or_path: str, env: Optional[AceEnvironment] = None) -> ShowroomScene:
    """Extract full 3D WebGL2 showroom scene directly from an unencrypted AC1 car folder (pre-conversion preview!)."""
    env = env or detect_environment()
    p = Path(car_id_or_path)
    if not p.is_dir() and env.ac1_cars_dir:
        p = env.ac1_cars_dir / car_id_or_path
    if not p.is_dir():
        raise FileNotFoundError(f"AC1 car folder not found: {car_id_or_path}")

    # Find primary KN5 (prefer lods.ini LOD_0, else largest non-collider .kn5)
    kn5_path: Optional[Path] = None
    lods_ini = p / "data" / "lods.ini"
    if lods_ini.is_file():
        cfg = parse_ini(lods_ini.read_text(encoding="utf-8", errors="replace"))
        f0 = cfg.get("LOD_0", {}).get("FILE", "").strip()
        if f0 and (p / f0).is_file():
            kn5_path = p / f0
    if kn5_path is None:
        cands = [k for k in p.glob("*.kn5") if "collider" not in k.name.lower()]
        if cands:
            kn5_path = max(cands, key=lambda k: k.stat().st_size)
    if kn5_path is None:
        raise FileNotFoundError(f"No .kn5 model found in {p}")

    kn5: Ac1Kn5 = parse_kn5_file(kn5_path)

    # Read display name & brand from ui/ui_car.json
    display_name = p.name
    brand = ""
    ui_json = p / "ui" / "ui_car.json"
    if ui_json.is_file():
        import json
        try:
            raw_j = re.sub(r",\s*([}\]])", r"\1", ui_json.read_text(encoding="utf-8-sig", errors="replace"))
            obj = json.loads(raw_j)
            display_name = str(obj.get("name") or display_name)
            brand = str(obj.get("brand") or "")
        except Exception:
            pass

    # Optional skin override textures from first skin folder
    skin_tex_overrides: Dict[str, Path] = {}
    skins_dir = p / "skins"
    if skins_dir.is_dir():
        for sdir in sorted(d for d in skins_dir.iterdir() if d.is_dir()):
            for tf in sdir.iterdir():
                if tf.is_file() and tf.suffix.lower() in (".dds", ".png", ".jpg", ".jpeg"):
                    skin_tex_overrides[tf.name.lower()] = tf
            if skin_tex_overrides:
                break

    # Build texture table
    tex_map: Dict[str, int] = {}
    tex_sources: List[Tuple[str, Any]] = []

    def _get_ac1_tex(tname: str) -> Optional[int]:
        if not tname:
            return None
        lk = tname.lower()
        if lk in tex_map:
            return tex_map[lk]
        if lk in skin_tex_overrides:
            tex_map[lk] = len(tex_sources)
            tex_sources.append(("file", str(skin_tex_overrides[lk])))
            return tex_map[lk]
        if tname in kn5.textures and kn5.textures[tname].data:
            tex_map[lk] = len(tex_sources)
            tex_sources.append(("raw", kn5.textures[tname].data))
            return tex_map[lk]
        # Case-insensitive fallback
        for kt, tex_obj in kn5.textures.items():
            if kt.lower() == lk and tex_obj.data:
                tex_map[lk] = len(tex_sources)
                tex_sources.append(("raw", tex_obj.data))
                return tex_map[lk]
        return None

    # Convert AC1 materials -> showroom material records
    materials: List[Dict[str, Any]] = []
    for am in kn5.materials:
        nm = am.name.lower()
        sh = am.shader.lower()
        tx_diff = am.textures.get("txDiffuse", "")
        tex_idx = _get_ac1_tex(tx_diff)
        alpha_mode = "opaque"
        color = [0.85, 0.86, 0.88, 1.0]
        roughness = 0.38
        metalness = 0.15
        clearcoat = 0.0
        light_role = ""
        light_color = [0.0, 0.0, 0.0]

        if "windscreen" in sh or "glass" in nm or "window" in nm:
            if not ("black" in nm and am.blend_mode == 0):
                alpha_mode = "blend"
                color = [0.14, 0.18, 0.22, 0.30]
                roughness = 0.06
                metalness = 0.1
                clearcoat = 0.9
        elif am.alpha_tested:
            alpha_mode = "mask"
        elif am.blend_mode == 1:
            alpha_mode = "blend"
            color[3] = 0.45

        if any(k in nm for k in ("skin", "paint", "body", "carpaint")) or "carpaint" in sh:
            roughness = 0.20
            metalness = 0.28
            clearcoat = 0.82
        elif any(k in nm for k in ("chrome", "metal", "rim", "alum", "steel")):
            roughness = 0.22
            metalness = 0.85
        elif any(k in nm for k in ("tyre", "tire", "rubber", "wheel")):
            roughness = 0.82
            metalness = 0.0
        elif "carbon" in nm:
            roughness = 0.28
            metalness = 0.22
            clearcoat = 0.5

        if any(k in nm for k in ("light", "lamp", "led", "head", "tail", "brake")):
            if any(k in nm for k in ("tail", "rear", "brake", "stop")):
                light_role, light_color = "rear", [1.0, 0.05, 0.02]
            elif any(k in nm for k in ("head", "front", "drl")):
                light_role, light_color = "head", [1.0, 0.97, 0.90]

        materials.append(
            {
                "name": am.name,
                "path": am.name,
                "type": am.shader,
                "color": color,
                "roughness": roughness,
                "metalness": metalness,
                "clearcoat": clearcoat,
                "alpha_mode": alpha_mode,
                "double_sided": alpha_mode != "opaque",
                "tex_idx": tex_idx,
                "light_role": light_role,
                "light_color": light_color,
            }
        )

    # Locate wheel pivots in KN5 scene graph
    wheel_hubs: Dict[str, Tuple[float, float, float]] = {
        "lf": (0.80, 0.33, 1.35),
        "rf": (-0.80, 0.33, 1.35),
        "lr": (0.82, 0.34, -1.35),
        "rr": (-0.82, 0.34, -1.35),
    }
    for suf in ("lf", "rf", "lr", "rr"):
        for cand in (f"WHEEL_{suf.upper()}", f"HUB_{suf.upper()}"):
            for nd in kn5.nodes:
                if nd.name.upper() == cand:
                    t = nd.world_matrix[3, :3]
                    if np.all(np.isfinite(t)) and float(np.linalg.norm(t)) > 0.05:
                        wheel_hubs[suf] = (float(t[0]), float(t[1]), float(t[2]))
                        break

    # Partition KN5 meshes into exterior, interior, and 4 wheel groups (skipping driver/blur/collider)
    groups: Dict[str, List[Ac1Mesh]] = {"exterior": [], "interior": [], "wheel_lf": [], "wheel_rf": [], "wheel_lr": [], "wheel_rr": []}
    for m in kn5.meshes:
        if not m.visible or not m.renderable or len(m.positions) < 3 or len(m.indices) < 3:
            continue
        up_path = [t.upper() for t in m.node_path]
        if any(any(bad in t for bad in ("DRIVER:", "AC_CREW", "CREW_", "COCKPIT_LR", "BLUR", "COLLIDER")) for t in up_path):
            continue
        placed = False
        for suf in ("lf", "rf", "lr", "rr"):
            if any(f"WHEEL_{suf.upper()}" == t or f"RIM_{suf.upper()}" == t for t in up_path):
                groups[f"wheel_{suf}"].append(m)
                placed = True
                break
        if placed:
            continue
        if any(t in ("COCKPIT_HR", "INT_BASE", "INTERIOR", "STEER_HR") for t in up_path):
            groups["interior"].append(m)
        else:
            groups["exterior"].append(m)

    blob_parts: List[bytes] = []
    blob_cursor = [0]
    mesh_entries: List[Dict[str, Any]] = []

    for gname, mlist in groups.items():
        if not mlist:
            continue
        pivot = wheel_hubs[gname[6:]] if gname.startswith("wheel_") else (0.0, 0.0, 0.0)
        piv_arr = np.array(pivot, dtype=np.float32)

        # Group by material_id
        by_mat: Dict[int, List[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]] = {}
        for m in mlist:
            mat4 = m.world_matrix
            if not np.all(np.isfinite(mat4)) or not np.all(np.isfinite(m.positions)):
                continue
            rot = mat4[:3, :3]
            tr = mat4[3, :3]
            pos = (m.positions @ rot + tr) - piv_arr
            if float(np.max(np.abs(pos))) > 12.0:
                continue
            det = float(np.linalg.det(rot))
            nmat = np.linalg.inv(rot).T if (math.isfinite(det) and abs(det) > 1e-8) else rot
            nrm = np.nan_to_num(m.normals @ nmat, nan=0.0)
            nl = np.linalg.norm(nrm, axis=1, keepdims=True)
            nrm = np.where(nl > 1e-6, nrm / np.maximum(nl, 1e-6), np.array([0.0, 1.0, 0.0], dtype=np.float32))
            uv = np.nan_to_num(m.uvs, nan=0.0)
            idx = m.indices.astype(np.uint32)
            if math.isfinite(det) and det < 0.0:
                idx = np.ascontiguousarray(idx.reshape(-1, 3)[:, [0, 2, 1]]).reshape(-1)
            mid_i = max(0, min(len(materials) - 1, int(m.material_id)))
            by_mat.setdefault(mid_i, []).append((pos.astype(np.float32), nrm.astype(np.float32), uv.astype(np.float32), idx))

        if not by_mat:
            continue

        all_p, all_n, all_u, all_i = [], [], [], []
        batches = []
        v_off_local = 0
        i_off_local = 0
        for mid_i, chunks in sorted(by_mat.items()):
            b_start = i_off_local
            b_cnt = 0
            for pos, nrm, uv, idx in chunks:
                all_p.append(pos)
                all_n.append(nrm)
                all_u.append(uv)
                all_i.append(idx + np.uint32(v_off_local))
                v_off_local += len(pos)
                i_off_local += len(idx)
                b_cnt += len(idx)
            batches.append({"name": materials[mid_i]["name"], "start": b_start, "count": b_cnt, "mat_idx": mid_i})

        cat_p = np.concatenate(all_p, axis=0)
        cat_n = np.concatenate(all_n, axis=0)
        cat_u = np.concatenate(all_u, axis=0)
        cat_i = np.concatenate(all_i, axis=0)

        inter = np.empty((len(cat_p), 8), dtype=np.float32)
        inter[:, 0:3] = cat_p
        inter[:, 3:6] = cat_n
        inter[:, 6:8] = cat_u

        v_bytes = inter.tobytes()
        i_bytes = cat_i.tobytes()
        v_off = blob_cursor[0]
        blob_parts.append(v_bytes)
        blob_cursor[0] += len(v_bytes)
        i_off = blob_cursor[0]
        blob_parts.append(i_bytes)
        blob_cursor[0] += len(i_bytes)

        bmin = cat_p.min(axis=0) + piv_arr
        bmax = cat_p.max(axis=0) + piv_arr
        mesh_entries.append(
            {
                "id": gname,
                "part": gname,
                "pivot": [round(float(pivot[0]), 4), round(float(pivot[1]), 4), round(float(pivot[2]), 4)],
                "v_off": v_off,
                "v_count": int(len(cat_p)),
                "i_off": i_off,
                "i_count": int(len(cat_i)),
                "bmin": [float(bmin[0]), float(bmin[1]), float(bmin[2])],
                "bmax": [float(bmax[0]), float(bmax[1]), float(bmax[2])],
                "batches": batches,
            }
        )

    if not mesh_entries:
        raise ValueError(f"No renderable geometry found in {kn5_path.name}")

    return _finalize_showroom_scene(
        key=f"ac1:{p.name}",
        source_kind="ac1",
        source_id=p.name,
        display_name=display_name,
        brand=brand,
        mesh_entries=mesh_entries,
        materials=materials,
        wheel_hubs=wheel_hubs,
        blob_parts=blob_parts,
        tex_sources=tex_sources,
    )


def _finalize_showroom_scene(
    key: str,
    source_kind: str,
    source_id: str,
    display_name: str,
    brand: str,
    mesh_entries: List[Dict[str, Any]],
    materials: List[Dict[str, Any]],
    wheel_hubs: Dict[str, Tuple[float, float, float]],
    blob_parts: List[bytes],
    tex_sources: List[Tuple[str, Any]],
) -> ShowroomScene:
    mins = np.array([m["bmin"] for m in mesh_entries], dtype=np.float32).min(axis=0)
    maxs = np.array([m["bmax"] for m in mesh_entries], dtype=np.float32).max(axis=0)
    # Clamp wild floor/origin outliers
    span = np.maximum(maxs - mins, np.array([0.8, 0.6, 1.5], dtype=np.float32))
    center = 0.5 * (mins + maxs)
    radius = max(1.6, float(np.linalg.norm(span)) * 0.52)

    wb = abs(wheel_hubs["lf"][2] - wheel_hubs["lr"][2])
    track = abs(wheel_hubs["lf"][0] - wheel_hubs["rf"][0])
    total_verts = sum(m["v_count"] for m in mesh_entries)
    total_tris = sum(m["i_count"] // 3 for m in mesh_entries)
    total_batches = sum(len(m["batches"]) for m in mesh_entries)
    light_mats = sum(1 for mat in materials if mat.get("light_role"))

    # Clean internal bmin/bmax from individual mesh descriptors
    clean_meshes = []
    for m in mesh_entries:
        cm = {k: v for k, v in m.items() if k not in ("bmin", "bmax")}
        clean_meshes.append(cm)

    blob = b"".join(blob_parts)
    manifest = {
        "key": key,
        "source_kind": source_kind,
        "source_id": source_id,
        "display_name": display_name,
        "brand": brand or ("AC EVO Mod" if source_kind == "evo" else "AC1 Source"),
        "bounds": {
            "min": [round(float(mins[0]), 3), round(float(mins[1]), 3), round(float(mins[2]), 3)],
            "max": [round(float(maxs[0]), 3), round(float(maxs[1]), 3), round(float(maxs[2]), 3)],
            "center": [round(float(center[0]), 3), round(float(center[1]), 3), round(float(center[2]), 3)],
            "radius": round(radius, 3),
            "floor_y": round(float(mins[1]), 3),
            "wheelbase_m": round(wb, 3),
            "track_m": round(track, 3),
        },
        "stats": {
            "verts": total_verts,
            "tris": total_tris,
            "batches": total_batches,
            "materials": len(materials),
            "textures": len(tex_sources),
            "light_materials": light_mats,
            "bin_bytes": len(blob),
        },
        "meshes": clean_meshes,
        "materials": materials,
    }
    return ShowroomScene(
        key=key,
        manifest=manifest,
        mesh_blob=blob,
        texture_sources=tex_sources,
    )
