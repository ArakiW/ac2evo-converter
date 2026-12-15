"""Real-time 3D Showroom geometry, PBR material, wheel-hub, pop-up & GPU texture extractor for ac2evo Studio.

Builds compact zero-copy binary OpenGL 3.3 Core scene packages from:
  1. Installed AC EVO 0.10.0 `.kspkg` car mods (converter mods AND native/custom EVO mods like BC7 + custom tyres)
  2. Unconverted local AC1 car folders (`.kn5` + skin overrides + `lights.ksanim` pop-ups) for instant 3D preview
"""
from __future__ import annotations

import io
import json
import math
import re
import struct
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
from PIL import Image

from .ac1_reader import (
    Ac1Kn5,
    Ac1Material,
    Ac1Mesh,
    EncryptedModError,
    discover_popup_lights_ksanim,
    parse_float_str,
    parse_ini,
    parse_kn5_file,
    read_acd_archive,
)
from .kspkg import KsPkgReader
from .lights_converter import discover_exterior_lights
from .material_converter import classify_ac1_material
from .mesh_converter import (
    _ancestor_tokens,
    _classify_body_in_wheel_component,
    _classify_node_part,
    _find_node_world_matrix,
    _make_wheel_align_inv,
    _nearest_wheel_corner,
    _resolve_spatial_corner,
    _split_mesh_by_wheel_corners,
    _split_strict_mesh_components,
    analyze_front_suspension_rig,
    compute_front_kingpin_positions,
)
from .proto_loader import get_message_class
from .sdk_bridge import AceEnvironment, detect_environment
from .texture_converter import (
    TILE_BYTES,
    _open_image_fast,
    _resize_rgba_straight,
    _thumbnail_rgba_straight,
    analyze_ac1_texture_stats,
    bake_ac1_detail_albedo_image,
)
from .workshop import _find_car_root


@dataclass
class ShowroomScene:
    key: str
    manifest: Dict[str, Any]
    mesh_blob: bytes
    # Lazy texture decoders: list of (kind, payload)
    texture_sources: List[Tuple[str, Any]] = field(default_factory=list)
    texture_cache: Dict[int, bytes] = field(default_factory=dict)
    # Fast GPU-ready cache: idx -> (w, h, fmt_tag, raw_bytes)
    gpu_texture_cache: Dict[int, Tuple[int, int, str, bytes]] = field(default_factory=dict)
    created_at: float = field(default_factory=time.monotonic)


class ShowroomCache:
    """Thread-safe bounded LRU cache of extracted 3D scenes & decoded textures."""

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


# ---------------------------------------------------------------------------
# Fast Direct AC EVO .texture + .texturemips Untiler (RGBA8 / BGRA8 / Float16 / BC1 / BC3 / BC4 / BC5 / BC7)
# ---------------------------------------------------------------------------

# AC EVO PixelFormat -> (kind, bytes_per_pixel_or_block, default_tile_w, default_tile_h, gl_tag)
_EVO_TEX_SPECS: Dict[int, Tuple[str, int, int, int, str]] = {
    2:  ("rgba", 4, 128, 128, "RGBA"),
    3:  ("rgba", 4, 128, 128, "RGBA"),
    5:  ("bgra", 4, 128, 128, "BGRA"),
    6:  ("bgra", 4, 128, 128, "BGRA"),
    9:  ("f16",  8, 128,  64, "RGBA"),   # R16G16B16A16Float -> tonemapped RGBA8
    12: ("bc",   8, 512, 256, "BC1"),
    13: ("bc",   8, 512, 256, "BC1"),
    16: ("bc",  16, 256, 256, "BC3"),
    17: ("bc",  16, 256, 256, "BC3"),
    27: ("bc",   8, 512, 256, "BC4"),
    33: ("bc",  16, 256, 256, "BC7"),
    34: ("bc",  16, 256, 256, "BC7"),
    35: ("bc",  16, 256, 256, "BC5"),
}


def _untile_evo_texture_mip(
    kr: KsPkgReader,
    tex_path: str,
    max_dim: int = 1024,
) -> Optional[Tuple[int, int, str, bytes]]:
    """Fast direct untiler for AC EVO `.texture` + `.texturemips` -> (w, h, fmt_tag, tight_bytes).

    Picks the highest-resolution mip <= max_dim directly from the mip chain (avoiding CPU resize
    and PNG encode/decode overhead). Supports native GPU BC1/BC3/BC4/BC5/BC7 + RGBA8/BGRA8/F16.
    """
    mips_path = tex_path + "mips"
    if not kr.has(tex_path) or not kr.has(mips_path):
        return None
    try:
        TM = get_message_class("TextureMetadata")
        tm = TM()
        tm.ParseFromString(kr.read_bytes(tex_path))
        spec = _EVO_TEX_SPECS.get(int(tm.format))
        if spec is None:
            return None
        kind, bpb, def_tw, def_th, gl_tag = spec

        w0, h0 = int(tm.width), int(tm.height)
        n_mips = max(1, int(tm.mipLevels))
        if w0 < 1 or h0 < 1 or w0 > 16384 or h0 > 16384:
            return None

        ti = tm.tilingInfo
        offsets = list(ti.tileOffsetForSubresource) if tm.isTiled else []

        # Pick the best mip <= max_dim (for compressed BCn, keep >= 4x4)
        mip_idx = 0
        mw, mh = w0, h0
        if tm.isTiled and offsets:
            while mip_idx + 1 < min(n_mips, len(offsets)) and max(mw, mh) > max_dim:
                nw, nh = max(1, mw // 2), max(1, mh // 2)
                if kind == "bc" and (nw < 4 or nh < 4):
                    break
                mw, mh = nw, nh
                mip_idx += 1

        raw = kr.read_bytes(mips_path)

        if kind in ("rgba", "bgra", "f16"):
            if tm.isTiled:
                tw = int(ti.tileWidthInTexels) or def_tw
                th = int(ti.tileHeightInTexels) or def_th
                t0_off = int(offsets[mip_idx]) if mip_idx < len(offsets) else 0
                tx_cnt = max(1, (mw + tw - 1) // tw)
                ty_cnt = max(1, (mh + th - 1) // th)
                if kind == "f16":
                    dst = np.zeros((mh, mw, 4), dtype=np.float16)
                    elem_bytes = 8
                else:
                    dst = np.zeros((mh, mw, 4), dtype=np.uint8)
                    elem_bytes = 4
                tile_bytes = th * tw * elem_bytes
                idx = t0_off
                for ty in range(ty_cnt):
                    y0 = ty * th
                    y1 = min(mh, y0 + th)
                    rh = y1 - y0
                    for tx in range(tx_cnt):
                        x0 = tx * tw
                        x1 = min(mw, x0 + tw)
                        rw = x1 - x0
                        off = idx * TILE_BYTES
                        idx += 1
                        if off + tile_bytes > len(raw):
                            return None
                        if kind == "f16":
                            tile = np.frombuffer(raw, dtype=np.float16, count=th * tw * 4, offset=off).reshape(th, tw, 4)
                        else:
                            tile = np.frombuffer(raw, dtype=np.uint8, count=tile_bytes, offset=off).reshape(th, tw, 4)
                        dst[y0:y1, x0:x1, :] = tile[:rh, :rw, :]
            else:
                src_row = mw * bpb
                row_stride = (src_row + 255) & ~255
                if len(raw) < row_stride * mh:
                    return None
                if kind == "f16":
                    rows = np.frombuffer(raw, dtype=np.uint8, count=row_stride * mh).reshape(mh, row_stride)[:, :src_row]
                    dst = np.frombuffer(np.ascontiguousarray(rows).tobytes(), dtype=np.float16).reshape(mh, mw, 4)
                else:
                    dst = np.frombuffer(raw, dtype=np.uint8, count=row_stride * mh).reshape(mh, row_stride)[:, :src_row].reshape(mh, mw, 4)

            if kind == "f16":
                f = np.nan_to_num(dst.astype(np.float32), nan=0.0, posinf=1.0, neginf=0.0)
                f = np.clip(f / (1.0 + np.maximum(f, 0.0)), 0.0, 1.0)
                rgba_u8 = np.ascontiguousarray((f ** (1.0 / 2.2) * 255.0).astype(np.uint8))
                rgba_u8[:, :, 3] = 255
                return (mw, mh, "RGBA", rgba_u8.tobytes())

            # Downsample oversized untiled/single-mip RGBA/BGRA cleanly (straight-alpha preserves RGB where A=0!)
            if max(mw, mh) > max_dim:
                arr = np.ascontiguousarray(dst[:, :, [2, 1, 0, 3]] if kind == "bgra" else dst)
                im = _thumbnail_rgba_straight(Image.fromarray(arr, mode="RGBA"), max_dim, Image.Resampling.BILINEAR)
                return (im.width, im.height, "RGBA", im.tobytes("raw", "RGBA", 0, 1))
            return (mw, mh, gl_tag, np.ascontiguousarray(dst).tobytes())

        # Block-compressed BC1 / BC3 / BC4 / BC5 / BC7 -> untile tight block array directly for glCompressedTexImage2D!
        bw = max(1, (mw + 3) // 4)
        bh = max(1, (mh + 3) // 4)
        if tm.isTiled:
            tw = int(ti.tileWidthInTexels) or def_tw
            th = int(ti.tileHeightInTexels) or def_th
            tbw = max(1, tw // 4)
            tbh = max(1, th // 4)
            t0_off = int(offsets[mip_idx]) if mip_idx < len(offsets) else 0
            tx_cnt = max(1, (bw + tbw - 1) // tbw)
            ty_cnt = max(1, (bh + tbh - 1) // tbh)
            dst = np.zeros((bh, bw, bpb), dtype=np.uint8)
            tile_bytes = tbh * tbw * bpb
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
                    if off + tile_bytes > len(raw):
                        return None
                    tile = np.frombuffer(raw, dtype=np.uint8, count=tile_bytes, offset=off).reshape(tbh, tbw, bpb)
                    dst[by0:by1, bx0:bx1, :] = tile[:rbh, :rbw, :]
            tight = dst.tobytes()
        else:
            src_row = bw * bpb
            row_stride = (src_row + 255) & ~255
            if len(raw) < row_stride * bh:
                return None
            tight = np.ascontiguousarray(
                np.frombuffer(raw, dtype=np.uint8, count=row_stride * bh).reshape(bh, row_stride)[:, :src_row]
            ).tobytes()
        return (mw, mh, gl_tag, tight)
    except Exception:
        return None


def _gpu_tex_to_pil_rgba(w: int, h: int, gl_tag: str, data: bytes) -> Optional[Image.Image]:
    """Decode an untiled GPU texture buffer into a PIL RGBA Image (used for opacity compositing & PNG fallback)."""
    try:
        if gl_tag == "RGBA":
            return Image.frombytes("RGBA", (w, h), data)
        if gl_tag == "BGRA":
            arr = np.frombuffer(data, dtype=np.uint8).reshape(h, w, 4)
            return Image.fromarray(np.ascontiguousarray(arr[:, :, [2, 1, 0, 3]]), mode="RGBA")
        fourcc_map = {"BC1": b"DXT1", "BC3": b"DXT5", "BC4": b"ATI1", "BC5": b"ATI2"}
        if gl_tag in fourcc_map:
            dds_hdr = bytearray(128)
            dds_hdr[0:4] = b"DDS "
            struct.pack_into("<IIIIIII", dds_hdr, 4, 124, 0x00081007, h, w, len(data), 0, 1)
            struct.pack_into("<II4sIIIII", dds_hdr, 76, 32, 0x4, fourcc_map[gl_tag], 0, 0, 0, 0, 0)
            struct.pack_into("<I", dds_hdr, 108, 0x1000)
            return Image.open(io.BytesIO(bytes(dds_hdr) + data)).convert("RGBA")
        if gl_tag == "BC7":
            # DX10 DDS header for BC7 (DXGI_FORMAT_BC7_UNORM = 98) — Pillow 10+ decodes BC7!
            dds_hdr = bytearray(148)
            dds_hdr[0:4] = b"DDS "
            struct.pack_into("<IIIIIII", dds_hdr, 4, 124, 0x00081007, h, w, len(data), 0, 1)
            struct.pack_into("<II4sIIIII", dds_hdr, 76, 32, 0x4, b"DX10", 0, 0, 0, 0, 0)
            struct.pack_into("<I", dds_hdr, 108, 0x1000)
            struct.pack_into("<5I", dds_hdr, 128, 98, 3, 0, 1, 0)
            return Image.open(io.BytesIO(bytes(dds_hdr) + data)).convert("RGBA")
    except Exception:
        return None
    return None


def decode_showroom_texture_gpu(
    scene: ShowroomScene,
    idx: int,
    env: AceEnvironment,
    kr_pool: Optional[Dict[str, KsPkgReader]] = None,
    max_dim: int = 1024,
) -> Optional[Tuple[int, int, str, bytes]]:
    """Fast GPU-ready texture decoder (reuses open KsPkgReaders; zero PNG roundtrip; native GPU BC7/BC1/BC3!)."""
    if idx < 0 or idx >= len(scene.texture_sources):
        return None
    cached = scene.gpu_texture_cache.get(idx)
    if cached is not None:
        return cached

    def _get_kr(p: Path) -> Optional[KsPkgReader]:
        key = str(p).lower()
        if kr_pool is not None and key in kr_pool:
            return kr_pool[key]
        if not p.is_file():
            return None
        kr_obj = KsPkgReader(p)
        if kr_pool is not None:
            kr_pool[key] = kr_obj
        return kr_obj

    kind, payload = scene.texture_sources[idx]
    res: Optional[Tuple[int, int, str, bytes]] = None
    try:
        if kind == "evo":
            pkg_path, base_tex, op_tex = payload
            get_message_class("TextureMetadata", env.sdk_editor_exe or env.evo_game_exe)
            kr = _get_kr(Path(pkg_path))
            base_gpu = _untile_evo_texture_mip(kr, base_tex, max_dim=max_dim) if (kr and base_tex) else None
            if base_gpu is None and env.evo_content_kspkg and env.evo_content_kspkg.is_file() and base_tex:
                kr_evo = _get_kr(env.evo_content_kspkg)
                base_gpu = _untile_evo_texture_mip(kr_evo, base_tex, max_dim=max_dim) if kr_evo else None
            if base_gpu is None:
                return None

            if op_tex:
                op_gpu = _untile_evo_texture_mip(kr, op_tex, max_dim=max_dim) if kr else None
                if op_gpu is None and env.evo_content_kspkg and env.evo_content_kspkg.is_file():
                    kr_evo = _get_kr(env.evo_content_kspkg)
                    op_gpu = _untile_evo_texture_mip(kr_evo, op_tex, max_dim=max_dim) if kr_evo else None
                if op_gpu is not None:
                    base_im = _gpu_tex_to_pil_rgba(*base_gpu)
                    op_im = _gpu_tex_to_pil_rgba(*op_gpu)
                    if base_im is not None and op_im is not None:
                        if op_im.size != base_im.size:
                            op_im = _resize_rgba_straight(op_im, base_im.size, Image.Resampling.BILINEAR)
                        base_im.putalpha(op_im.split()[0])
                        res = (base_im.width, base_im.height, "RGBA", base_im.tobytes("raw", "RGBA", 0, 1))
            if res is None:
                res = base_gpu
        elif kind == "raw":
            im = _open_image_fast(payload, target_max_dim=max_dim).convert("RGBA")
            if max(im.width, im.height) > max_dim:
                im = _thumbnail_rgba_straight(im, max_dim, Image.Resampling.BILINEAR)
            res = (im.width, im.height, "RGBA", im.tobytes("raw", "RGBA", 0, 1))
        elif kind == "file":
            p = Path(payload)
            if p.is_file():
                im = _open_image_fast(p.read_bytes(), target_max_dim=max_dim).convert("RGBA")
                if max(im.width, im.height) > max_dim:
                    im = _thumbnail_rgba_straight(im, max_dim, Image.Resampling.BILINEAR)
                res = (im.width, im.height, "RGBA", im.tobytes("raw", "RGBA", 0, 1))
        elif kind == "ac1_baked":
            d_kind, d_val, det_kind, det_val, is_paint, rgb_scale = payload
            d_raw = Path(d_val).read_bytes() if d_kind == "file" else d_val
            det_raw = Path(det_val).read_bytes() if det_kind == "file" else det_val
            im = bake_ac1_detail_albedo_image(
                d_raw, det_raw, max_dim=max_dim, is_paint=bool(is_paint), rgb_scale=float(rgb_scale)
            )
            if im is not None:
                res = (im.width, im.height, "RGBA", im.tobytes("raw", "RGBA", 0, 1))
        elif kind == "ac1_scaled":
            s_kind, s_val, rgb_scale = payload
            s_raw = Path(s_val).read_bytes() if s_kind == "file" else s_val
            im = _open_image_fast(s_raw, target_max_dim=max_dim).convert("RGBA")
            if max(im.width, im.height) > max_dim:
                im = _thumbnail_rgba_straight(im, max_dim, Image.Resampling.BILINEAR)
            arr = np.asarray(im, dtype=np.float32).copy()
            arr[:, :, :3] = np.clip(arr[:, :, :3] * float(rgb_scale), 0.0, 255.0)
            im_s = Image.fromarray(arr.astype(np.uint8), mode="RGBA")
            res = (im_s.width, im_s.height, "RGBA", im_s.tobytes("raw", "RGBA", 0, 1))
        elif kind == "ac1_norm_cutout":
            n_kind, n_val = payload
            n_raw = Path(n_val).read_bytes() if n_kind == "file" else n_val
            im = _open_image_fast(n_raw, target_max_dim=max_dim).convert("RGBA")
            if max(im.width, im.height) > max_dim:
                im = _thumbnail_rgba_straight(im, max_dim, Image.Resampling.BILINEAR)
            arr = np.asarray(im, dtype=np.uint8).copy()
            # Cutout decals/grilles/stitches whose mask is in txNormal.a -> neutral dark charcoal RGB + real alpha!
            arr[:, :, 0] = 36
            arr[:, :, 1] = 36
            arr[:, :, 2] = 38
            im_c = Image.fromarray(arr, mode="RGBA")
            res = (im_c.width, im_c.height, "RGBA", im_c.tobytes("raw", "RGBA", 0, 1))
    except Exception:
        res = None

    if res is not None:
        scene.gpu_texture_cache[idx] = res
    return res


def get_showroom_texture_png(scene: ShowroomScene, idx: int, env: AceEnvironment) -> Optional[bytes]:
    """Return PNG bytes for a showroom texture index (compatibility helper)."""
    if idx < 0 or idx >= len(scene.texture_sources):
        return None
    cached = scene.texture_cache.get(idx)
    if cached is not None:
        return cached
    gpu = decode_showroom_texture_gpu(scene, idx, env, max_dim=512)
    if gpu is None:
        return None
    im = _gpu_tex_to_pil_rgba(*gpu)
    if im is None:
        return None
    if max(im.width, im.height) > 512:
        im = _thumbnail_rgba_straight(im, 512, Image.Resampling.LANCZOS)
    bio = io.BytesIO()
    im.save(bio, format="PNG")
    data = bio.getvalue()
    scene.texture_cache[idx] = data
    return data


# ---------------------------------------------------------------------------
# Material & Light Parsing
# ---------------------------------------------------------------------------

def _classify_evo_light_role(mat_name: str, mat_type: str, md: Any) -> Tuple[str, List[float]]:
    if mat_type != "VehicleLight":
        return ("", [0.0, 0.0, 0.0])
    nm = mat_name.lower()

    def _c(key: str, default: List[float]) -> List[float]:
        if key in md.variables and md.variables[key].WhichOneof("value") == "asVector4":
            v = md.variables[key].asVector4
            if (v.x + v.y + v.z) > 0.05:
                return [round(max(0.0, min(1.0, float(v.x))), 3), round(max(0.0, min(1.0, float(v.y))), 3), round(max(0.0, min(1.0, float(v.z))), 3)]
        return default

    if any(k in nm for k in ("brake", "stop")):
        return ("brake", _c("BrakeLightColor", [1.0, 0.04, 0.01]))
    if any(k in nm for k in ("rear", "tail", "rain", "fog")):
        return ("rear", _c("RearLightColor", [1.0, 0.05, 0.02]))
    if any(k in nm for k in ("drl", "day")):
        return ("drl", _c("DaylightColor", [0.92, 0.96, 1.0]))
    if any(k in nm for k in ("ind", "turn", "blink")):
        return ("blink", _c("FrontIndicatorColor", [1.0, 0.42, 0.02]))
    if any(k in nm for k in ("head", "low", "high", "front", "beam")):
        return ("head", _c("LowBeamColor", [1.0, 0.97, 0.90]))
    # Generic VehicleLight name (e.g. native/custom EVO mods): auto-resolve front/rear via 3D Z-centroid later!
    return ("auto", _c("LowBeamColor", [1.0, 0.97, 0.90]))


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
        src_pkg = kr_evo.pkg_path

    if raw is None:
        return {
            "name": name,
            "path": mat_path,
            "type": "UberVehicleMaterial",
            "color": [0.55, 0.58, 0.62, 1.0],
            "roughness": 0.42,
            "metalness": 0.15,
            "clearcoat": 0.0,
            "uv_scale": [1.0, 1.0],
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

    uv_scale = [1.0, 1.0]
    for uk in ("Base_UVscale", "UVscale"):
        if uk in md.variables and md.variables[uk].WhichOneof("value") == "asVector2":
            v2 = md.variables[uk].asVector2
            sx = float(v2.x) if abs(float(v2.x)) > 1e-3 else 1.0
            sy = float(v2.y) if abs(float(v2.y)) > 1e-3 else 1.0
            uv_scale = [round(max(0.05, min(64.0, sx)), 3), round(max(0.05, min(64.0, sy)), 3)]
            break

    color = _cvar(
        ("Base_BaseColorTint", "Base_PaintColor", "colour", "Base_Basecolor", "Basecolor", "ksBaseColor"),
        (0.82, 0.84, 0.86, 1.0),
    )

    has_r_map = "Base_RoughnessMap" in md.resources and bool(md.resources["Base_RoughnessMap"].texture)
    has_m_map = "Base_MetalnessMap" in md.resources and bool(md.resources["Base_MetalnessMap"].texture)
    if has_r_map:
        roughness = _fvar(("ksRoughness", "Roughness", "Base_Roughness"), 0.35)
    else:
        roughness = _fvar(("Base_Roughness", "ksRoughness", "Roughness"), 0.35)
    if has_m_map:
        metalness = _fvar(("ksMetalness", "Metalness", "Base_Metalness"), 0.15)
    else:
        metalness = _fvar(("Base_Metalness", "ksMetalness", "Metalness"), 0.15)
    clearcoat = _fvar(("Base_ClearCoat", "ClearCoat_Weight", "Base_ClearCoatWeight", "ClearCoat"), 0.0)

    lname = name.lower()
    if clearcoat <= 0.01 and any(k in lname for k in ("skin", "paint", "body", "carpaint", "livery")):
        if roughness < 0.45:
            clearcoat = 0.72

    base_tex = ""
    has_base_flag = _fvar(("Base_HasBaseColorMap", "HasBaseColorMap"), 1.0)
    if has_base_flag > 0.1:
        for rk in ("Base_BaseColorMap", "txDiffuse", "Base_BaseMap"):
            if rk in md.resources and md.resources[rk].texture:
                cand_t = md.resources[rk].texture
                if not cand_t.lower().startswith("editor\\"):
                    base_tex = cand_t
                    break
    op_tex = ""
    if _fvar(("Base_HasOpacityMap",), 1.0) > 0.1:
        if "Base_OpacityMap" in md.resources and md.resources["Base_OpacityMap"].texture:
            cand_op = md.resources["Base_OpacityMap"].texture
            if not cand_op.lower().startswith("editor\\"):
                op_tex = cand_op

    tex_idx: Optional[int] = None
    if base_tex:
        tk = (base_tex.lower(), op_tex.lower())
        if tk not in tex_map:
            tex_map[tk] = len(tex_sources)
            tex_sources.append(("evo", (src_pkg, base_tex, op_tex)))
        tex_idx = tex_map[tk]

    # Rear-view mirror chrome (prevent blinding white [1,1,1] mirror_0/1/2!)
    is_mirror = (
        lname in ("mirror_0", "mirror_1", "mirror_2")
        or ("mirror" in (md.baseMaterialPath or "").lower())
        or ("mirror" in lname and metalness >= 0.90 and roughness <= 0.06 and tex_idx is None)
    )
    if is_mirror:
        color = [0.22, 0.25, 0.29, 1.0]
        roughness = 0.05
        metalness = 0.96
        clearcoat = 0.0

    # Opaque ceramic black window frit/border vs transparent glass/window
    is_black_frit = (
        blend == 0
        and mtype not in ("VehicleGlass", "VehicleWindow")
        and any(k in lname for k in ("blackglass", "glass_black", "black_glass", "darkglass", "glassgrid"))
    )

    alpha_mode = "opaque"
    is_light_cover = (
        any(
            k in lname
            for k in (
                "lightglass", "light_glass", "lights_glass", "glass_light", "glass_tail",
                "glass_blink", "glass_bilnk", "glass_head", "glass_rear", "reverse_glass",
                "frontlens", "lens", "window_light", "lightcover", "light_cover",
                "lights_alfa", "lights_alpha", "rainlight_glass", "headlight_glass",
                "headlights_glass", "taillight_glass", "glasslights", "glass_lights",
            )
        )
        or (mtype == "VehicleGlass" and not (md.baseMaterialPath or "").strip() and tex_idx is not None)
    )
    if is_black_frit:
        alpha_mode = "opaque"
        color = [0.025, 0.028, 0.032, 1.0]
        roughness = 0.08
        metalness = 0.05
        clearcoat = 0.85
    elif (mtype == "VehicleGlass" or ("glass" in lname and blend == 2)) and is_light_cover:
        # Headlight / taillight covers & colored/fluted lenses: keep txDiffuse & use blend_pbr so housings
        # stay glossy, colored, and transparent (letting VehicleLight reflectors shine cleanly through!)
        alpha_mode = "blend_pbr"
        roughness = 0.05
        metalness = 0.04
        clearcoat = 0.92
        op_ov = _fvar(("OpacityOverride",), 0.42)
        op_ov = max(0.28, min(0.85, op_ov))
        if tex_idx is not None:
            color = [1.0, 1.0, 1.0, round(op_ov, 3)]
        else:
            bc = color[:3]
            if max(bc) < 0.25:
                bc = [0.80, 0.86, 0.92]
            color = [round(bc[0], 3), round(bc[1], 3), round(bc[2], 3), round(op_ov, 3)]
    elif mtype in ("VehicleGlass", "VehicleWindow") or ("glass" in lname and blend == 2):
        alpha_mode = "blend"
        roughness = 0.05
        metalness = 0.06
        clearcoat = 0.85
        is_int_glass = (mtype == "VehicleWindow") or any(k in lname for k in ("int_", "gauge", "cluster", "dial"))
        op_ov = _fvar(("OpacityOverride",), 0.14 if is_int_glass else 0.22)
        if is_int_glass:
            op_ov = min(op_ov, 0.12)
        else:
            op_ov = max(0.12, min(0.32, op_ov))
        color = [0.10, 0.13, 0.16, round(op_ov, 3)]
        tex_idx = None  # Cabin glass tint/reflection comes cleanly from PBR Fresnel shader
    elif blend == 1 or blend == 4:
        alpha_mode = "mask"
    elif blend == 2:
        # BLEND_ALPHA_BLEND MUST stay smooth alpha-blended (never hijacked to opaque "mask" when op_tex is set,
        # fixing R34 EXT_Lights_Alfa blocking taillights & decal/sticker soft edges!)
        alpha_mode = "blend_pbr"
        if not op_tex and color[3] > 0.92:
            color[3] = 0.42

    if mtype == "CoherentDisplay" or ("display" in lname and "int_" in lname):
        color = [0.05, 0.08, 0.12, 1.0]
        roughness = 0.14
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
        "uv_scale": uv_scale,
        "alpha_mode": alpha_mode,
        "double_sided": int(md.cullMode) == 2 or alpha_mode != "opaque",
        "tex_idx": tex_idx,
        "light_role": light_role,
        "light_color": light_color,
    }


def _validate_batch_light_material(
    mat_idx: int,
    pts_world: np.ndarray,
    tri_count: int,
    materials: List[Dict[str, Any]],
    light_clone_cache: Dict[Tuple[int, str], int],
) -> int:
    """Validate & fix VehicleLight materials per batch:
    1) Never allow giant chassis/body meshes (>5000 tris or Z>1.35m or Y>0.80m) to glow blinding white!
    2) Enforce front (Z > +0.20) vs rear (Z < -0.20) color sanity & resolve generic native EVO VehicleLight roles.
    """
    mat = materials[mat_idx]
    role = mat.get("light_role") or ""
    if not role or len(pts_world) < 3:
        return mat_idx

    span = pts_world.max(axis=0) - pts_world.min(axis=0)
    is_giant_body = (tri_count > 5000) or (float(span[2]) > 1.35) or (float(span[1]) > 0.80)
    if is_giant_body:
        ck = (mat_idx, "disabled")
        if ck not in light_clone_cache:
            cloned = dict(mat)
            cloned["light_role"] = ""
            cloned["light_color"] = [0.0, 0.0, 0.0]
            light_clone_cache[ck] = len(materials)
            materials.append(cloned)
        return light_clone_cache[ck]

    cz = float(pts_world[:, 2].mean())
    lc = mat.get("light_color") or [1.0, 0.96, 0.90]
    nr, ng, nb = float(lc[0]), float(lc[1]), float(lc[2])

    fixed_role = role
    fixed_col = list(lc)
    if role == "auto":
        if cz >= 0.15:
            fixed_role = "head"
            fixed_col = [1.0, 0.96, 0.88] if (nr > 0.8 and ng < 0.25 and nb < 0.25) else list(lc)
        else:
            fixed_role = "rear"
            fixed_col = [1.0, 0.04, 0.01]
    elif cz < -0.20 and role in ("head", "drl"):
        fixed_role = "rear"
        fixed_col = [1.0, 0.04, 0.01]
    elif cz > 0.25 and role in ("rear", "brake"):
        fixed_role = "head"
        fixed_col = [1.0, 0.96, 0.88]
    elif cz > 0.25 and role in ("head", "drl") and (nr > 0.8 and ng < 0.22 and nb < 0.22):
        # Prevent red front headlights (e.g. legacy 512TR front marker sharing headlight slot)
        fixed_role = "blink"
        fixed_col = [1.0, 0.36, 0.02]
    elif cz < -0.20 and role in ("rear", "brake") and (nr > 0.7 and ng > 0.7 and nb > 0.7):
        fixed_col = [1.0, 0.04, 0.01]

    if fixed_role == role and fixed_col == list(lc):
        return mat_idx

    ck = (mat_idx, f"{fixed_role}:{fixed_col[0]:.2f},{fixed_col[1]:.2f},{fixed_col[2]:.2f}")
    if ck not in light_clone_cache:
        cloned = dict(mat)
        cloned["light_role"] = fixed_role
        cloned["light_color"] = fixed_col
        light_clone_cache[ck] = len(materials)
        materials.append(cloned)
    return light_clone_cache[ck]


# ---------------------------------------------------------------------------
# Geometry Packing (Static + Skinned Bone-Aware Exterior Splitting)
# ---------------------------------------------------------------------------

def _mat_msg_to_np(m_msg) -> np.ndarray:
    return np.array(
        [
            [m_msg.m00, m_msg.m01, m_msg.m02, m_msg.m03],
            [m_msg.m10, m_msg.m11, m_msg.m12, m_msg.m13],
            [m_msg.m20, m_msg.m21, m_msg.m22, m_msg.m23],
            [m_msg.m30, m_msg.m31, m_msg.m32, m_msg.m33],
        ],
        dtype=np.float32,
    )


def _compute_world_bone_matrices(lod: Any) -> Dict[str, np.ndarray]:
    """Compute world 4x4 row-vector bind matrix for every bone in a MeshLodData."""
    local_map: Dict[str, np.ndarray] = {}
    parent_map: Dict[str, str] = {}
    for b in lod.bones:
        bu = b.name.upper()
        local_map[bu] = _mat_msg_to_np(b.transform)
        parent_map[bu] = (b.parent or "").upper()

    world_cache: Dict[str, np.ndarray] = {}

    def _resolve(bu: str, depth: int = 0) -> np.ndarray:
        if bu in world_cache:
            return world_cache[bu]
        if bu not in local_map or depth > 32:
            return np.eye(4, dtype=np.float32)
        par = parent_map.get(bu, "")
        if par and par in local_map and par != bu:
            wm = local_map[bu] @ _resolve(par, depth + 1)
        else:
            wm = local_map[bu].copy()
        world_cache[bu] = wm
        return wm

    for bu in list(local_map.keys()):
        _resolve(bu)
    return world_cache


def _extract_evo_popup_animations(
    kr: KsPkgReader,
    kr_evo: Optional[KsPkgReader],
    actor_msg: Any,
    lod: Any,
    bone_world_mats: Dict[str, np.ndarray],
) -> Dict[str, Dict[str, Any]]:
    """Extract pop-up headlight bone animation frames from `ActorData.car.car_animations.lights`."""
    if actor_msg is None:
        return {}
    try:
        anim_list = actor_msg.car.car_animations.lights.animations
        if not anim_list:
            return {}
        anim_path = anim_list[0].path
        if not anim_path:
            return {}
        raw = None
        if kr.has(anim_path):
            raw = kr.read_bytes(anim_path)
        elif kr_evo is not None and kr_evo.has(anim_path):
            raw = kr_evo.read_bytes(anim_path)
        if not raw:
            return {}
        AnimationData = get_message_class("AnimationData")
        ad = AnimationData()
        ad.ParseFromString(raw)
        if not ad.takes:
            return {}
        tk = ad.takes[0]
        tracks_by_up: Dict[str, List[np.ndarray]] = {}
        for tr in tk.tracks:
            if not tr.frames:
                continue
            bu = tr.bone.upper()
            tracks_by_up[bu] = [_mat_msg_to_np(f) for f in tr.frames]

        bone_parent = {b.name.upper(): (b.parent or "").upper() for b in lod.bones}
        out: Dict[str, Dict[str, Any]] = {}
        for bu, frames in tracks_by_up.items():
            if bu == "CAR_BODY" or bu not in bone_world_mats or len(frames) < 2:
                continue
            # Check if this bone (or its animated ancestor) actually moves
            diff = max(float(np.max(np.abs(fr - frames[0]))) for fr in frames)
            par = bone_parent.get(bu, "")
            par_moves = par in tracks_by_up and par != "CAR_BODY"
            if diff < 0.01 and not par_moves:
                continue

            # Compose hierarchical world frame matrices (handling nested pop-up bones!)
            n_f = len(frames)
            sample_ids = np.round(np.linspace(0, n_f - 1, min(n_f, 22))).astype(int)
            world_frames: List[List[float]] = []
            for fi in sample_ids:
                # Walk up parent chain at frame fi
                cur = bu
                m_acc = np.eye(4, dtype=np.float32)
                seen: Set[str] = set()
                while cur and cur != "CAR_BODY" and cur not in seen:
                    seen.add(cur)
                    if cur in tracks_by_up:
                        tf_list = tracks_by_up[cur]
                        f_mat = tf_list[min(int(fi), len(tf_list) - 1)]
                    elif cur in bone_world_mats:
                        m_acc = m_acc @ bone_world_mats[cur]
                        break
                    else:
                        break
                    m_acc = m_acc @ f_mat
                    cur = bone_parent.get(cur, "")
                world_frames.append([round(float(x), 5) for x in m_acc.reshape(-1)])

            bind_w = bone_world_mats[bu]
            try:
                bind_inv = np.linalg.inv(bind_w).astype(np.float32)
            except np.linalg.LinAlgError:
                continue
            out[bu] = {
                "bone": bu,
                "bind_inv": [round(float(x), 5) for x in bind_inv.reshape(-1)],
                "frames": world_frames,
            }
        return out
    except Exception:
        return {}


def _append_packed_mesh(
    pos: np.ndarray,
    nrm: np.ndarray,
    uv: np.ndarray,
    idx: np.ndarray,
    batches: List[Dict[str, Any]],
    part: str,
    mesh_id: str,
    pivot: Tuple[float, float, float],
    blob_parts: List[bytes],
    blob_cursor: List[int],
    popup_anim: Optional[Dict[str, Any]] = None,
    steer_pivot: Optional[Tuple[float, float, float]] = None,
    steer_axis: Optional[Tuple[float, float, float]] = None,
    susp_link: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    if len(pos) < 3 or len(idx) < 3 or not batches:
        return None
    inter = np.empty((len(pos), 8), dtype=np.float32)
    inter[:, 0:3] = pos
    inter[:, 3:6] = nrm
    inter[:, 6:8] = uv

    v_bytes = inter.tobytes()
    i_bytes = idx.astype(np.uint32).tobytes()
    v_off = blob_cursor[0]
    blob_parts.append(v_bytes)
    blob_cursor[0] += len(v_bytes)
    i_off = blob_cursor[0]
    blob_parts.append(i_bytes)
    blob_cursor[0] += len(i_bytes)

    piv_arr = np.array(pivot, dtype=np.float32)
    bmin = pos.min(axis=0) + piv_arr
    bmax = pos.max(axis=0) + piv_arr
    entry: Dict[str, Any] = {
        "id": mesh_id,
        "part": part,
        "pivot": [round(float(pivot[0]), 4), round(float(pivot[1]), 4), round(float(pivot[2]), 4)],
        "v_off": v_off,
        "v_count": int(len(pos)),
        "i_off": i_off,
        "i_count": int(len(idx)),
        "bmin": [float(bmin[0]), float(bmin[1]), float(bmin[2])],
        "bmax": [float(bmax[0]), float(bmax[1]), float(bmax[2])],
        "batches": batches,
    }
    if steer_pivot is not None:
        entry["steer_pivot"] = [
            round(float(steer_pivot[0]), 4),
            round(float(steer_pivot[1]), 4),
            round(float(steer_pivot[2]), 4),
        ]
    if steer_axis is not None:
        entry["steer_axis"] = [
            round(float(steer_axis[0]), 5),
            round(float(steer_axis[1]), 5),
            round(float(steer_axis[2]), 5),
        ]
    if susp_link is not None:
        entry["susp_link"] = susp_link
    if popup_anim is not None:
        entry["popup_anim"] = popup_anim
    return entry


def _pack_mesh_lod_into_blob(
    lod: Any,
    part: str,
    mesh_id: str,
    pivot: Tuple[float, float, float],
    blob_parts: List[bytes],
    blob_cursor: List[int],
    resolve_mat_fn,
    materials: List[Dict[str, Any]],
    light_clone_cache: Dict[Tuple[int, str], int],
    skip_batch_names: Tuple[str, ...] = ("EXT_RIM_BLUR", "EXT_RIM_BLUR_STATIC"),
    local_offset: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    steer_pivot: Optional[Tuple[float, float, float]] = None,
    steer_axis: Optional[Tuple[float, float, float]] = None,
) -> Optional[Dict[str, Any]]:
    """Pack one MeshLodData into interleaved [pos3, nrm3, uv2] float32 + uint32 index stream."""
    pos_raw = np.asarray(lod.positions, dtype=np.float32)
    n_verts = len(pos_raw) // 3
    if n_verts < 3 or len(lod.indices) < 3:
        return None
    pos = np.nan_to_num(pos_raw[: n_verts * 3].reshape(n_verts, 3), nan=0.0, posinf=0.0, neginf=0.0)
    if local_offset != (0.0, 0.0, 0.0):
        pos = pos + np.array(local_offset, dtype=np.float32)

    nrm_raw = np.asarray(lod.normals, dtype=np.float32)
    if len(nrm_raw) >= n_verts * 3:
        nrm = np.nan_to_num(nrm_raw[: n_verts * 3].reshape(n_verts, 3), nan=0.0, posinf=0.0, neginf=0.0)
    else:
        nrm = np.tile(np.array([[0.0, 1.0, 0.0]], dtype=np.float32), (n_verts, 1))

    uv_raw = np.asarray(lod.texcoords, dtype=np.float32)
    if len(uv_raw) >= n_verts * 2:
        uv = np.nan_to_num(uv_raw[: n_verts * 2].reshape(n_verts, 2), nan=0.0, posinf=0.0, neginf=0.0)
    else:
        uv = np.zeros((n_verts, 2), dtype=np.float32)

    idx = np.asarray(lod.indices, dtype=np.uint32)
    piv_arr = np.array(pivot, dtype=np.float32)

    batches: List[Dict[str, Any]] = []
    for bt in lod.batches:
        if bt.indexCount < 3:
            continue
        bnu = bt.name.upper()
        if any(sk in bnu for sk in skip_batch_names):
            continue
        mat_idx = resolve_mat_fn(bt.material or bt.name)
        if materials[mat_idx].get("light_role"):
            sub_idx = idx[int(bt.startIndex) : int(bt.startIndex + bt.indexCount)]
            if len(sub_idx) >= 3:
                sub_pts = pos[sub_idx] + piv_arr
                mat_idx = _validate_batch_light_material(mat_idx, sub_pts, len(sub_idx) // 3, materials, light_clone_cache)
        batches.append(
            {
                "name": bt.name,
                "start": int(bt.startIndex),
                "count": int(bt.indexCount),
                "mat_idx": mat_idx,
            }
        )
    return _append_packed_mesh(
        pos,
        nrm,
        uv,
        idx,
        batches,
        part,
        mesh_id,
        pivot,
        blob_parts,
        blob_cursor,
        steer_pivot=steer_pivot,
        steer_axis=steer_axis,
    )


def _resolve_evo_front_steer_rig(
    kr: KsPkgReader,
    car_root: str,
    bone_world_mats: Dict[str, np.ndarray],
    wheel_hubs: Dict[str, Tuple[float, float, float]],
) -> Tuple[Dict[str, Tuple[float, float, float]], Dict[str, Tuple[float, float, float]], int]:
    """Resolve true 3D front kingpin pivots, 3D kingpin axes (Caster + KPI), and mechanical max steer angle
    for an AC EVO car package.

    Uses authoritative `HUB_LF`/`HUB_RF` position + local `+Y` axis whenever inboard of `WHEEL_LF`/`WHEEL_RF`
    (official AC EVO cars & v0.15.2+ converted mods), with automatic fallback to `CarData` front suspension
    geometry (`tyreBottom -> tyreTop`) and `controls.steer_lock / steerRatio`.
    """
    steer_hubs: Dict[str, Tuple[float, float, float]] = {}
    steer_axes: Dict[str, Tuple[float, float, float]] = {}
    for suf in ("lf", "rf"):
        su = suf.upper()
        wpos = wheel_hubs[suf]
        bm = bone_world_mats.get(f"HUB_{su}")
        if bm is not None:
            hp = bm[3, :3]
            hy = bm[1, :3]
            if np.all(np.isfinite(hp)):
                dx_in = abs(wpos[0]) - abs(float(hp[0]))
                sep = math.hypot(float(hp[0]) - wpos[0], float(hp[2]) - wpos[2])
                if 0.015 <= dx_in <= 0.28 and 0.015 <= sep <= 0.30:
                    steer_hubs[suf] = (float(hp[0]), float(hp[1]), float(hp[2]))
                    yn = float(np.linalg.norm(hy))
                    if np.all(np.isfinite(hy)) and yn > 0.5 and abs(float(hy[1]) / yn) > 0.75:
                        ay = hy / yn
                        if ay[1] < 0.0:
                            ay = -ay
                        steer_axes[suf] = (float(ay[0]), float(ay[1]), float(ay[2]))
                    else:
                        steer_axes[suf] = (0.0, 1.0, 0.0)

    # Read CarData for max mechanical steering angle (e.g. F1 = 20 deg, 312T = 19 deg, Road/GT = 30-32 deg)
    # and fallback suspension geometry when HUB == WHEEL (legacy/third-party mods like Skoda Kodiaq GT).
    kp_dx = 0.065
    kp_dz = 0.0
    cd_axis_lf = (0.0, 1.0, 0.0)
    max_steer_deg = 32
    try:
        CarData = get_message_class("CarData")
        cd_cands = [
            e.path
            for e in kr.find_by_prefix(car_root)
            if e.path.lower().endswith((".cardata", ".car")) and "\\data\\" in e.path.lower()
        ]
        if cd_cands:
            cd = CarData()
            cd.ParseFromString(kr.read_bytes(cd_cands[0]))
            lock = float(getattr(cd.controls, "steer_lock", 0.0) or 0.0)
            ratio = abs(float(getattr(cd.controls, "steerRatio", 0.0) or 0.0))
            if lock > 60.0 and ratio > 2.5:
                max_steer_deg = max(18, min(32, int(round(lock / ratio))))
            sg = cd.suspensions.suspension_geometry_front
            dw = sg.dW_data
            st = sg.strut
            if abs(dw.tyreTop.x) > 0.005 or abs(dw.tyreBottom.x) > 0.005:
                tx, ty, tz = float(dw.tyreTop.x), float(dw.tyreTop.y), float(dw.tyreTop.z)
                bx, by, bz = float(dw.tyreBottom.x), float(dw.tyreBottom.y), float(dw.tyreBottom.z)
                if (ty - by) > 0.04:
                    t = max(0.0, min(1.0, (0.0 - by) / (ty - by)))
                    raw_dx = bx + t * (tx - bx)
                    raw_dz = bz + t * (tz - bz)
                    av = np.array([-(tx - bx), ty - by, tz - bz], dtype=np.float64)
                    an = float(np.linalg.norm(av))
                    if an > 1e-4 and av[1] / an > 0.85:
                        cd_axis_lf = (float(av[0] / an), float(av[1] / an), float(av[2] / an))
                else:
                    raw_dx = 0.5 * (bx + tx)
                    raw_dz = 0.5 * (bz + tz)
                if raw_dx > 0.01:
                    kp_dx = max(0.045, min(0.100, raw_dx))
                    kp_dz = max(-0.035, min(0.035, raw_dz))
            elif abs(st.tyreBottomWB.x) > 0.005:
                kp_dx = max(0.045, min(0.100, float(st.tyreBottomWB.x)))
                kp_dz = max(-0.035, min(0.035, float(st.tyreBottomWB.z)))
    except Exception:
        pass

    for suf in ("lf", "rf"):
        if suf in steer_hubs:
            # If HUB bone was vertical identity (e.g. SF-25) but CarData has real KPI+Caster, adopt it only if needed
            steer_axes.setdefault(suf, (0.0, 1.0, 0.0))
            continue
        wx, wy, wz = wheel_hubs[suf]
        sign = 1.0 if wx >= 0.0 else -1.0
        steer_hubs[suf] = (sign * max(0.25, abs(wx) - kp_dx), wy, wz + kp_dz)
        steer_axes[suf] = cd_axis_lf if suf == "lf" else (-cd_axis_lf[0], cd_axis_lf[1], cd_axis_lf[2])
    return steer_hubs, steer_axes, max_steer_deg


def _pack_skinned_exterior_lod(
    lod: Any,
    wheel_hubs: Dict[str, Tuple[float, float, float]],
    steer_hubs: Dict[str, Tuple[float, float, float]],
    steer_axes: Dict[str, Tuple[float, float, float]],
    bone_world_mats: Dict[str, np.ndarray],
    popup_anims: Dict[str, Dict[str, Any]],
    blob_parts: List[bytes],
    blob_cursor: List[int],
    resolve_mat_fn,
    materials: List[Dict[str, Any]],
    light_clone_cache: Dict[Tuple[int, str], int],
) -> List[Dict[str, Any]]:
    """Split a skinned exterior MeshLodData by bone group into static body, rotating brake discs,
    steering calipers/knuckles, and animated pop-up headlight pods!
    """
    pos_raw = np.asarray(lod.positions, dtype=np.float32)
    n_verts = len(pos_raw) // 3
    if n_verts < 3 or len(lod.indices) < 3:
        return []
    pos = np.nan_to_num(pos_raw[: n_verts * 3].reshape(n_verts, 3), nan=0.0, posinf=0.0, neginf=0.0)
    nrm_raw = np.asarray(lod.normals, dtype=np.float32)
    nrm = (
        np.nan_to_num(nrm_raw[: n_verts * 3].reshape(n_verts, 3), nan=0.0, posinf=0.0, neginf=0.0)
        if len(nrm_raw) >= n_verts * 3
        else np.tile(np.array([[0.0, 1.0, 0.0]], dtype=np.float32), (n_verts, 1))
    )
    uv_raw = np.asarray(lod.texcoords, dtype=np.float32)
    uv = (
        np.nan_to_num(uv_raw[: n_verts * 2].reshape(n_verts, 2), nan=0.0, posinf=0.0, neginf=0.0)
        if len(uv_raw) >= n_verts * 2
        else np.zeros((n_verts, 2), dtype=np.float32)
    )
    idx = np.asarray(lod.indices, dtype=np.uint32)

    has_bones = bool(lod.bones) and len(lod.boneIndices) >= n_verts * 4
    if not has_bones:
        ent = _pack_mesh_lod_into_blob(
            lod, "exterior", "exterior", (0.0, 0.0, 0.0), blob_parts, blob_cursor, resolve_mat_fn, materials, light_clone_cache
        )
        return [ent] if ent else []

    v_bone = np.asarray(lod.boneIndices[: n_verts * 4], dtype=np.float32).reshape(n_verts, 4)[:, 0].astype(np.int32)
    bone_names = [b.name.upper() for b in lod.bones]

    # Map each bone index -> showroom part key
    # In official AC EVO (SF-25, Giulia GTAm, RX-7 FD, 296 GT3), BOTH HUB_* (steering upright/brake duct)
    # and SUSP_* (steering caliper) rotate around the front kingpin, while SUSP_STEER_* (track rod / tie-rod)
    # and SUSP_PUSHROD_* / SUSP_PULLROD_* solve real-time 2-point linkage kinematics!
    bone_to_part: Dict[int, str] = {}
    popup_part_meta: Dict[str, Dict[str, Any]] = {}
    susp_link_meta: Dict[str, Dict[str, Any]] = {}
    for bi, bn in enumerate(bone_names):
        if bn in popup_anims:
            pkey = f"popup_{bn.lower()}"
            bone_to_part[bi] = pkey
            popup_part_meta[pkey] = popup_anims[bn]
            continue
        assigned = "exterior"
        for suf in ("LF", "RF"):
            sl = suf.lower()
            sign = 1.0 if suf == "LF" else -1.0
            if bn == f"SUSP_STEER_{suf}":
                l_pts = pos[v_bone == bi]
                if len(l_pts) >= 4:
                    x_abs = l_pts[:, 0] * sign
                    x_min, x_max = float(x_abs.min()), float(x_abs.max())
                    if (x_max - x_min) >= 0.14:
                        tip = l_pts[x_abs >= x_max - 0.025].mean(axis=0)
                        inb = l_pts[x_abs <= x_min + 0.045].mean(axis=0)
                        dm = bone_world_mats.get(f"DIR_{bn}")
                        if dm is None:
                            dm = bone_world_mats.get(f"{bn}_DIR")
                        bm_self = bone_world_mats.get(bn)
                        p_in = tuple(float(v) for v in dm[3, :3]) if dm is not None else tuple(float(v) for v in inb)
                        if bm_self is not None and abs(float(bm_self[3, 0])) > 0.40:
                            p_out = tuple(float(v) for v in bm_self[3, :3])
                        else:
                            p_out = tuple(float(v) for v in tip)
                        pkey = f"steer_link_{sl}"
                        assigned = pkey
                        sp = steer_hubs.get(sl, wheel_hubs[sl])
                        sa = steer_axes.get(sl, (0.0, 1.0, 0.0))
                        susp_link_meta[pkey] = {
                            "mode": "rack",
                            "side": sl,
                            "p_in": [round(p_in[0], 4), round(p_in[1], 4), round(p_in[2], 4)],
                            "p_out": [round(p_out[0], 4), round(p_out[1], 4), round(p_out[2], 4)],
                            "steer_pivot": [round(sp[0], 4), round(sp[1], 4), round(sp[2], 4)],
                            "steer_axis": [round(sa[0], 5), round(sa[1], 5), round(sa[2], 5)],
                        }
                break
            if bn in (f"SUSP_PUSHROD_{suf}", f"SUSP_PULLROD_{suf}"):
                l_pts = pos[v_bone == bi]
                if len(l_pts) >= 4:
                    x_abs = l_pts[:, 0] * sign
                    x_min, x_max = float(x_abs.min()), float(x_abs.max())
                    if (x_max - x_min) >= 0.14:
                        tip = l_pts[x_abs >= x_max - 0.025].mean(axis=0)
                        inb = l_pts[x_abs <= x_min + 0.045].mean(axis=0)
                        dm = bone_world_mats.get(f"DIR_{bn}")
                        bm_self = bone_world_mats.get(bn)
                        p_out = tuple(float(v) for v in dm[3, :3]) if dm is not None else tuple(float(v) for v in tip)
                        if bm_self is not None and abs(float(bm_self[3, 0])) < 0.36:
                            p_in = tuple(float(v) for v in bm_self[3, :3])
                        else:
                            p_in = tuple(float(v) for v in inb)
                        pkey = f"rod_link_{sl}"
                        assigned = pkey
                        sp = steer_hubs.get(sl, wheel_hubs[sl])
                        sa = steer_axes.get(sl, (0.0, 1.0, 0.0))
                        susp_link_meta[pkey] = {
                            "mode": "rocker",
                            "side": sl,
                            "p_in": [round(p_in[0], 4), round(p_in[1], 4), round(p_in[2], 4)],
                            "p_out": [round(p_out[0], 4), round(p_out[1], 4), round(p_out[2], 4)],
                            "steer_pivot": [round(sp[0], 4), round(sp[1], 4), round(sp[2], 4)],
                            "steer_axis": [round(sa[0], 5), round(sa[1], 5), round(sa[2], 5)],
                        }
                break
        if assigned != "exterior":
            bone_to_part[bi] = assigned
            continue
        for suf in ("LF", "RF", "LR", "RR"):
            sl = suf.lower()
            if bn == f"DISC_{suf}":
                assigned = f"disc_{sl}"
                break
            if bn == f"SUSP_{suf}":
                assigned = f"caliper_{sl}"
                break
            if bn == f"HUB_{suf}":
                h_pts = pos[v_bone == bi]
                if len(h_pts) > 0:
                    # Keep legacy chassis-spanning wishbones on exterior; steer true upright/knuckle/duct hubs!
                    is_chassis_arm = (
                        float(np.min(np.abs(h_pts[:, 0]))) < 0.35
                        and float(h_pts[:, 0].max() - h_pts[:, 0].min()) > 0.25
                    )
                    if not is_chassis_arm:
                        assigned = f"caliper_{sl}"
                break
        bone_to_part[bi] = assigned

    # Partition triangles per (part_key, batch_name, mat_idx)
    part_batches: Dict[str, List[Tuple[str, int, np.ndarray]]] = {}
    for bt in lod.batches:
        if bt.indexCount < 3:
            continue
        bnu = bt.name.upper()
        if any(sk in bnu for sk in ("EXT_RIM_BLUR", "EXT_RIM_BLUR_STATIC")):
            continue
        mat_idx = resolve_mat_fn(bt.material or bt.name)
        sub_i = idx[int(bt.startIndex) : int(bt.startIndex + bt.indexCount)]
        n_tris = len(sub_i) // 3
        if n_tris == 0:
            continue
        tris = sub_i[: n_tris * 3].reshape(n_tris, 3)

        if materials[mat_idx].get("light_role"):
            sub_pts = pos[tris.reshape(-1)]
            mat_idx = _validate_batch_light_material(mat_idx, sub_pts, n_tris, materials, light_clone_cache)

        tri_b = v_bone[tris[:, 0]]
        uniq_b = np.unique(tri_b)
        if len(uniq_b) == 1:
            pk = bone_to_part.get(int(uniq_b[0]), "exterior")
            part_batches.setdefault(pk, []).append((bt.name, mat_idx, tris))
        else:
            # Group by target part_key
            by_pk: Dict[str, List[np.ndarray]] = {}
            for bi in uniq_b:
                pk = bone_to_part.get(int(bi), "exterior")
                by_pk.setdefault(pk, []).append(tris[tri_b == bi])
            for pk, tlist in by_pk.items():
                part_batches.setdefault(pk, []).append((bt.name, mat_idx, np.concatenate(tlist, axis=0)))

    entries: List[Dict[str, Any]] = []
    for pkey, b_items in part_batches.items():
        steer_piv: Optional[Tuple[float, float, float]] = None
        steer_ax: Optional[Tuple[float, float, float]] = None
        slink: Optional[Dict[str, Any]] = susp_link_meta.get(pkey)
        if slink is not None:
            po = slink["p_out"]
            pivot = (float(po[0]), float(po[1]), float(po[2]))
        elif pkey.startswith("disc_"):
            suf = pkey[5:]
            pivot = wheel_hubs[suf]
            steer_piv = steer_hubs.get(suf)
            steer_ax = steer_axes.get(suf)
        elif pkey.startswith("caliper_"):
            suf = pkey[8:]
            pivot = wheel_hubs[suf]
            steer_piv = steer_hubs.get(suf)
            steer_ax = steer_axes.get(suf)
        else:
            pivot = (0.0, 0.0, 0.0)
        piv_arr = np.array(pivot, dtype=np.float32)

        # Compact unique vertices used by this part
        all_t = np.concatenate([t for _, _, t in b_items], axis=0)
        uniq_v, inv_all = np.unique(all_t.reshape(-1), return_inverse=True)
        local_pos = pos[uniq_v] - piv_arr
        local_nrm = nrm[uniq_v]
        local_uv = uv[uniq_v]

        # Skip invisible 1-tri degenerate dummy EXT_DISC batches
        if pkey.startswith("disc_") and len(all_t) <= 2 and float(np.max(local_pos.max(axis=0) - local_pos.min(axis=0))) < 1e-3:
            continue

        new_batches: List[Dict[str, Any]] = []
        cursor = 0
        for bname, mat_idx, tris in b_items:
            cnt = int(len(tris) * 3)
            new_batches.append({"name": bname, "start": cursor, "count": cnt, "mat_idx": mat_idx})
            cursor += cnt

        ent = _append_packed_mesh(
            local_pos,
            local_nrm,
            local_uv,
            inv_all.astype(np.uint32),
            new_batches,
            part=pkey,
            mesh_id=pkey,
            pivot=pivot,
            blob_parts=blob_parts,
            blob_cursor=blob_cursor,
            popup_anim=popup_part_meta.get(pkey),
            steer_pivot=steer_piv,
            steer_axis=steer_ax,
            susp_link=slink,
        )
        if ent is not None:
            entries.append(ent)

    return entries


def _select_lod(mesh_msg: Any, max_tris_pref: int = 260000) -> Any:
    if not mesh_msg.lods:
        return None
    lod0 = mesh_msg.lods[0]
    if len(lod0.indices) // 3 <= max_tris_pref or len(mesh_msg.lods) == 1:
        return lod0
    for lod in mesh_msg.lods[1:]:
        if 8000 <= len(lod.indices) // 3 <= max_tris_pref:
            return lod
    return lod0


# ---------------------------------------------------------------------------
# 1. AC EVO Installed `.kspkg` Car Showroom Builder
# ---------------------------------------------------------------------------

def build_evo_car_showroom(mod_id: str, env: Optional[AceEnvironment] = None) -> ShowroomScene:
    """Extract full 3D OpenGL 3.3 showroom scene from an installed AC EVO car `.kspkg`."""
    env = env or detect_environment()
    pkg = env.mods_dir / f"{mod_id}.kspkg"
    if not pkg.is_file():
        pkg = env.mods_dir / f"{mod_id}.kspkg.disabled"
    if not pkg.is_file():
        raise FileNotFoundError(f"Car mod package not found: {mod_id}")

    get_message_class("MeshData", env.sdk_editor_exe or env.evo_game_exe)
    MeshData = get_message_class("MeshData")
    ActorData = get_message_class("ActorData")
    ModContent = get_message_class("ModdedCarContentData")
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

    # Parse ActorData for authoritative body/interior/rim/tyre paths + pop-up animations!
    actor_msg = None
    actor_path = f"{car_root}\\{cname}.actor"
    if not kr.has(actor_path):
        ac_cands = [e.path for e in kr.find_by_prefix(car_root) if e.path.lower().endswith(".actor")]
        if ac_cands:
            actor_path = ac_cands[0]
    if kr.has(actor_path):
        try:
            actor_msg = ActorData()
            actor_msg.ParseFromString(kr.read_bytes(actor_path))
        except Exception:
            actor_msg = None

    materials: List[Dict[str, Any]] = []
    mat_idx_map: Dict[str, int] = {}
    tex_map: Dict[Tuple[str, str], int] = {}
    tex_sources: List[Tuple[str, Any]] = []
    light_clone_cache: Dict[Tuple[int, str], int] = {}

    def resolve_mat(mp: str) -> int:
        k = (mp or "").lower()
        if k not in mat_idx_map:
            mat_idx_map[k] = len(materials)
            materials.append(_parse_evo_material(kr, kr_evo, mp, pkg, tex_map, tex_sources))
        return mat_idx_map[k]

    def _read_mesh_from_pkgs(mpath: str) -> Optional[Any]:
        if not mpath:
            return None
        raw = None
        if kr.has(mpath):
            raw = kr.read_bytes(mpath)
        elif kr_evo is not None and kr_evo.has(mpath):
            raw = kr_evo.read_bytes(mpath)
        if not raw:
            return None
        m = MeshData()
        m.ParseFromString(raw)
        return m

    blob_parts: List[bytes] = []
    blob_cursor = [0]
    mesh_entries: List[Dict[str, Any]] = []
    wheel_hubs: Dict[str, Tuple[float, float, float]] = {
        "lf": (0.80, 0.33, 1.35),
        "rf": (-0.80, 0.33, 1.35),
        "lr": (0.82, 0.34, -1.35),
        "rr": (-0.82, 0.34, -1.35),
    }
    steer_hubs: Dict[str, Tuple[float, float, float]] = {}
    steer_axes: Dict[str, Tuple[float, float, float]] = {}
    max_steer_deg = 32

    # 1. Exterior mesh (+ real wheel pivots + skinned disc/caliper/pop-up bone splitting!)
    ext_path = ""
    if actor_msg is not None and actor_msg.car.base_meshes.body_mesh:
        ext_path = actor_msg.car.base_meshes.body_mesh
    if not ext_path or not (kr.has(ext_path) or (kr_evo and kr_evo.has(ext_path))):
        ext_path = f"{car_root}\\meshes\\{cname}_exterior.mesh"
    if not kr.has(ext_path):
        cands = [
            e.path
            for e in kr.find_by_prefix(f"{car_root}\\meshes\\")
            if e.path.lower().endswith(".mesh")
            and not any(bad in e.path.lower() for bad in ("collider", "rim", "blur", "tyre", "tire", "interior"))
        ]
        if cands:
            ext_path = sorted(cands, key=lambda s: ("exterior" not in s.lower(), len(s)))[0]

    ext_m = _read_mesh_from_pkgs(ext_path)
    if ext_m is not None:
        lod = _select_lod(ext_m, max_tris_pref=420000)
        if lod is not None:
            bone_world_mats = _compute_world_bone_matrices(lod)
            for suf in ("lf", "rf", "lr", "rr"):
                su = suf.upper()
                bm = bone_world_mats.get(f"WHEEL_{su}")
                if bm is None:
                    bm = bone_world_mats.get(f"SUSP_{su}")
                if bm is None:
                    bm = bone_world_mats.get(f"HUB_{su}")
                if bm is not None:
                    p = bm[3, :3]
                    if np.all(np.isfinite(p)) and float(np.linalg.norm(p)) > 0.05:
                        wheel_hubs[suf] = (float(p[0]), float(p[1]), float(p[2]))

            steer_hubs, steer_axes, max_steer_deg = _resolve_evo_front_steer_rig(kr, car_root, bone_world_mats, wheel_hubs)
            popup_anims = _extract_evo_popup_animations(kr, kr_evo, actor_msg, lod, bone_world_mats)
            ext_entries = _pack_skinned_exterior_lod(
                lod,
                wheel_hubs,
                steer_hubs,
                steer_axes,
                bone_world_mats,
                popup_anims,
                blob_parts,
                blob_cursor,
                resolve_mat,
                materials,
                light_clone_cache,
            )
            mesh_entries.extend(ext_entries)

    # 2. Interior mesh
    int_path = ""
    if actor_msg is not None and actor_msg.car.base_meshes.interior.mesh_path:
        int_path = actor_msg.car.base_meshes.interior.mesh_path
    if not int_path or not (kr.has(int_path) or (kr_evo and kr_evo.has(int_path))):
        int_path = f"{car_root}\\meshes\\{cname}_interior.mesh"
    int_m = _read_mesh_from_pkgs(int_path)
    if int_m is not None:
        lod = _select_lod(int_m, max_tris_pref=260000)
        if lod is not None:
            ent = _pack_mesh_lod_into_blob(
                lod, "interior", "interior", (0.0, 0.0, 0.0), blob_parts, blob_cursor, resolve_mat, materials, light_clone_cache
            )
            if ent:
                mesh_entries.append(ent)

    # 3. Four wheel rims (prefer ActorData base_meshes.rim_fl..rr, fallback to {cname}_rim_{suf}.mesh)
    actor_rim_slots = {
        "lf": "rim_fl",
        "rf": "rim_fr",
        "lr": "rim_rl",
        "rr": "rim_rr",
    }
    for suf in ("lf", "rf", "lr", "rr"):
        rp = ""
        r_off = (0.0, 0.0, 0.0)
        if actor_msg is not None:
            slot = getattr(actor_msg.car.base_meshes, actor_rim_slots[suf], None)
            if slot and slot.mesh_path:
                rp = slot.mesh_path
                ap = slot.attachment_transform.position
                r_off = (float(ap.x), float(ap.y), float(ap.z))
        if not rp or not (kr.has(rp) or (kr_evo and kr_evo.has(rp))):
            rp = f"{car_root}\\meshes\\{cname}_rim_{suf}.mesh"
            if not kr.has(rp):
                rp = f"{car_root}\\meshes\\{cname}_rim_lf.mesh"
        rm = _read_mesh_from_pkgs(rp)
        if rm is not None:
            lod = _select_lod(rm, max_tris_pref=90000)
            if lod is not None:
                ent = _pack_mesh_lod_into_blob(
                    lod,
                    f"wheel_{suf}",
                    f"rim_{suf}",
                    wheel_hubs[suf],
                    blob_parts,
                    blob_cursor,
                    resolve_mat,
                    materials,
                    light_clone_cache,
                    local_offset=r_off,
                    steer_pivot=steer_hubs.get(suf),
                    steer_axis=steer_axes.get(suf),
                )
                if ent:
                    mesh_entries.append(ent)

    # 4. Four tyres: check ActorData base_meshes.tyre_fl..rr FIRST (handles Skoda Kodiaq GT custom tyres + official EVO tyres!),
    #    then fallback to .tyremesh declarations.
    actor_tyre_slots = {"lf": "tyre_fl", "rf": "tyre_fr", "lr": "tyre_rl", "rr": "tyre_rr"}
    loaded_tyre_corners: Set[str] = set()
    if actor_msg is not None:
        for suf in ("lf", "rf", "lr", "rr"):
            slot = getattr(actor_msg.car.base_meshes, actor_tyre_slots[suf], None)
            if not slot or not slot.mesh_path or "dummy" in slot.mesh_path.lower():
                continue
            tm_msg = _read_mesh_from_pkgs(slot.mesh_path)
            if tm_msg is None:
                continue
            lod = _select_lod(tm_msg, max_tris_pref=60000)
            if lod is None:
                continue
            ap = slot.attachment_transform.position
            t_off = (float(ap.x), float(ap.y), float(ap.z))
            ent = _pack_mesh_lod_into_blob(
                lod,
                f"wheel_{suf}",
                f"tyre_{suf}",
                wheel_hubs[suf],
                blob_parts,
                blob_cursor,
                resolve_mat,
                materials,
                light_clone_cache,
                local_offset=t_off,
                steer_pivot=steer_hubs.get(suf),
                steer_axis=steer_axes.get(suf),
            )
            if ent:
                mesh_entries.append(ent)
                loaded_tyre_corners.add(suf)

    if len(loaded_tyre_corners) < 4:
        tyre_paths: Dict[str, str] = {}
        for e in kr._entries.values():
            if e.path.lower().endswith(".tyremesh") and "dummy" not in e.path.lower():
                try:
                    tm = TyreMeshData()
                    tm.ParseFromString(kr.read_bytes(e.path))
                    if tm.mesh_path and "dummy" not in tm.mesh_path.lower():
                        ln = e.path.lower()
                        if "rear" in ln or "_r" in ln:
                            tyre_paths["rear"] = tm.mesh_path
                        else:
                            tyre_paths["front"] = tm.mesh_path
                except Exception:
                    pass
        for suf in ("lf", "rf", "lr", "rr"):
            if suf in loaded_tyre_corners:
                continue
            tp = tyre_paths.get("front" if suf in ("lf", "rf") else "rear")
            if not tp:
                continue
            tmsg = _read_mesh_from_pkgs(tp)
            if tmsg is None:
                continue
            lod = _select_lod(tmsg, max_tris_pref=40000)
            if lod is not None:
                ent = _pack_mesh_lod_into_blob(
                    lod,
                    f"wheel_{suf}",
                    f"tyre_{suf}",
                    wheel_hubs[suf],
                    blob_parts,
                    blob_cursor,
                    resolve_mat,
                    materials,
                    light_clone_cache,
                    steer_pivot=steer_hubs.get(suf),
                    steer_axis=steer_axes.get(suf),
                )
                if ent:
                    mesh_entries.append(ent)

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
        max_steer_deg=max_steer_deg,
    )


# ---------------------------------------------------------------------------
# 2. Unconverted AC1 `.kn5` Car Folder Showroom Builder
# ---------------------------------------------------------------------------

def _extract_ac1_popup_map(kn5: Ac1Kn5, car_dir: Path, lights_ini: Dict[str, Dict[str, str]]) -> Tuple[Dict[str, str], Dict[str, Dict[str, Any]]]:
    """Extract live pop-up headlight node animations directly from AC1 `animations/lights.ksanim`."""
    ksanim = discover_popup_lights_ksanim(car_dir, lights_ini)
    if ksanim is None or not ksanim.tracks:
        return {}, {}

    node_idx_by_up: Dict[str, int] = {}
    for ni, nd in enumerate(kn5.nodes):
        nu = nd.name.upper()
        if nu not in node_idx_by_up or (nd.node_type == 1 and kn5.nodes[node_idx_by_up[nu]].node_type != 1):
            node_idx_by_up[nu] = ni

    def _anc(ni: int) -> List[str]:
        res: List[str] = []
        cur = ni
        seen: Set[int] = set()
        while 0 <= cur < len(kn5.nodes) and cur not in seen:
            seen.add(cur)
            res.append(kn5.nodes[cur].name.upper())
            cur = kn5.nodes[cur].parent_idx
        res.reverse()
        return res

    bad_anc = ("COCKPIT", "INT_BASE", "INTERIOR", "STEER_", "DRIVER:", "AC_CREW", "WHEEL_", "RIM_", "HUB_", "SUSP_", "DISC_", "COLLIDER")
    bad_self = ("STALK", "SWITCH", "BUTTON", "PEDAL", "WIPER", "DOOR", "HOOD", "WING", "SPOILER")

    moving: Set[int] = set()
    for t_up, tr in ksanim.tracks.items():
        if t_up not in node_idx_by_up or len(tr.frames) < 2:
            continue
        ni = node_idx_by_up[t_up]
        anc = _anc(ni)
        if any(b in tok for tok in anc for b in bad_anc):
            continue
        if any(b in t_up for b in bad_self) and not any(k in t_up for k in ("LIGHT", "HEAD", "POPUP", "LAMP", "HL_")):
            continue
        if float(np.max(np.abs(tr.frames - tr.frames[0:1]))) > 0.015:
            moving.add(ni)

    if not moving:
        return {}, {}

    node_to_part: Dict[str, str] = {}
    part_meta: Dict[str, Dict[str, Any]] = {}
    for ni in sorted(moving):
        nd = kn5.nodes[ni]
        nu = nd.name.upper()
        tr = ksanim.tracks[nu]
        p_idx = nd.parent_idx
        p_world = kn5.nodes[p_idx].world_matrix.astype(np.float32) if 0 <= p_idx < len(kn5.nodes) else np.eye(4, dtype=np.float32)
        world_fr = np.einsum("nij,jk->nik", tr.frames.astype(np.float32), p_world)
        bind_w = nd.world_matrix.astype(np.float32)
        if float(np.max(np.abs(world_fr[-1] - bind_w))) + 0.05 < float(np.max(np.abs(world_fr[0] - bind_w))):
            world_fr = world_fr[::-1].copy()
        s_ids = np.round(np.linspace(0, len(world_fr) - 1, min(len(world_fr), 22))).astype(int)
        sampled = world_fr[s_ids]
        try:
            bind_inv = np.linalg.inv(bind_w).astype(np.float32)
        except np.linalg.LinAlgError:
            continue
        pkey = f"popup_{nu.lower()}"
        node_to_part[nu] = pkey
        part_meta[pkey] = {
            "bone": nu,
            "bind_inv": [round(float(x), 5) for x in bind_inv.reshape(-1)],
            "frames": [[round(float(x), 5) for x in f.reshape(-1)] for f in sampled],
        }
    return node_to_part, part_meta


def build_ac1_car_showroom(car_id_or_path: str, env: Optional[AceEnvironment] = None) -> ShowroomScene:
    """Extract full 3D OpenGL 3.3 showroom scene directly from an unencrypted AC1 car folder."""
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

    # Read lights.ini, blurred_objects.ini, suspensions.ini & car.ini from data/ with data.acd fallback!
    lights_ini: Dict[str, Dict[str, str]] = {}
    blur_ini: Dict[str, Dict[str, str]] = {}
    susp_ini: Dict[str, Dict[str, str]] = {}
    car_ini: Dict[str, Dict[str, str]] = {}
    if (p / "data" / "lights.ini").is_file():
        lights_ini = parse_ini((p / "data" / "lights.ini").read_text(encoding="utf-8", errors="replace"))
    if (p / "data" / "blurred_objects.ini").is_file():
        blur_ini = parse_ini((p / "data" / "blurred_objects.ini").read_text(encoding="utf-8", errors="replace"))
    if (p / "data" / "suspensions.ini").is_file():
        susp_ini = parse_ini((p / "data" / "suspensions.ini").read_text(encoding="utf-8", errors="replace"))
    if (p / "data" / "car.ini").is_file():
        car_ini = parse_ini((p / "data" / "car.ini").read_text(encoding="utf-8", errors="replace"))
    if (not lights_ini or not blur_ini or not susp_ini or not car_ini) and (p / "data.acd").is_file():
        try:
            acd_files = read_acd_archive(p / "data.acd", p.name)
            if not lights_ini and acd_files.get("lights.ini"):
                lights_ini = parse_ini(acd_files["lights.ini"].decode("utf-8", errors="replace"))
            if not blur_ini and acd_files.get("blurred_objects.ini"):
                blur_ini = parse_ini(acd_files["blurred_objects.ini"].decode("utf-8", errors="replace"))
            if not susp_ini and acd_files.get("suspensions.ini"):
                susp_ini = parse_ini(acd_files["suspensions.ini"].decode("utf-8", errors="replace"))
            if not car_ini and acd_files.get("car.ini"):
                car_ini = parse_ini(acd_files["car.ini"].decode("utf-8", errors="replace"))
        except Exception:
            pass

    blur_nodes: Set[str] = set()
    for sk, sec in blur_ini.items():
        if sk.upper().startswith("OBJECT_"):
            bn = (sec.get("NAME") or "").strip()
            if bn and parse_float_str(sec.get("MIN_SPEED"), 0.0) > 0.0:
                blur_nodes.add(bn.upper())

    display_name = p.name
    brand = ""
    ui_json = p / "ui" / "ui_car.json"
    if ui_json.is_file():
        try:
            raw_j = re.sub(r",\s*([}\]])", r"\1", ui_json.read_text(encoding="utf-8-sig", errors="replace"))
            obj = json.loads(raw_j)
            display_name = str(obj.get("name") or display_name)
            brand = str(obj.get("brand") or "")
        except Exception:
            pass

    # Pick the first real skin folder containing actual car texture overrides (never stop on preview.jpg/livery.png!)
    _UI_SKIN_META = {"preview.jpg", "preview.jpeg", "preview.png", "livery.png", "livery.jpg", "livery.jpeg"}
    skin_tex_overrides: Dict[str, Path] = {}
    skins_dir = p / "skins"
    if skins_dir.is_dir():
        for sdir in sorted(d for d in skins_dir.iterdir() if d.is_dir()):
            cand_ov: Dict[str, Path] = {}
            for tf in sdir.iterdir():
                if tf.is_file() and tf.suffix.lower() in (".dds", ".png", ".jpg", ".jpeg"):
                    ln_tf = tf.name.lower()
                    if ln_tf not in _UI_SKIN_META:
                        cand_ov[ln_tf] = tf
            if cand_ov:
                skin_tex_overrides = cand_ov
                break

    kn5_tex_lower: Dict[str, bytes] = {}
    for kt, tex_obj in kn5.textures.items():
        if tex_obj.data:
            kn5_tex_lower[kt.lower()] = tex_obj.data

    def _resolve_ac1_src(tname: str) -> Optional[Tuple[str, Any]]:
        if not tname:
            return None
        lk = tname.lower().replace("/", "\\").split("\\")[-1]
        if lk in ("", "null.dds", "null.png"):
            return None
        if lk in skin_tex_overrides:
            return ("file", str(skin_tex_overrides[lk]))
        if tname in kn5.textures and kn5.textures[tname].data:
            return ("raw", kn5.textures[tname].data)
        if lk in kn5_tex_lower:
            return ("raw", kn5_tex_lower[lk])
        return None

    def _read_ac1_src_bytes(src: Optional[Tuple[str, Any]]) -> Optional[bytes]:
        if src is None:
            return None
        try:
            return Path(src[1]).read_bytes() if src[0] == "file" else src[1]
        except Exception:
            return None

    tex_map: Dict[Any, int] = {}
    tex_sources: List[Tuple[str, Any]] = []

    def _get_ac1_tex(tname: str, rgb_scale: float = 1.0) -> Optional[int]:
        src = _resolve_ac1_src(tname)
        if src is None:
            return None
        lk = tname.lower().replace("/", "\\").split("\\")[-1]
        key = (lk, round(rgb_scale, 2))
        if key in tex_map:
            return tex_map[key]
        idx_t = len(tex_sources)
        tex_map[key] = idx_t
        if rgb_scale < 0.99:
            tex_sources.append(("ac1_scaled", (src[0], src[1], float(rgb_scale))))
        else:
            tex_sources.append(src)
        return idx_t

    def _get_ac1_baked_tex(diff_name: str, det_name: str, is_paint: bool, rgb_scale: float) -> Optional[int]:
        d_src = _resolve_ac1_src(diff_name)
        det_src = _resolve_ac1_src(det_name)
        if d_src is None or det_src is None:
            return _get_ac1_tex(diff_name, rgb_scale=rgb_scale)
        k_d = diff_name.lower().replace("/", "\\").split("\\")[-1]
        k_det = det_name.lower().replace("/", "\\").split("\\")[-1]
        key = ("baked", k_d, k_det, bool(is_paint), round(rgb_scale, 2))
        if key in tex_map:
            return tex_map[key]
        idx_t = len(tex_sources)
        tex_map[key] = idx_t
        tex_sources.append(("ac1_baked", (d_src[0], d_src[1], det_src[0], det_src[1], bool(is_paint), float(rgb_scale))))
        return idx_t

    def _get_ac1_norm_cutout_tex(norm_name: str) -> Optional[int]:
        n_src = _resolve_ac1_src(norm_name)
        if n_src is None:
            return None
        k_n = norm_name.lower().replace("/", "\\").split("\\")[-1]
        key = ("norm_cutout", k_n)
        if key in tex_map:
            return tex_map[key]
        idx_t = len(tex_sources)
        tex_map[key] = idx_t
        tex_sources.append(("ac1_norm_cutout", (n_src[0], n_src[1])))
        return idx_t

    materials: List[Dict[str, Any]] = []
    mat_categories: List[str] = []
    for am in kn5.materials:
        cat = classify_ac1_material(am)
        mat_categories.append(cat)
        nm = am.name.lower()
        sh = am.shader.lower()
        tx_diff_slot = am.textures.get("txDiffuse") or ""
        tx_detail_slot = am.textures.get("txDetail") or ""
        tx_diff = tx_diff_slot or tx_detail_slot
        tx_norm = am.textures.get("txNormal") or am.textures.get("txNormalDetail") or ""

        ks_ambient = am.get_float("ksAmbient", 0.4)
        ks_diffuse = am.get_float("ksDiffuse", 0.6)
        ks_spec = am.get_float("ksSpecular", 0.3)
        ks_spec_exp = am.get_float("ksSpecularEXP", 40.0)
        fresnel_max = am.get_float("fresnelMaxLevel", 0.3)
        use_detail = am.get_float("useDetail", 0.0) >= 0.5

        alpha_mode = "opaque"
        color = [1.0, 1.0, 1.0, 1.0]
        roughness = max(0.16, min(0.92, 1.0 - (min(ks_spec_exp, 200.0) / 200.0) ** 0.45 * 0.80))
        metalness = 0.05
        clearcoat = 0.0
        uv_scale = [1.0, 1.0]
        if "uvmult" in sh:
            dm = am.get_float("diffuseMult", 1.0)
            if 1.2 <= dm <= 64.0:
                uv_scale = [round(dm, 2), round(dm, 2)]
        light_role = ""
        light_color = [0.0, 0.0, 0.0]
        tex_idx: Optional[int] = None

        if cat == "mirror":
            color = [0.22, 0.25, 0.29, 1.0]
            roughness = 0.05
            metalness = 0.96
        elif cat == "gloss_black":
            color = [0.025, 0.028, 0.032, 1.0]
            roughness = 0.08
            metalness = 0.05
            clearcoat = 0.85
        elif cat == "light_glass":
            alpha_mode = "blend_pbr"
            roughness = 0.05
            metalness = 0.04
            clearcoat = 0.92
            d_src = _resolve_ac1_src(tx_diff)
            d_raw = _read_ac1_src_bytes(d_src)
            (mr, mg, mb), chroma, med_a, _ = analyze_ac1_texture_stats(d_raw)
            is_colored_lens = (
                chroma >= 0.14
                or any(k in nm for k in ("red", "tail", "rear", "blink", "bilnk", "amber", "orange", "yellow", "alfa", "alpha"))
            )
            if d_raw is not None and (mr + mg + mb) > 0.08:
                tex_idx = _get_ac1_tex(tx_diff)
            if is_colored_lens:
                op_v = max(0.45, min(0.72, med_a if med_a < 0.90 else 0.54))
                color = [1.0, 1.0, 1.0, round(op_v, 3)] if tex_idx is not None else [max(0.20, mr), max(0.06, mg), max(0.06, mb), round(op_v, 3)]
            else:
                op_v = 0.36
                color = [1.0, 1.0, 1.0, op_v] if tex_idx is not None else [0.82, 0.88, 0.94, op_v]
        elif cat in ("glass_ext", "glass_int"):
            alpha_mode = "blend"
            color = [0.10, 0.13, 0.16, 0.12 if cat == "glass_int" else 0.20]
            roughness = 0.05
            metalness = 0.06
            clearcoat = 0.85
        elif cat != "skip_damage":
            is_pitch_black = ks_diffuse <= 0.01 and ks_ambient <= 0.02 and cat != "light"
            is_null_diff = tx_diff_slot.lower().replace("/", "\\").split("\\")[-1] in ("", "null.dds", "null.png")
            same_diff_norm = bool(tx_diff_slot and tx_norm and tx_diff_slot.lower() == tx_norm.lower())
            uses_norm_cutout = bool(
                tx_norm and (am.blend_mode == 1 or am.alpha_tested) and (same_diff_norm or (is_null_diff and is_pitch_black))
            )

            rgb_scale = 1.0
            if not is_pitch_black and cat not in ("paint", "light", "rim") and max(ks_diffuse, ks_ambient) < 0.22:
                raw_scale = (max(ks_diffuse, ks_ambient) / 0.22) ** 1.15
                min_floor = 0.58 if (cat == "interior" or any(k in nm for k in ("leather", "alcantara", "seat", "dash", "carpet", "cloth", "fabric", "stwheel", "belt"))) else 0.25
                rgb_scale = max(min_floor, min(1.0, raw_scale))

            if uses_norm_cutout:
                tex_idx = _get_ac1_norm_cutout_tex(tx_norm)
            elif is_pitch_black:
                tex_idx = None
                color = [0.028, 0.030, 0.034, 1.0]
            elif use_detail and tx_diff_slot and tx_detail_slot and not is_null_diff:
                tex_idx = _get_ac1_baked_tex(tx_diff_slot, tx_detail_slot, is_paint=(cat == "paint"), rgb_scale=rgb_scale)
            elif not is_null_diff:
                tex_idx = _get_ac1_tex(tx_diff, rgb_scale=rgb_scale)
            elif tx_detail_slot:
                tex_idx = _get_ac1_tex(tx_detail_slot, rgb_scale=rgb_scale)

            if tex_idx is None and not is_pitch_black:
                c_sh = max(0.10, min(0.88, ks_diffuse if ks_diffuse > 0.05 else max(0.08, ks_ambient)))
                color = [round(c_sh, 3), round(c_sh, 3), round(c_sh, 3), 1.0]

            if am.alpha_tested or uses_norm_cutout:
                alpha_mode = "mask"
            elif am.blend_mode == 1:
                alpha_mode = "blend_pbr"
                if tex_idx is None:
                    color[3] = 0.42

            if cat == "paint":
                roughness = 0.22
                metalness = max(0.15, min(0.45, fresnel_max * 0.45))
                clearcoat = 0.88
            elif cat in ("rim", "disc"):
                roughness = min(roughness, 0.26)
                metalness = 0.85
            elif cat == "caliper":
                roughness = 0.25
                metalness = 0.35
                clearcoat = 0.60
            elif cat == "tyre":
                roughness = 0.82
                metalness = 0.0
            elif cat == "interior":
                roughness = max(0.48, roughness)
                metalness = 0.04 if ks_spec < 0.5 else 0.35
            elif cat == "light":
                roughness = 0.14
                metalness = 0.20
                clearcoat = 0.80
            elif "carbon" in nm:
                roughness = 0.28
                metalness = 0.22
                clearcoat = 0.50
            elif "chrome" in nm or ("reflection" in sh and fresnel_max >= 0.75 and ks_spec >= 0.6):
                roughness = min(roughness, 0.16)
                metalness = max(0.75, min(0.95, fresnel_max))

            if cat == "light":
                if any(k in nm for k in ("tail", "rear", "brake", "stop", "rain")):
                    light_role, light_color = "rear", [1.0, 0.04, 0.01]
                elif any(k in nm for k in ("blink", "turn", "indic", "amber")):
                    light_role, light_color = "blink", [1.0, 0.38, 0.02]
                elif any(k in nm for k in ("head", "front", "drl")):
                    light_role, light_color = "head", [1.0, 0.96, 0.88]

        materials.append(
            {
                "name": am.name,
                "path": am.name,
                "type": am.shader,
                "color": color,
                "roughness": round(max(0.04, min(0.98, roughness)), 3),
                "metalness": round(max(0.0, min(1.0, metalness)), 3),
                "clearcoat": round(max(0.0, min(1.0, clearcoat)), 3),
                "uv_scale": uv_scale,
                "alpha_mode": alpha_mode,
                "double_sided": alpha_mode != "opaque",
                "tex_idx": tex_idx,
                "light_role": light_role,
                "light_color": light_color,
            }
        )

    # Discover real AC1 lights.ini exterior lights (including __FRONT / __REAR Z-split for combined lightbars like 499P!)
    ext_light_disc = discover_exterior_lights(None, kn5, lights_ini_override=lights_ini)
    ac1_light_spec_map: Dict[str, Any] = dict(ext_light_disc.mesh_specs)
    ac1_light_mat_cache: Dict[Tuple[int, str], int] = {}

    def _get_ac1_lit_mat(base_mid: int, lspec: Any) -> int:
        ck = (base_mid, lspec.node_name_upper)
        if ck in ac1_light_mat_cache:
            return ac1_light_mat_cache[ck]
        cloned = dict(materials[base_mid])
        role_map = {
            "head": "head", "headlight": "head", "drl": "drl",
            "rear": "rear", "taillight": "rear", "brake": "brake",
            "rain": "rear", "blink": "blink", "blinker": "blink",
        }
        r_str = role_map.get(lspec.role_tag, "head" if lspec.is_front else "rear")
        cr, cg, cb = lspec.color_rgb
        if (cr + cg + cb) < 0.05:
            cr, cg, cb = (1.0, 0.04, 0.01) if r_str in ("rear", "brake") else (1.0, 0.96, 0.88)
        cloned["light_role"] = r_str
        cloned["light_color"] = [round(float(cr), 3), round(float(cg), 3), round(float(cb), 3)]
        cloned["alpha_mode"] = "opaque"
        if cloned["color"][3] < 0.99:
            cloned["color"] = [cloned["color"][0], cloned["color"][1], cloned["color"][2], 1.0]
        new_mid = len(materials)
        materials.append(cloned)
        ac1_light_mat_cache[ck] = new_mid
        return new_mid

    # Discover wheel centers & full camber/spin-axis alignment matrices (matches mesh_converter.py 1:1!)
    wheel_hubs: Dict[str, Tuple[float, float, float]] = {
        "lf": (0.80, 0.33, 1.35),
        "rf": (-0.80, 0.33, 1.35),
        "lr": (0.82, 0.34, -1.35),
        "rr": (-0.82, 0.34, -1.35),
    }
    wheel_align_invs: Dict[str, np.ndarray] = {}
    for suf in ("lf", "rf", "lr", "rr"):
        su = suf.upper()
        wm = _find_node_world_matrix(kn5, (f"WHEEL_{su}", f"HUB_{su}"))
        if wm is not None:
            wheel_hubs[suf] = (float(wm[3, 0]), float(wm[3, 1]), float(wm[3, 2]))
            wheel_align_invs[suf] = _make_wheel_align_inv(wm)
        else:
            fb = wheel_hubs[suf]
            m_fb = np.eye(4, dtype=np.float32)
            m_fb[3, :3] = (-fb[0], -fb[1], -fb[2])
            wheel_align_invs[suf] = m_fb

    wheel_positions_up = {f"WHEEL_{k.upper()}": v for k, v in wheel_hubs.items()}

    max_steer_deg = 32
    if car_ini:
        ctrl = car_ini.get("CONTROLS", {})
        slock = parse_float_str(ctrl.get("STEER_LOCK"), 0.0)
        sratio = abs(parse_float_str(ctrl.get("STEER_RATIO"), 0.0))
        if slock > 60.0 and sratio > 2.5:
            max_steer_deg = max(18, min(32, int(round(slock / sratio))))

    front_rig = analyze_front_suspension_rig(
        kn5,
        wheel_positions_up,
        susp_ini=susp_ini or None,
    )
    steer_hubs: Dict[str, Tuple[float, float, float]] = {
        "lf": front_rig.kingpin_pos["HUB_LF"],
        "rf": front_rig.kingpin_pos["HUB_RF"],
    }
    steer_axes: Dict[str, Tuple[float, float, float]] = {
        "lf": front_rig.kingpin_axis.get("HUB_LF", (0.0, 1.0, 0.0)),
        "rf": front_rig.kingpin_axis.get("HUB_RF", (0.0, 1.0, 0.0)),
    }
    # In Showroom (pure steering, zero heave), articulate only rack tie-rods & pushrods/pull-rods;
    # wishbone A-arms (arm_up / arm_low) stay anchored on exterior (0.0mm fixed at kingpin!).
    ac1_link_meta: Dict[str, Dict[str, Any]] = {}
    link_bone_to_part: Dict[str, str] = {}
    for bname, spec in front_rig.links.items():
        if spec.mode not in ("rack", "rocker"):
            link_bone_to_part[bname] = "exterior"
            continue
        sl = spec.side.lower()
        pkey = f"steer_link_{sl}" if spec.mode == "rack" else f"rod_link_{sl}"
        link_bone_to_part[bname] = pkey
        sp = steer_hubs[sl]
        sa = steer_axes[sl]
        ac1_link_meta[pkey] = {
            "mode": spec.mode,
            "side": sl,
            "p_in": [round(spec.p_in[0], 4), round(spec.p_in[1], 4), round(spec.p_in[2], 4)],
            "p_out": [round(spec.p_out[0], 4), round(spec.p_out[1], 4), round(spec.p_out[2], 4)],
            "steer_pivot": [round(sp[0], 4), round(sp[1], 4), round(sp[2], 4)],
            "steer_axis": [round(sa[0], 5), round(sa[1], 5), round(sa[2], 5)],
        }

    popup_node_to_part, popup_part_meta = _extract_ac1_popup_map(kn5, p, lights_ini)

    # Accumulate already-transformed world chunks per showroom part: (mid_i, pos_world, nrm, uv, idx)
    part_chunks: Dict[str, List[Tuple[int, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]] = {
        "exterior": [], "interior": [],
        "wheel_lf": [], "wheel_rf": [], "wheel_lr": [], "wheel_rr": [],
        "disc_lf": [], "disc_rf": [], "disc_lr": [], "disc_rr": [],
        "caliper_lf": [], "caliper_rf": [], "caliper_lr": [], "caliper_rr": [],
    }
    for pk in popup_part_meta:
        part_chunks[pk] = []
    for pk in ac1_link_meta:
        part_chunks[pk] = []

    def _transform_ac1_mesh(mesh_obj: Ac1Mesh, target_inv: Optional[np.ndarray] = None):
        mat4 = mesh_obj.world_matrix if target_inv is None else (mesh_obj.world_matrix @ target_inv)
        if not np.all(np.isfinite(mat4)) or not np.all(np.isfinite(mesh_obj.positions)):
            return None
        rot = mat4[:3, :3]
        tr = mat4[3, :3]
        pos = mesh_obj.positions @ rot + tr
        if not np.all(np.isfinite(pos)) or float(np.max(np.abs(pos))) > 12.0:
            return None
        det = float(np.linalg.det(rot))
        nmat = np.linalg.inv(rot).T if (math.isfinite(det) and abs(det) > 1e-8) else rot
        nrm = np.nan_to_num(mesh_obj.normals @ nmat, nan=0.0)
        nl = np.linalg.norm(nrm, axis=1, keepdims=True)
        nrm = np.where(nl > 1e-6, nrm / np.maximum(nl, 1e-6), np.array([0.0, 1.0, 0.0], dtype=np.float32))
        uv = np.nan_to_num(mesh_obj.uvs, nan=0.0)
        idx = mesh_obj.indices.astype(np.uint32)
        if math.isfinite(det) and det < 0.0:
            idx = np.ascontiguousarray(idx.reshape(-1, 3)[:, [0, 2, 1]]).reshape(-1)
        return pos.astype(np.float32), nrm.astype(np.float32), uv.astype(np.float32), idx

    def _bone_to_ac1_part(bname: str) -> str:
        if bname.startswith("DISC_") and len(bname) == 7:
            return f"disc_{bname[5:].lower()}"
        if bname.startswith("SUSP_") and len(bname) == 7:
            return f"caliper_{bname[5:].lower()}"
        return "exterior"

    for m in kn5.meshes:
        mid_i = max(0, min(len(materials) - 1, int(m.material_id)))
        mcat = mat_categories[mid_i] if mid_i < len(mat_categories) else "generic"
        grp, bone = _classify_node_part(m, mcat, None, blur_nodes, popup_node_to_part)
        if grp == "skip":
            continue

        # Wheel meshes transformed straight into tilt-aligned local wheel frame (with 3D spatial corner guard!)
        if grp in ("rim_lf", "rim_rf", "rim_lr", "rim_rr"):
            suf_u = grp[4:].upper()
            if np.all(np.isfinite(m.world_matrix)) and len(m.positions) > 0:
                w_pts_chk = m.positions @ m.world_matrix[:3, :3] + m.world_matrix[3, :3]
                suf_u = _resolve_spatial_corner(w_pts_chk, suf_u, wheel_positions_up)
            suf = suf_u.lower()
            tf_w = _transform_ac1_mesh(m, wheel_align_invs[suf])
            if tf_w is not None:
                part_chunks[f"wheel_{suf}"].append((mid_i, *tf_w))
            continue

        tf = _transform_ac1_mesh(m, None)
        if tf is None:
            continue
        pos, nrm, uv, idx = tf

        if grp == "interior":
            part_chunks["interior"].append((mid_i, pos, nrm, uv, idx))
            continue

        # Pop-up headlight pods (popup_node_to_part maps node token -> "popup_*")
        if bone in popup_part_meta:
            eff_mid = mid_i
            toks_p = _ancestor_tokens(m.node_path)
            lspec_p = ac1_light_spec_map.get(toks_p[-1]) if toks_p else None
            if lspec_p is None and len(toks_p) >= 2 and (len(idx) // 3) <= 4500:
                lspec_p = ac1_light_spec_map.get(toks_p[-2])
            if lspec_p is not None:
                eff_mid = _get_ac1_lit_mat(mid_i, lspec_p)
            part_chunks[bone].append((eff_mid, pos, nrm, uv, idx))
            continue

        # Exterior light.ini match (including __FRONT / __REAR Z-split for combined lightbars like 499P!)
        toks_e = _ancestor_tokens(m.node_path)
        sp_front = None
        sp_rear = None
        eff_mid = mid_i
        if toks_e:
            leaf_t = toks_e[-1]
            sp_front = ac1_light_spec_map.get(f"{leaf_t}__FRONT")
            sp_rear = ac1_light_spec_map.get(f"{leaf_t}__REAR")
            if sp_front is None and sp_rear is None and len(toks_e) >= 2 and (len(idx) // 3) <= 4500:
                par_t = toks_e[-2]
                sp_front = ac1_light_spec_map.get(f"{par_t}__FRONT")
                sp_rear = ac1_light_spec_map.get(f"{par_t}__REAR")
            if sp_front is None and sp_rear is None:
                lspec = ac1_light_spec_map.get(leaf_t)
                if lspec is None and len(toks_e) >= 2 and (len(idx) // 3) <= 4500:
                    lspec = ac1_light_spec_map.get(toks_e[-2])
                if lspec is not None:
                    eff_mid = _get_ac1_lit_mat(mid_i, lspec)

        if sp_front is not None or sp_rear is not None:
            tris_lr = idx.reshape(-1, 3)
            tri_zc = pos[tris_lr][:, :, 2].mean(axis=1)
            for mask_z, l_sp in ((tri_zc >= 0.0, sp_front), (tri_zc < 0.0, sp_rear)):
                if not np.any(mask_z):
                    continue
                sub_t = tris_lr[mask_z]
                uniq_l, inv_l = np.unique(sub_t.reshape(-1), return_inverse=True)
                lm_id = _get_ac1_lit_mat(mid_i, l_sp) if l_sp is not None else mid_i
                part_chunks["exterior"].append(
                    (lm_id, pos[uniq_l], nrm[uniq_l], uv[uniq_l], inv_l.astype(np.uint32))
                )
            continue

        # Articulated whole-mesh steering tie-rods & wishbone sponsor decals
        if m.node_path in front_rig.whole_mesh_link_map:
            pk_link = link_bone_to_part.get(front_rig.whole_mesh_link_map[m.node_path], "exterior")
            part_chunks[pk_link].append((eff_mid, pos, nrm, uv, idx))
            continue

        # Multi-component front suspension meshes (track rod, pushrod, wishbones, plus circular wheel hub/backplates!)
        if m.node_path in front_rig.comp_mesh_link_map:
            cmap = front_rig.comp_mesh_link_map[m.node_path]
            dummy_t = np.zeros((len(pos), 4), dtype=np.float32)
            comps_s = _split_strict_mesh_components(pos, nrm, uv, dummy_t, idx)
            for ci_s, (cp, cn, cuv, _, cidx) in enumerate(comps_s):
                tb = cmap.get(ci_s)
                if tb:
                    pk_t = link_bone_to_part.get(tb, "exterior")
                else:
                    hub_b = _classify_body_in_wheel_component(cp, wheel_positions_up, mcat)
                    pk_t = _bone_to_ac1_part(hub_b) if hub_b else "exterior"
                part_chunks[pk_t].append((eff_mid, cp, cn, cuv, cidx))
            continue

        # Spatial corner sanity check for explicit DISC_* / SUSP_* (catches artist copy-pasted corner names)
        if len(bone) == 7 and bone.startswith(("DISC_", "SUSP_")):
            pref_b, suf_b = bone[:5], bone[5:]
            real_suf = _resolve_spatial_corner(pos, suf_b, wheel_positions_up)
            bone = f"{pref_b}{real_suf}"

        # Spatial auto-corner discs / calipers, Shelby Cobra caliper guard, and BODY_IN_WHEEL extraction
        if bone in ("DISC_AUTO", "SUSP_AUTO"):
            b_prefix = "DISC" if bone == "DISC_AUTO" else "SUSP"
            span_x = float(pos[:, 0].max() - pos[:, 0].min())
            span_z = float(pos[:, 2].max() - pos[:, 2].min())
            if span_x > 0.70 or span_z > 0.90:
                dummy_t = np.zeros((len(pos), 4), dtype=np.float32)
                cparts = _split_mesh_by_wheel_corners(pos, nrm, uv, dummy_t, idx, wheel_positions_up)
                if cparts:
                    for csuf, (cp, cn, cuv, _, cidx) in cparts.items():
                        part_chunks[_bone_to_ac1_part(f"{b_prefix}_{csuf}")].append((eff_mid, cp, cn, cuv, cidx))
                    continue
                bone = "CAR_BODY"
            else:
                near_suf = _nearest_wheel_corner(pos, wheel_positions_up, max_dist=0.52)
                bone = f"{b_prefix}_{near_suf}" if near_suf else "CAR_BODY"
        elif bone.startswith("DISC_") and len(bone) == 7:
            suf_d = bone[5:]
            if f"SUSP_{suf_d}" in toks_e and f"DISC_{suf_d}" not in toks_e and f"WHEEL_{suf_d}" not in toks_e:
                wp_d = wheel_positions_up.get(f"WHEEL_{suf_d}")
                if wp_d is not None:
                    c_d = pos.mean(axis=0)
                    sp_d = pos.max(axis=0) - pos.min(axis=0)
                    if (
                        math.hypot(float(c_d[1]) - wp_d[1], float(c_d[2]) - wp_d[2]) > 0.04
                        or abs(float(sp_d[1]) - float(sp_d[2])) > 0.045
                    ):
                        bone = f"SUSP_{suf_d}"
        elif bone.startswith("SUSP_") and mcat != "caliper":
            if float(np.min(np.abs(pos[:, 0]))) < 0.35 and float(pos[:, 0].max() - pos[:, 0].min()) > 0.25:
                bone = "CAR_BODY"
        elif bone == "CAR_BODY" and mcat not in ("paint", "glass_ext", "glass_int", "light_glass", "light", "mirror", "skip_damage"):
            has_in_wheel = False
            for wp_w in wheel_positions_up.values():
                wx_w, wy_w, wz_w = wp_w
                if (
                    float(pos[:, 0].max()) >= wx_w - 0.18
                    and float(pos[:, 0].min()) <= wx_w + 0.18
                    and float(pos[:, 2].max()) >= wz_w - 0.24
                    and float(pos[:, 2].min()) <= wz_w + 0.24
                ):
                    dyz_w = np.hypot(pos[:, 1] - wy_w, pos[:, 2] - wz_w)
                    if int(np.count_nonzero((dyz_w < 0.22) & (np.abs(pos[:, 0] - wx_w) < 0.16))) >= 40:
                        has_in_wheel = True
                        break
            if has_in_wheel:
                dummy_t = np.zeros((len(pos), 4), dtype=np.float32)
                comps_w = _split_strict_mesh_components(pos, nrm, uv, dummy_t, idx)
                reassigned_any = False
                comp_targets = []
                for cp, cn, cuv, _, cidx in comps_w:
                    tb_w = _classify_body_in_wheel_component(cp, wheel_positions_up, mcat)
                    if tb_w:
                        reassigned_any = True
                        comp_targets.append((_bone_to_ac1_part(tb_w), cp, cn, cuv, cidx))
                    else:
                        comp_targets.append(("exterior", cp, cn, cuv, cidx))
                if reassigned_any:
                    for pk_w, cp, cn, cuv, cidx in comp_targets:
                        part_chunks[pk_w].append((eff_mid, cp, cn, cuv, cidx))
                    continue

        part_chunks[_bone_to_ac1_part(bone)].append((eff_mid, pos, nrm, uv, idx))

    # Recenter each wheel's (Y, Z) cylindrical spin axis to exact (0, 0) using outer-rim vertices
    # with strict <= 0.15 m safety guard (matches mesh_converter._recenter_wheel_lods_yz)!
    for suf in ("lf", "rf", "lr", "rr"):
        w_items = part_chunks[f"wheel_{suf}"]
        if not w_items:
            continue
        all_wp = np.concatenate([it[1] for it in w_items], axis=0)
        if len(all_wp) < 3:
            continue
        r_wp = np.sqrt(all_wp[:, 1] ** 2 + all_wp[:, 2] ** 2)
        r_max = float(r_wp.max())
        outer = all_wp[r_wp >= r_max * 0.65] if r_max > 0.05 else all_wp
        if len(outer) < 12:
            outer = all_wp
        cy = 0.5 * float(outer[:, 1].min() + outer[:, 1].max())
        cz = 0.5 * float(outer[:, 2].min() + outer[:, 2].max())
        if 1e-4 < math.hypot(cy, cz) <= 0.15:
            shift = np.array([0.0, cy, cz], dtype=np.float32)
            part_chunks[f"wheel_{suf}"] = [(mi, p_w - shift, n_w, u_w, i_w) for mi, p_w, n_w, u_w, i_w in w_items]
            ox, oy, oz = wheel_hubs[suf]
            wheel_hubs[suf] = (ox, oy + cy, oz + cz)
            if suf in steer_hubs:
                sx, sy, sz = steer_hubs[suf]
                steer_hubs[suf] = (sx, sy + cy, sz + cz)

    blob_parts: List[bytes] = []
    blob_cursor = [0]
    mesh_entries: List[Dict[str, Any]] = []
    light_clone_cache: Dict[Tuple[int, str], int] = {}

    for gname, clist in part_chunks.items():
        if not clist:
            continue
        steer_piv: Optional[Tuple[float, float, float]] = None
        steer_ax: Optional[Tuple[float, float, float]] = None
        slink = ac1_link_meta.get(gname)
        is_already_local = gname.startswith("wheel_")
        if slink is not None:
            po = slink["p_out"]
            pivot = (float(po[0]), float(po[1]), float(po[2]))
        elif gname.startswith("wheel_"):
            suf = gname[6:]
            pivot = wheel_hubs[suf]
            steer_piv = steer_hubs.get(suf)
            steer_ax = steer_axes.get(suf)
        elif gname.startswith("disc_"):
            suf = gname[5:]
            pivot = wheel_hubs[suf]
            steer_piv = steer_hubs.get(suf)
            steer_ax = steer_axes.get(suf)
        elif gname.startswith("caliper_"):
            suf = gname[8:]
            pivot = wheel_hubs[suf]
            steer_piv = steer_hubs.get(suf)
            steer_ax = steer_axes.get(suf)
        else:
            pivot = (0.0, 0.0, 0.0)
        piv_arr = np.array(pivot, dtype=np.float32)

        by_mat: Dict[int, List[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]] = {}
        for mid_i, pos_in, nrm, uv, idx in clist:
            local_pos = pos_in if is_already_local else (pos_in - piv_arr)
            by_mat.setdefault(mid_i, []).append((local_pos, nrm, uv, idx))

        all_p, all_n, all_u, all_i = [], [], [], []
        batches = []
        v_off_local = 0
        i_off_local = 0
        for mid_i, chunks in sorted(by_mat.items()):
            b_start = i_off_local
            b_cnt = 0
            b_pts_chunks = []
            for pos_l, nrm_l, uv_l, idx_l in chunks:
                all_p.append(pos_l)
                all_n.append(nrm_l)
                all_u.append(uv_l)
                all_i.append(idx_l + np.uint32(v_off_local))
                b_pts_chunks.append(pos_l + piv_arr)
                v_off_local += len(pos_l)
                i_off_local += len(idx_l)
                b_cnt += len(idx_l)
            eff_mat = mid_i
            if materials[mid_i].get("light_role"):
                eff_mat = _validate_batch_light_material(
                    mid_i, np.concatenate(b_pts_chunks, axis=0), b_cnt // 3, materials, light_clone_cache
                )
            batches.append({"name": materials[mid_i]["name"], "start": b_start, "count": b_cnt, "mat_idx": eff_mat})

        ent = _append_packed_mesh(
            np.concatenate(all_p, axis=0),
            np.concatenate(all_n, axis=0),
            np.concatenate(all_u, axis=0),
            np.concatenate(all_i, axis=0),
            batches,
            part=gname,
            mesh_id=gname,
            pivot=pivot,
            blob_parts=blob_parts,
            blob_cursor=blob_cursor,
            popup_anim=popup_part_meta.get(gname),
            steer_pivot=steer_piv,
            steer_axis=steer_ax,
            susp_link=slink,
        )
        if ent is not None:
            mesh_entries.append(ent)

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
        max_steer_deg=max_steer_deg,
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
    max_steer_deg: int = 32,
) -> ShowroomScene:
    mins = np.array([m["bmin"] for m in mesh_entries], dtype=np.float32).min(axis=0)
    maxs = np.array([m["bmax"] for m in mesh_entries], dtype=np.float32).max(axis=0)
    span = np.maximum(maxs - mins, np.array([0.8, 0.6, 1.5], dtype=np.float32))
    center = 0.5 * (mins + maxs)
    radius = max(1.6, float(np.linalg.norm(span)) * 0.52)

    wb = abs(wheel_hubs["lf"][2] - wheel_hubs["lr"][2])
    track = abs(wheel_hubs["lf"][0] - wheel_hubs["rf"][0])
    total_verts = sum(m["v_count"] for m in mesh_entries)
    total_tris = sum(m["i_count"] // 3 for m in mesh_entries)
    total_batches = sum(len(m["batches"]) for m in mesh_entries)
    light_mats = sum(1 for mat in materials if mat.get("light_role"))
    popup_bones = sum(1 for m in mesh_entries if m.get("popup_anim"))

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
            "max_steer_deg": int(max_steer_deg),
        },
        "stats": {
            "verts": total_verts,
            "tris": total_tris,
            "batches": total_batches,
            "materials": len(materials),
            "textures": len(tex_sources),
            "light_materials": light_mats,
            "popup_bones": popup_bones,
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
