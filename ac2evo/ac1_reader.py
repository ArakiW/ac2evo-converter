"""Assetto Corsa 1 car asset reader (unencrypted KN5, data/ & data.acd, INI, LUT, skins, UI)."""
from __future__ import annotations

import json
import os
import re
import shutil
import struct
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np


class Ac1ReadError(Exception):
    pass


class EncryptedModError(Ac1ReadError):
    """Raised when an AC1 mod uses CSP / third-party KN5 encryption."""
    pass


@dataclass
class Ac1Texture:
    name: str
    data: bytes
    active: bool = True


@dataclass
class Ac1Material:
    name: str
    shader: str
    blend_mode: int       # 0=Opaque, 1=AlphaBlend, 2=AlphaToCoverage
    alpha_tested: bool
    depth_mode: int       # 0=Normal, 1=ReadOnly, 2=Off
    properties: Dict[str, Tuple[float, Tuple[float, float], Tuple[float, float, float], Tuple[float, float, float, float]]] = field(default_factory=dict)
    textures: Dict[str, str] = field(default_factory=dict)  # slot_name (e.g. txDiffuse) -> texture_name

    def get_float(self, key: str, default: float = 0.0) -> float:
        p = self.properties.get(key)
        return p[0] if p is not None else default

    def get_vec3(self, key: str, default: Tuple[float, float, float] = (0.0, 0.0, 0.0)) -> Tuple[float, float, float]:
        p = self.properties.get(key)
        return p[2] if p is not None else default

    def get_vec4(self, key: str, default: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0)) -> Tuple[float, float, float, float]:
        p = self.properties.get(key)
        return p[3] if p is not None else default


@dataclass
class Ac1Mesh:
    name: str
    node_path: str
    world_matrix: np.ndarray   # (4, 4) float32 row-vector matrix (translation in row 3)
    positions: np.ndarray      # (N, 3) float32 local space
    normals: np.ndarray        # (N, 3) float32 local space
    uvs: np.ndarray            # (N, 2) float32
    tangents: np.ndarray       # (N, 3) float32
    indices: np.ndarray        # (M,) uint32
    material_id: int
    visible: bool
    renderable: bool
    transparent: bool
    cast_shadows: bool
    is_skinned: bool = False


@dataclass
class Ac1Node:
    name: str
    node_type: int             # 1=Dummy/Transform, 2=Mesh, 3=SkinnedMesh
    parent_idx: int
    local_matrix: np.ndarray   # (4, 4) float32 row-vector
    world_matrix: np.ndarray   # (4, 4) float32 row-vector
    active: bool
    mesh_idx: int = -1
    children: List[int] = field(default_factory=list)


@dataclass
class Ac1Kn5:
    path: Path
    version: int
    textures: Dict[str, Ac1Texture] = field(default_factory=dict)
    materials: List[Ac1Material] = field(default_factory=list)
    nodes: List[Ac1Node] = field(default_factory=list)
    meshes: List[Ac1Mesh] = field(default_factory=list)


class _BinReader:
    __slots__ = ("buf", "size", "pos")

    def __init__(self, buf: bytes):
        self.buf = buf
        self.size = len(buf)
        self.pos = 0

    def require(self, n: int, what: str) -> None:
        if n < 0 or self.pos + n > self.size:
            raise Ac1ReadError(f"Truncated KN5 while reading {what} at offset {self.pos} (need {n}, size {self.size})")

    def u8(self, what: str = "u8") -> int:
        self.require(1, what)
        v = self.buf[self.pos]
        self.pos += 1
        return v

    def i32(self, what: str = "i32") -> int:
        self.require(4, what)
        v = struct.unpack_from("<i", self.buf, self.pos)[0]
        self.pos += 4
        return v

    def u32(self, what: str = "u32") -> int:
        self.require(4, what)
        v = struct.unpack_from("<I", self.buf, self.pos)[0]
        self.pos += 4
        return v

    def f32(self, what: str = "f32") -> float:
        self.require(4, what)
        v = struct.unpack_from("<f", self.buf, self.pos)[0]
        self.pos += 4
        return v

    def raw(self, n: int, what: str = "bytes") -> bytes:
        self.require(n, what)
        out = self.buf[self.pos : self.pos + n]
        self.pos += n
        return out

    def cstr(self, what: str = "string") -> str:
        n = self.u32(what + "_len")
        if n > 1024 * 1024:
            raise EncryptedModError(f"Implausible string length ({n}) in {what} — KN5 may be encrypted or corrupted.")
        return self.raw(n, what).decode("utf-8", errors="replace")


def parse_kn5_file(kn5_path: Path | str, is_track: bool = False) -> Ac1Kn5:
    """Parse an unencrypted AC1 sc6969 KN5 (v5/v6) file cleanly."""
    path = Path(kn5_path)
    buf = path.read_bytes()
    if len(buf) < 16:
        raise Ac1ReadError(f"{path.name}: file too small")
    magic = buf[:6]
    if magic != b"sc6969":
        raise EncryptedModError(f"{path.name}: unsupported or encrypted KN5 header magic {magic!r}")

    r = _BinReader(buf)
    r.pos = 6
    version = r.i32("version")
    if version < 1 or version > 10:
        raise EncryptedModError(f"{path.name}: unsupported/encrypted KN5 version {version}")
    if version > 5:
        _extra = r.i32("v6_extra")

    kn5 = Ac1Kn5(path=path, version=version)

    # 1. Textures
    tex_count = r.u32("texture_count")
    if tex_count > 20000:
        raise EncryptedModError(f"{path.name}: implausible texture_count={tex_count} (encrypted KN5?)")
    for _ in range(tex_count):
        active_flag = r.i32("tex_active")
        if active_flag == 0:
            continue
        tname = r.cstr("tex_name")
        tsize = r.u32("tex_size")
        tdata = r.raw(tsize, f"tex_data({tname})")
        kn5.textures[tname] = Ac1Texture(name=tname, data=tdata, active=True)

    # 2. Materials
    mat_count = r.u32("material_count")
    if mat_count > 20000:
        raise EncryptedModError(f"{path.name}: implausible material_count={mat_count} (encrypted KN5?)")
    for _ in range(mat_count):
        mname = r.cstr("mat_name")
        shader = r.cstr("mat_shader")
        blend_mode = r.u8("mat_blend")
        alpha_tested = r.u8("mat_alpha_tested") != 0
        depth_mode = r.i32("mat_depth_mode") if version > 4 else 0
        prop_count = r.u32("mat_prop_count")
        if prop_count > 1000:
            raise EncryptedModError(f"{path.name}: implausible prop_count={prop_count}")
        props = {}
        for _ in range(prop_count):
            pname = r.cstr("prop_name")
            vals = struct.unpack("<10f", r.raw(40, f"prop_val({pname})"))
            props[pname] = (
                vals[0],
                (vals[1], vals[2]),
                (vals[3], vals[4], vals[5]),
                (vals[6], vals[7], vals[8], vals[9]),
            )
        slot_count = r.u32("mat_slot_count")
        if slot_count > 256:
            raise EncryptedModError(f"{path.name}: implausible slot_count={slot_count}")
        tex_slots = {}
        for _ in range(slot_count):
            sname = r.cstr("slot_name")
            _slot_idx = r.u32("slot_idx")
            stex = r.cstr("slot_tex")
            tex_slots[sname] = stex
        kn5.materials.append(
            Ac1Material(
                name=mname,
                shader=shader,
                blend_mode=blend_mode,
                alpha_tested=alpha_tested,
                depth_mode=depth_mode,
                properties=props,
                textures=tex_slots,
            )
        )

    # 3. Recursive Node Tree
    ident = np.eye(4, dtype=np.float32)
    bsphere_excesses: List[float] = []
    normal_coherence: List[Tuple[int, float]] = []

    def read_node(parent_idx: int, parent_world: np.ndarray, parent_path: str, depth: int) -> int:
        if depth > 256:
            raise EncryptedModError(f"{path.name}: excessive node depth ({depth})")
        ntype = r.i32("node_type")
        nname = r.cstr("node_name")
        child_count = r.i32("child_count")
        if child_count < 0 or child_count > 100000:
            raise EncryptedModError(f"{path.name}: invalid child_count={child_count}")
        active = r.u8("node_active") != 0

        full_path = f"{parent_path}/{nname}" if parent_path else nname
        local_m = ident.copy()
        mesh_idx = -1

        if ntype == 1:
            floats = struct.unpack("<16f", r.raw(64, f"node_mat({nname})"))
            local_m = np.array(floats, dtype=np.float32).reshape(4, 4)
            world_m = local_m @ parent_world
        elif ntype in (2, 3):
            world_m = parent_world.copy()
            cast_shadows = r.u8("cast_shadows") != 0
            visible = r.u8("visible") != 0
            transparent = r.u8("transparent") != 0
            is_skinned = (ntype == 3)
            if is_skinned:
                bone_count = r.u32("bone_count")
                if bone_count > 10000:
                    raise EncryptedModError(f"{path.name}: invalid bone_count={bone_count}")
                for _ in range(bone_count):
                    _bname = r.cstr("bone_name")
                    _bmat = r.raw(64, "bone_mat")

            vcount = r.u32("vertex_count")
            if vcount > 5_000_000:
                raise EncryptedModError(f"{path.name}: invalid vertex_count={vcount} (encrypted KN5?)")
            vstride = 76 if is_skinned else 44
            vraw = r.raw(vcount * vstride, f"verts({nname})")
            if vcount > 0:
                # Extract first 11 float32s (44 bytes): pos(3), norm(3), uv(2), tan(3)
                varr = np.frombuffer(vraw, dtype=np.float32).reshape(vcount, vstride // 4)
                positions = np.ascontiguousarray(varr[:, 0:3])
                normals = np.ascontiguousarray(varr[:, 3:6])
                uvs = np.ascontiguousarray(varr[:, 6:8])
                tangents = np.ascontiguousarray(varr[:, 8:11])
            else:
                positions = np.zeros((0, 3), dtype=np.float32)
                normals = np.zeros((0, 3), dtype=np.float32)
                uvs = np.zeros((0, 2), dtype=np.float32)
                tangents = np.zeros((0, 3), dtype=np.float32)

            icount = r.u32("index_count")
            if icount > 15_000_000:
                raise EncryptedModError(f"{path.name}: invalid index_count={icount}")
            iraw = r.raw(icount * 2, f"indices({nname})")
            indices = np.frombuffer(iraw, dtype=np.uint16).astype(np.uint32)

            mat_id = r.i32("material_id")
            bsphere: Optional[Tuple[float, float, float, float]] = None
            if ntype == 2:
                _layer = r.u32("layer")
                _lod_in = r.f32("lod_in")
                _lod_out = r.f32("lod_out")
                bsphere = struct.unpack("<4f", r.raw(16, "bounding_sphere"))
                renderable = r.u8("renderable") != 0
            else:
                _tail = r.raw(12, "skinned_tail")
                renderable = True

            # Detect CSP mesh encryption (all-NaN or wildly corrupted positions; tracks can have distant horizon/sky planes)
            coord_limit = 500000.0 if is_track else 10000.0
            if vcount > 10 and (not np.all(np.isfinite(positions)) or np.max(np.abs(positions)) > coord_limit):
                raise EncryptedModError(
                    f"{path.name}: mesh {nname!r} has non-finite or corrupted vertex coordinates (likely CSP-encrypted mod)."
                )

            # Collect geometric integrity signals for CSP +/-0.03 vertex-scrambling encryption check
            if bsphere is not None and vcount > 10 and bsphere[3] > 1e-6 and np.all(np.isfinite(positions)):
                bc = np.array(bsphere[:3], dtype=np.float32)
                actual_r = float(np.max(np.linalg.norm(positions - bc, axis=1)))
                bsphere_excesses.append(actual_r - float(bsphere[3]))
                if vcount >= 200 and len(indices) >= 300 and int(np.max(indices)) < vcount:
                    tris = indices[: (len(indices) // 3) * 3].reshape(-1, 3)
                    step = max(1, len(tris) // 1500)
                    t = tris[::step]
                    fn = np.cross(positions[t[:, 1]] - positions[t[:, 0]], positions[t[:, 2]] - positions[t[:, 0]])
                    fl = np.linalg.norm(fn, axis=1, keepdims=True)
                    ok = fl[:, 0] > 1e-8
                    if np.any(ok):
                        fn_u = fn[ok] / fl[ok]
                        vn_avg = normals[t[ok, 0]] + normals[t[ok, 1]] + normals[t[ok, 2]]
                        vnl = np.linalg.norm(vn_avg, axis=1, keepdims=True)
                        vn_u = vn_avg / np.maximum(vnl, 1e-8)
                        dots = np.abs(np.sum(fn_u * vn_u, axis=1))
                        normal_coherence.append((vcount, float(np.median(dots))))

            mesh_idx = len(kn5.meshes)
            kn5.meshes.append(
                Ac1Mesh(
                    name=nname,
                    node_path=full_path,
                    world_matrix=world_m,
                    positions=positions,
                    normals=normals,
                    uvs=uvs,
                    tangents=tangents,
                    indices=indices,
                    material_id=mat_id,
                    visible=visible and active,
                    renderable=renderable,
                    transparent=transparent,
                    cast_shadows=cast_shadows,
                    is_skinned=is_skinned,
                )
            )
        else:
            raise EncryptedModError(f"{path.name}: unsupported KN5 node type {ntype} (encrypted KN5?)")

        node_idx = len(kn5.nodes)
        kn5.nodes.append(
            Ac1Node(
                name=nname,
                node_type=ntype,
                parent_idx=parent_idx,
                local_matrix=local_m,
                world_matrix=world_m,
                active=active,
                mesh_idx=mesh_idx,
            )
        )
        if parent_idx >= 0:
            kn5.nodes[parent_idx].children.append(node_idx)

        for _ in range(child_count):
            read_node(node_idx, world_m, full_path, depth + 1)
        return node_idx

    read_node(-1, ident, "", 0)

    # Detect CSP vertex-scrambling encryption (+/-0.03 local offset breaks bsphere & face-normal coherence)
    if len(bsphere_excesses) >= 5 and normal_coherence:
        ex_arr = np.asarray(bsphere_excesses, dtype=np.float32)
        pct_ex = float(np.mean(ex_arr > 0.035))
        med_ex = float(np.median(ex_arr))
        tot_w = sum(w for w, _ in normal_coherence)
        w_dot = sum(w * d for w, d in normal_coherence) / max(1, tot_w)
        if pct_ex >= 0.08 and med_ex >= 0.005 and w_dot < 0.85:
            raise EncryptedModError(
                f"{path.name}: CSP vertex-scrambling encryption detected "
                f"({int(pct_ex * 100)}% of meshes exceed KN5 bounding sphere, normal coherence {w_dot:.2f}) — "
                f"only unencrypted AC1 mods are supported."
            )

    return kn5


# ---------------------------------------------------------------------------
# AC1 data.acd & data/ reader + INI / LUT parsers
# ---------------------------------------------------------------------------

def _i32(x: int) -> int:
    x &= 0xFFFFFFFF
    return x - 0x100000000 if x & 0x80000000 else x


def _cdiv(a: int, b: int) -> int:
    """C/C++ integer division truncating toward zero."""
    q = abs(a) // abs(b)
    return -q if (a < 0) ^ (b < 0) else q


def _crem(a: int, b: int) -> int:
    """C/C++ integer remainder matching truncation toward zero."""
    return a - _cdiv(a, b) * b


def _acd_key_from_car_name(car_name: str) -> bytes:
    """Standard AC1 folder-name key derivation for packed data.acd archives (exact C int32 semantics)."""
    raw = (car_name.lower() or "car").encode("ascii", errors="ignore")
    n = len(raw)

    s1 = 0
    for c in raw:
        s1 = _i32(s1 + c)
    k1 = s1 & 0xFF

    s2 = 0
    for i in range(0, n - 1, 2):
        s2 = _i32(_i32(s2 * raw[i]) - raw[i + 1])
    k2 = s2 & 0xFF

    s3 = 0
    for i in range(1, n - 3, 3):
        s3 = _i32(s3 * raw[i])
        s3 = _i32(_cdiv(s3, raw[i + 1] + 0x1B))
        s3 = _i32(s3 + (-0x1B - raw[i - 1]))
    k3 = s3 & 0xFF

    s4 = 0x1683
    for i in range(1, n):
        s4 = _i32(s4 - raw[i])
    k4 = s4 & 0xFF

    s5 = 0x42
    for i in range(1, n - 4, 4):
        s5 = _i32(_i32(_i32(raw[i] + 0xF) * _i32(s5 * _i32(raw[i - 1] + 0xF))) + 0x16)
    k5 = s5 & 0xFF

    s6 = 0x65
    for i in range(0, n - 2, 2):
        s6 = _i32(s6 - raw[i])
    k6 = s6 & 0xFF

    s7 = 0xAB
    for i in range(0, n - 2, 2):
        s7 = _i32(_crem(s7, raw[i]))
    k7 = s7 & 0xFF

    s8 = 0xAB
    for i in range(0, n - 1):
        s8 = _i32(_cdiv(s8, raw[i]) + raw[i + 1])
    k8 = s8 & 0xFF

    return f"{k1}-{k2}-{k3}-{k4}-{k5}-{k6}-{k7}-{k8}".encode("ascii")


def read_acd_archive(acd_path: Path, car_name: str) -> Dict[str, bytes]:
    """Read an AC1 data.acd archive into {filename_lower: decoded_bytes}."""
    raw = acd_path.read_bytes()
    if len(raw) < 12:
        return {}
    pos = 0
    # Detect v2 negative prefix (-1111 = 0xFFFFFBA9 followed by u32)
    first_i32 = struct.unpack_from("<i", raw, 0)[0]
    if first_i32 < 0 or first_i32 > 128:
        if len(raw) >= 12:
            n_at_8 = struct.unpack_from("<I", raw, 8)[0]
            if 1 <= n_at_8 <= 128:
                pos = 8

    key = _acd_key_from_car_name(car_name)
    klen = len(key)
    out: Dict[str, bytes] = {}
    end = len(raw)

    while pos + 4 <= end:
        nlen = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        if nlen == 0 or nlen > 128 or pos + nlen + 4 > end:
            break
        fname = raw[pos : pos + nlen].decode("utf-8", errors="replace")
        pos += nlen
        count = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        byte_len = count * 4
        if pos + byte_len > end:
            break
        # Each original byte is stored as a uint32 in the stream (offset by repeating key)
        u32s = np.frombuffer(raw[pos : pos + byte_len], dtype=np.uint32)
        pos += byte_len
        if count > 0:
            key_arr = np.frombuffer(key, dtype=np.uint8)
            k_idx = np.arange(count, dtype=np.int64) % klen
            decoded = ((u32s.astype(np.int64) - key_arr[k_idx].astype(np.int64)) & 0xFF).astype(np.uint8).tobytes()
        else:
            decoded = b""
        out[fname.lower()] = decoded
    return out


def parse_ini(text: str) -> Dict[str, Dict[str, str]]:
    """Lenient AC1 INI parser supporting [SECTION], KEY=VALUE, and ; // # comments."""
    result: Dict[str, Dict[str, str]] = {}
    section = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(";") or line.startswith("#") or line.startswith("//"):
            continue
        if line.startswith("[") and "]" in line:
            section = line[1 : line.index("]")].strip().upper()
            result.setdefault(section, {})
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            k = k.strip().upper()
            # Strip inline comments (';' or '//')
            for sep in (";", "//"):
                if sep in v:
                    v = v.split(sep, 1)[0]
            v = v.strip()
            result.setdefault(section, {})[k] = v
    return result


def parse_lut(text: str) -> List[Tuple[float, float]]:
    """Parse AC1 .lut table ('x|y' or 'x y' per line) into sorted (x, y) float pairs."""
    pts: List[Tuple[float, float]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(";") or line.startswith("#") or line.startswith("//"):
            continue
        line = line.replace("|", " ").replace(",", " ")
        parts = line.split()
        if len(parts) >= 2:
            try:
                pts.append((float(parts[0]), float(parts[1])))
            except ValueError:
                continue
    return pts


def parse_vec3_str(val: Optional[str], default: Tuple[float, float, float] = (0.0, 0.0, 0.0)) -> Tuple[float, float, float]:
    if not val:
        return default
    parts = [p.strip() for p in val.replace(" ", ",").split(",") if p.strip()]
    if len(parts) >= 3:
        try:
            return (float(parts[0]), float(parts[1]), float(parts[2]))
        except ValueError:
            pass
    return default


def parse_float_str(val: Optional[str], default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val.split()[0])
    except ValueError:
        return default


def parse_int_str(val: Optional[str], default: int = 0) -> int:
    return int(round(parse_float_str(val, float(default))))


@dataclass
class Ac1KsAnimTrack:
    node_name: str
    frames: np.ndarray  # (N, 4, 4) float32 row-vector local transform matrices


@dataclass
class Ac1KsAnim:
    path: Path
    version: int
    tracks: Dict[str, Ac1KsAnimTrack] = field(default_factory=dict)  # node_name_upper -> track


def _quat_pos_scale_to_row_mat(
    qx: float, qy: float, qz: float, qw: float,
    px: float, py: float, pz: float,
    sx: float, sy: float, sz: float,
) -> np.ndarray:
    """Convert AC1 ksanim v2 (quat xyzw, pos xyz, scale xyz) into a 4x4 row-vector matrix.

    Verified bit-exact against AC1 KN5 local_matrix (512TR LIGHT_L) and official AC EVO
    ks_mazda_rx7_fd / ks_ferrari_288_gto ext_lights.animation frames.
    """
    n = (qx * qx + qy * qy + qz * qz + qw * qw) ** 0.5
    if n > 1e-8:
        qx, qy, qz, qw = qx / n, qy / n, qz / n, qw / n
    else:
        qx, qy, qz, qw = 0.0, 0.0, 0.0, 1.0
    m = np.eye(4, dtype=np.float32)
    m[0, 0] = (1.0 - 2.0 * (qy * qy + qz * qz)) * sx
    m[0, 1] = (2.0 * (qx * qy + qz * qw)) * sx
    m[0, 2] = (2.0 * (qx * qz - qy * qw)) * sx
    m[1, 0] = (2.0 * (qx * qy - qz * qw)) * sy
    m[1, 1] = (1.0 - 2.0 * (qx * qx + qz * qz)) * sy
    m[1, 2] = (2.0 * (qy * qz + qx * qw)) * sy
    m[2, 0] = (2.0 * (qx * qz + qy * qw)) * sz
    m[2, 1] = (2.0 * (qy * qz - qx * qw)) * sz
    m[2, 2] = (1.0 - 2.0 * (qx * qx + qy * qy)) * sz
    m[3, 0], m[3, 1], m[3, 2] = px, py, pz
    return m


def parse_ksanim_file(ksanim_path: Path | str) -> Ac1KsAnim:
    """Parse an AC1 binary `.ksanim` animation file (v1 4x4 matrices or v2 quat+pos+scale)."""
    path = Path(ksanim_path)
    buf = path.read_bytes()
    if len(buf) < 8:
        raise Ac1ReadError(f"{path.name}: ksanim file too small")
    ver, n_nodes = struct.unpack_from("<ii", buf, 0)
    if ver not in (1, 2) or n_nodes < 0 or n_nodes > 4096:
        raise Ac1ReadError(f"{path.name}: unsupported ksanim header (ver={ver}, nodes={n_nodes})")

    pos = 8
    size = len(buf)
    anim = Ac1KsAnim(path=path, version=ver)
    for _ in range(n_nodes):
        if pos + 8 > size:
            break
        nlen = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if nlen > 4096 or pos + nlen + 4 > size:
            break
        name = buf[pos : pos + nlen].decode("utf-8", errors="replace")
        pos += nlen
        nframes = struct.unpack_from("<i", buf, pos)[0]
        pos += 4
        if nframes <= 0 or nframes > 100000:
            break
        if ver == 1:
            need = nframes * 64
            if pos + need > size:
                break
            raw = np.frombuffer(buf, dtype=np.float32, count=nframes * 16, offset=pos).reshape(nframes, 4, 4).copy()
            pos += need
            frames = raw
        else:
            need = nframes * 40
            if pos + need > size:
                break
            vals = np.frombuffer(buf, dtype=np.float32, count=nframes * 10, offset=pos).reshape(nframes, 10)
            pos += need
            frames = np.empty((nframes, 4, 4), dtype=np.float32)
            for fi in range(nframes):
                qx, qy, qz, qw, px, py, pz, sx, sy, sz = (float(x) for x in vals[fi])
                frames[fi] = _quat_pos_scale_to_row_mat(qx, qy, qz, qw, px, py, pz, sx, sy, sz)
        if np.all(np.isfinite(frames)):
            anim.tracks[name.upper()] = Ac1KsAnimTrack(node_name=name, frames=frames)
    return anim


def discover_popup_lights_ksanim(
    car_dir: Path,
    lights_ini: Optional[Dict[str, Dict[str, str]]] = None,
) -> Optional[Ac1KsAnim]:
    """Locate and parse an AC1 car's pop-up headlight `.ksanim` (from lights.ini or animations/lights.ksanim)."""
    anim_dir = car_dir / "animations"
    if not anim_dir.is_dir():
        return None
    candidates: List[Path] = []
    if lights_ini:
        for sec_k, sec in lights_ini.items():
            if sec_k.upper().startswith("LIGHT_ANIMATION"):
                fn = (sec.get("FILE") or "").strip()
                if fn:
                    candidates.append(anim_dir / fn)
                    candidates.append(car_dir / fn)
    candidates.extend([anim_dir / "lights.ksanim", anim_dir / "car_lights.ksanim"])
    seen: set[str] = set()
    for p in candidates:
        key = str(p).lower()
        if key in seen:
            continue
        seen.add(key)
        if p.is_file():
            try:
                parsed = parse_ksanim_file(p)
                if parsed.tracks:
                    return parsed
            except Exception:
                continue
    return None


@dataclass
class Ac1CarPackage:
    car_id: str
    root_dir: Path
    temp_dir: Optional[Path]
    ui_info: Dict
    data_files: Dict[str, bytes]
    kn5_lods: List[Tuple[float, Ac1Kn5]]   # [(lod_in_m, parsed_kn5), ...]
    collider_kn5: Optional[Ac1Kn5]
    available_skins: List[str]
    selected_skin: Optional[str]
    skin_textures: Dict[str, bytes]        # lowercased texture filename -> bytes
    body_shadow_png: Optional[bytes]
    preview_image: Optional[bytes]
    popup_lights_anim: Optional[Ac1KsAnim] = None
    warnings: List[str] = field(default_factory=list)

    def get_ini(self, filename: str) -> Dict[str, Dict[str, str]]:
        raw = self.data_files.get(filename.lower())
        if not raw:
            return {}
        return parse_ini(raw.decode("utf-8", errors="replace"))

    def get_lut(self, filename: str) -> List[Tuple[float, float]]:
        raw = self.data_files.get(filename.lower())
        if not raw:
            return []
        return parse_lut(raw.decode("utf-8", errors="replace"))

    def cleanup(self) -> None:
        if self.temp_dir and self.temp_dir.exists():
            shutil.rmtree(self.temp_dir, ignore_errors=True)


def _find_car_root_in_extracted(base: Path) -> Path:
    """Locate the actual AC1 car directory inside an extracted zip (handles content/cars/<id>/...)."""
    # Direct match: has .kn5 file
    if any(base.glob("*.kn5")):
        return base
    # Search up to depth 4 for a folder with a non-collider .kn5
    for p in sorted(base.rglob("*.kn5")):
        if p.name.lower() != "collider.kn5":
            return p.parent
    for p in sorted(base.rglob("*.kn5")):
        return p.parent
    raise Ac1ReadError(f"No .kn5 files found inside {base}")


def load_ac1_car(source_path: Path | str, skin_name: Optional[str] = None, max_lods: int = 3) -> Ac1CarPackage:
    """Load an AC1 car from either a directory or a .zip archive."""
    src = Path(source_path)
    temp_dir: Optional[Path] = None
    if src.is_file() and src.suffix.lower() == ".zip":
        temp_dir = Path(tempfile.mkdtemp(prefix="ac2evo_zip_"))
        with zipfile.ZipFile(src, "r") as zf:
            zf.extractall(temp_dir)
        car_dir = _find_car_root_in_extracted(temp_dir)
    elif src.is_dir():
        car_dir = _find_car_root_in_extracted(src)
    else:
        raise Ac1ReadError(f"Source path not found or unsupported: {src}")

    car_id = re.sub(r"[^a-z0-9_]", "_", car_dir.name.lower()).strip("_") or "converted_car"
    warnings: List[str] = []

    # 1. Load data/ and data.acd (unpacked data/ overrides data.acd)
    def _is_clean_ini_bytes(raw_b: bytes) -> bool:
        if not raw_b:
            return False
        sample = raw_b[:240]
        printable = sum(32 <= b < 127 or b in (9, 10, 13) for b in sample) / max(1, len(sample))
        return printable >= 0.80 and (b"[" in raw_b[:512] or b"=" in raw_b[:512])

    data_files: Dict[str, bytes] = {}
    acd_path = car_dir / "data.acd"
    if acd_path.is_file():
        candidate_keys: List[str] = [car_dir.name]
        # Renamed 3rd-party folders often keep original ID in sfx/<id>.bank or <id>.kn5!
        sfx_dir = car_dir / "sfx"
        if sfx_dir.is_dir():
            for bp in sorted(sfx_dir.glob("*.bank")):
                if bp.stem.lower() != "common":
                    candidate_keys.append(bp.stem)
        for kp in sorted(car_dir.glob("*.kn5")):
            if kp.name.lower() != "collider.kn5":
                st = kp.stem
                candidate_keys.append(st)
                stripped = re.sub(r"(_lod_?[a-d0-9]|_hr|_lr)$", "", st, flags=re.IGNORECASE)
                if stripped and stripped != st:
                    candidate_keys.append(stripped)
        stripped_dir = re.sub(r"[\s_-]+(v?\d+(?:\.\d+)*|\(\d+\)|copy|final|fix)$", "", car_dir.name, flags=re.IGNORECASE).strip(" _-")
        if stripped_dir and stripped_dir != car_dir.name:
            candidate_keys.append(stripped_dir)

        seen_k = set()
        decoded_acd: Dict[str, bytes] = {}
        for ck in candidate_keys:
            kl = ck.lower()
            if not kl or kl in seen_k:
                continue
            seen_k.add(kl)
            try:
                cand = read_acd_archive(acd_path, ck)
                probe = cand.get("car.ini") or cand.get("engine.ini") or next(iter(cand.values()), b"")
                if probe and _is_clean_ini_bytes(probe):
                    decoded_acd = cand
                    break
                if not decoded_acd and cand:
                    decoded_acd = cand
            except Exception:
                continue
        if decoded_acd:
            data_files.update(decoded_acd)

    data_dir = car_dir / "data"
    if data_dir.is_dir():
        for p in data_dir.iterdir():
            if p.is_file():
                data_files[p.name.lower()] = p.read_bytes()

    if not data_files:
        warnings.append("No data/ or data.acd physics files found; using default physics template.")

    # Verify decoded car.ini looks like text (if data.acd key differed because folder was renamed!)
    if "car.ini" in data_files:
        if not _is_clean_ini_bytes(data_files["car.ini"]):
            warnings.append(
                "data.acd decryption did not yield clean text (was the car folder renamed?); using safe physics defaults."
            )
            data_files = {k: v for k, v in data_files.items() if (data_dir / k).is_file()}

    # 2. UI metadata
    ui_info: Dict = {}
    ui_json = car_dir / "ui" / "ui_car.json"
    if ui_json.is_file():
        try:
            raw_txt = ui_json.read_text(encoding="utf-8", errors="replace")
            # Strip control chars / trailing commas common in AC1 mod ui_car.json
            raw_txt = re.sub(r"[\x00-\x1f]", " ", raw_txt)
            raw_txt = re.sub(r",\s*([}\]])", r"\1", raw_txt)
            ui_info = json.loads(raw_txt)
        except Exception as e:
            warnings.append(f"Could not parse ui/ui_car.json cleanly: {e}")

    # 3. Resolve LOD KN5s from lods.ini (or fallback to largest .kn5)
    lod_specs: List[Tuple[float, Path]] = []
    if "lods.ini" in data_files:
        lods_ini = parse_ini(data_files["lods.ini"].decode("utf-8", errors="replace"))
        for idx in range(6):
            sec = lods_ini.get(f"LOD_{idx}")
            if not sec:
                continue
            fn = sec.get("FILE", "").strip()
            lod_in = parse_float_str(sec.get("IN"), float(idx * 20))
            if fn:
                p = car_dir / fn
                if p.is_file():
                    # AC1 mods sometimes place add-on .kn5s (e.g. codriver.kn5) in [LOD_1] with IN=0.
                    # In AC EVO, a second MeshLodData with lodIn <= prev_lodIn shadows LOD0 completely!
                    if lod_specs and lod_in <= lod_specs[-1][0] + 0.5:
                        continue
                    lod_specs.append((lod_in, p))
    if not lod_specs:
        kn5_candidates = [p for p in sorted(car_dir.glob("*.kn5")) if p.name.lower() != "collider.kn5"]
        if not kn5_candidates:
            raise Ac1ReadError(f"No car model .kn5 found in {car_dir}")
        # Pick largest as LOD0
        kn5_candidates.sort(key=lambda p: p.stat().st_size, reverse=True)
        lod_specs.append((0.0, kn5_candidates[0]))

    kn5_lods: List[Tuple[float, Ac1Kn5]] = []
    for lod_in, kp in lod_specs[:max_lods]:
        try:
            parsed = parse_kn5_file(kp)
            kn5_lods.append((lod_in, parsed))
        except EncryptedModError:
            if not kn5_lods:
                raise
            warnings.append(f"Skipped secondary LOD {kp.name} (encrypted or unreadable)")
        except Exception as e:
            if not kn5_lods:
                raise
            warnings.append(f"Skipped secondary LOD {kp.name}: {e}")

    # 4. Collider KN5
    collider_kn5: Optional[Ac1Kn5] = None
    col_p = car_dir / "collider.kn5"
    if col_p.is_file():
        try:
            collider_kn5 = parse_kn5_file(col_p)
        except Exception as e:
            warnings.append(f"Could not parse collider.kn5 ({e}); will generate convex/box collider from body.")

    # 5. Skins & texture overrides
    skins_dir = car_dir / "skins"
    available_skins: List[str] = []
    if skins_dir.is_dir():
        available_skins = sorted(d.name for d in skins_dir.iterdir() if d.is_dir())

    selected_skin: Optional[str] = None
    if skin_name and skin_name in available_skins:
        selected_skin = skin_name
    elif available_skins:
        selected_skin = available_skins[0]

    skin_textures: Dict[str, bytes] = {}
    preview_image: Optional[bytes] = None
    if selected_skin:
        sdir = skins_dir / selected_skin
        for f in sdir.iterdir():
            if f.is_file() and f.suffix.lower() in (".dds", ".png", ".jpg", ".jpeg", ".tga"):
                if f.name.lower() in ("preview.jpg", "preview.png"):
                    preview_image = f.read_bytes()
                elif f.name.lower() != "livery.png":
                    skin_textures[f.name.lower()] = f.read_bytes()

    body_shadow_png: Optional[bytes] = None
    for cand in (car_dir / "body_shadow.png", car_dir / "data" / "body_shadow.png"):
        if cand.is_file():
            body_shadow_png = cand.read_bytes()
            break

    lights_ini_dict = (
        parse_ini(data_files["lights.ini"].decode("utf-8", errors="replace"))
        if "lights.ini" in data_files
        else {}
    )
    popup_lights_anim = discover_popup_lights_ksanim(car_dir, lights_ini_dict)

    return Ac1CarPackage(
        car_id=car_id,
        root_dir=car_dir,
        temp_dir=temp_dir,
        ui_info=ui_info,
        data_files=data_files,
        kn5_lods=kn5_lods,
        collider_kn5=collider_kn5,
        available_skins=available_skins,
        selected_skin=selected_skin,
        skin_textures=skin_textures,
        body_shadow_png=body_shadow_png,
        preview_image=preview_image,
        popup_lights_anim=popup_lights_anim,
        warnings=warnings,
    )
