"""AC1 KN5 scene graph -> AC EVO official MeshData (.mesh) converter.

Generates:
  - <car>_exterior.mesh  (body + exterior parts + standard AC EVO wheel/hub/disc/mirror skeleton)
  - <car>_interior.mesh  (cockpit + STEER_BASE steering wheel bone + MIRROR_0)
  - <car>_rim_lf.mesh    (front/left wheel rim centered at origin)
  - <car>_rim_rf.mesh    (front/right wheel rim centered at origin)
  - <car>_collider.mesh  (from collider.kn5 or low-poly hull from exterior bounds)
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

import numpy as np

from .ac1_reader import Ac1Kn5, Ac1Mesh, Ac1Node, parse_float_str, parse_vec3_str
from .lights_converter import PopupLightsRig
from .material_converter import ConvertedMaterialSet
from .proto_loader import get_message_class


@dataclass
class SuspensionLinkSpec:
    """Articulated front suspension linkage (rack tie-rod, pushrod/pull-rod, or upper/lower wishbone A-arm)."""
    bone_name: str                       # "SUSP_STEER_LF" | "SUSP_PUSHROD_LF" | "SUSP_ARM_UP_LF" | "SUSP_ARM_LOW_LF"
    dir_bone_name: str                   # "DIR_SUSP_STEER_LF" | "DIR_SUSP_PUSHROD_LF" | ...
    side: str                            # "LF" | "RF"
    mode: str                            # "rack" | "rocker" | "arm_up" | "arm_low"
    p_in: Tuple[float, float, float]     # Chassis steering rack / rocker / wishbone inboard anchor
    p_out: Tuple[float, float, float]    # Steering knuckle / upright outer balljoint


@dataclass
class FrontSuspensionRig:
    """Complete 3D front steering kingpin + articulated linkage rig analyzed from AC1 KN5 & physics."""
    kingpin_pos: Dict[str, Tuple[float, float, float]] = field(default_factory=dict)
    kingpin_axis: Dict[str, Tuple[float, float, float]] = field(default_factory=dict)
    links: Dict[str, SuspensionLinkSpec] = field(default_factory=dict)
    whole_mesh_link_map: Dict[str, str] = field(default_factory=dict)
    comp_mesh_link_map: Dict[str, Dict[int, str]] = field(default_factory=dict)


@dataclass
class ConvertedMeshes:
    files: Dict[str, bytes] = field(default_factory=dict)
    bounds_min: Tuple[float, float, float] = (-0.9, 0.0, -2.2)
    bounds_max: Tuple[float, float, float] = (0.9, 1.3, 2.2)
    wheel_positions: Dict[str, Tuple[float, float, float]] = field(default_factory=dict)
    kingpin_positions: Dict[str, Tuple[float, float, float]] = field(default_factory=dict)
    kingpin_axes: Dict[str, Tuple[float, float, float]] = field(default_factory=dict)
    susp_link_bones: List[str] = field(default_factory=list)
    steer_pivot: Tuple[float, float, float] = (0.32, 0.80, 0.35)
    steer_rim_center: Tuple[float, float, float] = (0.32, 0.80, 0.35)
    steer_matrix: np.ndarray = field(default_factory=lambda: np.eye(4, dtype=np.float32))
    steer_radius_m: float = 0.155
    matched_needle_bones: Dict[str, str] = field(default_factory=dict)
    has_display_mesh: bool = False
    has_interior: bool = False
    has_rim_lf: bool = False
    has_rim_rf: bool = False
    has_rim_lr: bool = False
    has_rim_rr: bool = False
    has_rim_blur_lf: bool = False
    has_rim_blur_rf: bool = False
    has_rim_blur_lr: bool = False
    has_rim_blur_rr: bool = False
    front_rim_diam_m: Optional[float] = None
    rear_rim_diam_m: Optional[float] = None
    front_rim_width_m: Optional[float] = None
    rear_rim_width_m: Optional[float] = None
    use_evo_tyre_mesh: bool = True
    dummy_tyre_mesh_path: Optional[str] = None
    total_exterior_verts: int = 0
    total_exterior_tris: int = 0
    total_interior_verts: int = 0
    total_interior_tris: int = 0
    warnings: List[str] = field(default_factory=list)


def _set_matrix_data(mat_msg, m: np.ndarray) -> None:
    """Write a (4, 4) row-vector float32 matrix into AC EVO MatrixData."""
    mat_msg.m00 = float(m[0, 0]); mat_msg.m01 = float(m[0, 1]); mat_msg.m02 = float(m[0, 2]); mat_msg.m03 = float(m[0, 3])
    mat_msg.m10 = float(m[1, 0]); mat_msg.m11 = float(m[1, 1]); mat_msg.m12 = float(m[1, 2]); mat_msg.m13 = float(m[1, 3])
    mat_msg.m20 = float(m[2, 0]); mat_msg.m21 = float(m[2, 1]); mat_msg.m22 = float(m[2, 2]); mat_msg.m23 = float(m[2, 3])
    mat_msg.m30 = float(m[3, 0]); mat_msg.m31 = float(m[3, 1]); mat_msg.m32 = float(m[3, 2]); mat_msg.m33 = float(m[3, 3])


def _translation_matrix(xyz: Tuple[float, float, float]) -> np.ndarray:
    m = np.eye(4, dtype=np.float32)
    m[3, 0] = xyz[0]
    m[3, 1] = xyz[1]
    m[3, 2] = xyz[2]
    return m


def _make_kingpin_matrix(
    pos: Tuple[float, float, float],
    up_axis: Tuple[float, float, float] = (0.0, 1.0, 0.0),
) -> np.ndarray:
    """Build an orthonormal 4x4 row-vector bone matrix at `pos` with local +Y aligned to `up_axis`.

    Matches official AC EVO Giulia GTAm & RX-7 FD tilted HUB_LF/RF kingpin bone orientation.
    """
    uy = np.array(up_axis, dtype=np.float64)
    ny = float(np.linalg.norm(uy))
    uy = (uy / ny) if ny > 1e-6 else np.array([0.0, 1.0, 0.0], dtype=np.float64)
    if uy[1] < 0.0:
        uy = -uy
    z_ref = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    ux = np.cross(uy, z_ref)
    nx = float(np.linalg.norm(ux))
    ux = (ux / nx) if nx > 1e-6 else np.array([1.0, 0.0, 0.0], dtype=np.float64)
    uz = np.cross(ux, uy)
    uz /= max(float(np.linalg.norm(uz)), 1e-6)
    m = np.eye(4, dtype=np.float32)
    m[0, :3] = ux.astype(np.float32)
    m[1, :3] = uy.astype(np.float32)
    m[2, :3] = uz.astype(np.float32)
    m[3, :3] = np.array(pos, dtype=np.float32)
    return m


def _make_lookat_matrix(
    origin: Tuple[float, float, float],
    target: Tuple[float, float, float],
) -> np.ndarray:
    """Build a right-handed orthonormal 4x4 row-vector LookAt bone matrix at `origin`
    whose local +X (row 0) points directly at `target`.

    Matches official AC EVO DIR_SUSP_* convention (58/58 official bones satisfy
    dot(world_row0, normalize(DIR_pos - bone_pos)) == +1.000).
    """
    o = np.array(origin, dtype=np.float64)
    t = np.array(target, dtype=np.float64)
    d = t - o
    dn = float(np.linalg.norm(d))
    if dn < 1e-6:
        return _translation_matrix(origin)
    ux = d / dn
    ref_up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    if abs(float(np.dot(ux, ref_up))) > 0.98:
        ref_up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    uz = np.cross(ux, ref_up)
    uz /= max(float(np.linalg.norm(uz)), 1e-6)
    uy = np.cross(uz, ux)
    uy /= max(float(np.linalg.norm(uy)), 1e-6)
    m = np.eye(4, dtype=np.float32)
    m[0, :3] = ux.astype(np.float32)
    m[1, :3] = uy.astype(np.float32)
    m[2, :3] = uz.astype(np.float32)
    m[3, :3] = o.astype(np.float32)
    return m


def _classify_body_in_wheel_component(
    cpos: np.ndarray,
    wheel_positions: Dict[str, Tuple[float, float, float]],
    mat_cat: str,
) -> Optional[str]:
    """Detect circular wheel-hub / brake-backplate / rotor OR compact inner-barrel upright components
    mistakenly left under CAR_BODY (e.g. Ferrari 499P Object-18 hub plates & knuckle brackets that
    otherwise clip straight through steered wheels).
    """
    if len(cpos) < 12:
        return None
    cx, cy, cz = (float(cpos[:, 0].mean()), float(cpos[:, 1].mean()), float(cpos[:, 2].mean()))
    spx = float(cpos[:, 0].max() - cpos[:, 0].min())
    spy = float(cpos[:, 1].max() - cpos[:, 1].min())
    spz = float(cpos[:, 2].max() - cpos[:, 2].min())
    if spx >= 0.10 or max(spy, spz) > 0.44:
        return None
    x_min_abs = float(np.min(np.abs(cpos[:, 0])))
    for suf in ("LF", "RF", "LR", "RR"):
        wp = wheel_positions.get(f"WHEEL_{suf}")
        if wp is None:
            continue
        wx, wy, wz = wp
        if (cx * wx) <= 0.0:
            continue
        # 1. Circular wheel-axis hub / brake backplate / rotor
        if (
            len(cpos) >= 40
            and 0.08 <= spy <= 0.44
            and 0.08 <= spz <= 0.44
            and abs(spy - spz) < 0.065
            and abs(cx - wx) < 0.18
            and x_min_abs >= abs(wx) - 0.18
            and math.hypot(cy - wy, cz - wz) < 0.055
        ):
            if mat_cat == "disc" or (spx >= 0.025 and spy >= 0.24):
                return f"DISC_{suf}"
            return f"SUSP_{suf}"
        # 2. Compact upright strut / caliper bracket / balljoint clevis strictly inside inner wheel barrel (r < 0.18 m)
        if (
            max(spy, spz) < 0.26
            and abs(cx - wx) < 0.14
            and x_min_abs >= abs(wx) - 0.14
            and float(np.max(np.hypot(cpos[:, 1] - wy, cpos[:, 2] - wz))) < 0.18
        ):
            return f"SUSP_{suf}"
    return None


def _split_strict_mesh_components(
    pos: np.ndarray,
    nrm: np.ndarray,
    uv: np.ndarray,
    tan4: np.ndarray,
    idx: np.ndarray,
) -> List[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """Split a mesh strictly by vertex-triangle connectivity (no bbox proximity merging),
    sorted descending by triangle count so component indices are 100% deterministic.
    """
    n = len(pos)
    tris = idx.reshape(-1, 3)
    if len(tris) <= 2 or n < 3:
        return [(pos, nrm, uv, tan4, idx)]
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for t in tris:
        a, b, c = int(t[0]), int(t[1]), int(t[2])
        ra, rb, rc = find(a), find(b), find(c)
        if rb != ra:
            parent[rb] = ra
        if rc != ra:
            parent[rc] = ra

    comp_tris: Dict[int, List[int]] = {}
    for ti, t in enumerate(tris):
        comp_tris.setdefault(find(int(t[0])), []).append(ti)
    if len(comp_tris) <= 1:
        return [(pos, nrm, uv, tan4, idx)]

    out: List[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    for _, tlist in sorted(comp_tris.items(), key=lambda kv: len(kv[1]), reverse=True):
        sub_t = tris[tlist]
        uniq, inv = np.unique(sub_t.reshape(-1), return_inverse=True)
        out.append((pos[uniq], nrm[uniq], uv[uniq], tan4[uniq], inv.astype(np.uint32)))
    return out


def _transform_mesh_to_space(
    mesh: Ac1Mesh,
    target_inv_matrix: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Transform mesh vertices/normals/tangents into world space (or local space of target_inv_matrix).

    Returns empty arrays if the node transform or vertices contain non-finite values or absurd outliers.
    """
    empty = (
        np.zeros((0, 3), dtype=np.float32),
        np.zeros((0, 3), dtype=np.float32),
        np.zeros((0, 2), dtype=np.float32),
        np.zeros((0, 4), dtype=np.float32),
        np.zeros((0,), dtype=np.uint32),
    )
    if len(mesh.positions) == 0 or len(mesh.indices) < 3:
        return empty
    m = mesh.world_matrix if target_inv_matrix is None else (mesh.world_matrix @ target_inv_matrix)
    if not np.all(np.isfinite(m)) or not np.all(np.isfinite(mesh.positions)):
        return empty
    rot = m[:3, :3]
    trans = m[3, :3]

    pos = mesh.positions @ rot + trans
    if not np.all(np.isfinite(pos)):
        return empty
    # Filter stray off-axis artist helper/orphan submeshes (allows full semi-trucks up to 24m long)
    if (
        float(np.max(np.abs(pos[:, 0]))) > 6.0
        or float(np.min(pos[:, 1])) < -4.0
        or float(np.max(pos[:, 1])) > 8.0
        or float(np.max(np.abs(pos[:, 2]))) > 24.0
    ):
        return empty

    # Normal matrix = inverse transpose of upper 3x3 (handles non-uniform scale or mirror flips!)
    det = float(np.linalg.det(rot))
    if math.isfinite(det) and abs(det) > 1e-8:
        nmat = np.linalg.inv(rot).T
    else:
        nmat = rot
    raw_nrm = np.where(np.isfinite(mesh.normals), mesh.normals, 0.0)
    nrm = raw_nrm @ nmat
    nrm = np.where(np.isfinite(nrm), nrm, 0.0)
    nlen = np.linalg.norm(nrm, axis=1, keepdims=True)
    nrm = np.where(nlen > 1e-6, nrm / np.maximum(nlen, 1e-6), np.array([0.0, 1.0, 0.0], dtype=np.float32))

    raw_tan = np.where(np.isfinite(mesh.tangents), mesh.tangents, 0.0)
    tan3 = raw_tan @ rot
    tan3 = np.where(np.isfinite(tan3), tan3, 0.0)
    tlen = np.linalg.norm(tan3, axis=1, keepdims=True)
    # Fallback tangent perpendicular to normal if KN5 tangent is degenerate
    fallback_t = np.cross(nrm, np.array([0.0, 1.0, 0.0], dtype=np.float32))
    fb_len = np.linalg.norm(fallback_t, axis=1, keepdims=True)
    fallback_t = np.where(
        fb_len > 1e-4,
        fallback_t / np.maximum(fb_len, 1e-6),
        np.array([1.0, 0.0, 0.0], dtype=np.float32),
    )
    tan3 = np.where(tlen > 1e-5, tan3 / np.maximum(tlen, 1e-6), fallback_t)
    # 4-component tangent (tx, ty, tz, handedness)
    handedness = -1.0 if (not math.isfinite(det) or det >= 0.0) else 1.0
    tan4 = np.concatenate([tan3, np.full((len(tan3), 1), handedness, dtype=np.float32)], axis=1)

    uvs = np.where(np.isfinite(mesh.uvs), mesh.uvs, 0.0)

    indices = mesh.indices.copy()
    if math.isfinite(det) and det < 0.0 and len(indices) >= 3:
        # Flip triangle winding when mirrored by negative-determinant transform
        tri = indices.reshape(-1, 3)
        indices = np.ascontiguousarray(tri[:, [0, 2, 1]]).reshape(-1)

    return (
        pos.astype(np.float32),
        nrm.astype(np.float32),
        uvs.astype(np.float32),
        tan4.astype(np.float32),
        indices.astype(np.uint32),
    )


def _orthonormalize_matrix(mat: np.ndarray) -> np.ndarray:
    """Return a clean right-handed orthonormal 4x4 float32 row-vector transform preserving translation."""
    m = np.eye(4, dtype=np.float32)
    if not np.all(np.isfinite(mat)):
        return m
    r = np.asarray(mat[:3, :3], dtype=np.float64)
    try:
        u, _, vt = np.linalg.svd(r)
        r_orth = u @ vt
        if float(np.linalg.det(r_orth)) < 0.0:
            u[:, -1] *= -1.0
            r_orth = u @ vt
        if np.all(np.isfinite(r_orth)):
            m[:3, :3] = r_orth.astype(np.float32)
    except np.linalg.LinAlgError:
        pass
    m[3, :3] = np.asarray(mat[3, :3], dtype=np.float32)
    return m


def _find_node_world_pos(kn5: Ac1Kn5, candidate_names: Tuple[str, ...]) -> Optional[Tuple[float, float, float]]:
    for cname in candidate_names:
        cu = cname.upper()
        for node in kn5.nodes:
            if node.name.upper() == cu:
                t = node.world_matrix[3, :3]
                if np.all(np.isfinite(t)) and float(np.max(np.abs(t))) < 20.0:
                    return (float(t[0]), float(t[1]), float(t[2]))
    return None


def _find_node_world_matrix(kn5: Ac1Kn5, candidate_names: Tuple[str, ...]) -> Optional[np.ndarray]:
    """Find the highest-priority matching KN5 node and return its orthonormalized world 4x4 matrix."""
    for cname in candidate_names:
        cu = cname.upper()
        for node in kn5.nodes:
            if node.name.upper() == cu:
                t = node.world_matrix[3, :3]
                if np.all(np.isfinite(node.world_matrix)) and float(np.max(np.abs(t))) < 20.0:
                    return _orthonormalize_matrix(node.world_matrix)
    return None


def _project_screen_uvs(pos: np.ndarray, nrm: np.ndarray) -> np.ndarray:
    """Re-project a cockpit digital display mesh's UVs cleanly onto [0..1, 0..1] matching AC EVO Coherent UI.

    Verified on official ks_ferrari_296_gt3_interior.mesh INT_DISPLAY:
      leftmost (+X)  -> U = 0.0
      rightmost (-X) -> U = 1.0
      topmost (+Y)   -> V = 0.0
      bottommost (-Y)-> V = 1.0
    """
    if len(pos) < 3:
        return np.zeros((len(pos), 2), dtype=np.float32)
    c = pos.mean(axis=0).astype(np.float64)
    # Determine average screen face normal pointing roughly toward driver (-Z)
    mean_n = nrm.mean(axis=0).astype(np.float64)
    n_len = float(np.linalg.norm(mean_n))
    if n_len < 1e-4:
        mean_n = np.array([0.0, 0.2, -0.98], dtype=np.float64)
    else:
        mean_n /= n_len
    if mean_n[2] > 0.0:
        mean_n = -mean_n

    # Screen right axis points toward car -X (viewer's right when looking forward +Z)
    world_up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    u_right = np.cross(mean_n, world_up)
    r_len = float(np.linalg.norm(u_right))
    if r_len < 1e-4:
        u_right = np.array([-1.0, 0.0, 0.0], dtype=np.float64)
    else:
        u_right /= r_len
    if u_right[0] > 0.0:
        u_right = -u_right

    u_down = np.cross(u_right, mean_n)
    d_len = float(np.linalg.norm(u_down))
    if d_len < 1e-4:
        u_down = np.array([0.0, -1.0, 0.0], dtype=np.float64)
    else:
        u_down /= d_len
    if u_down[1] > 0.0:
        u_down = -u_down

    rel = pos.astype(np.float64) - c
    dx = rel @ u_right
    dy = rel @ u_down
    span_x = float(dx.max() - dx.min())
    span_y = float(dy.max() - dy.min())
    u = (dx - dx.min()) / max(span_x, 1e-4)
    v = (dy - dy.min()) / max(span_y, 1e-4)
    return np.stack([u, v], axis=1).astype(np.float32)


def _split_mesh_by_x(
    pos: np.ndarray,
    nrm: np.ndarray,
    uv: np.ndarray,
    tan4: np.ndarray,
    idx: np.ndarray,
) -> Tuple[
    Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray],
    Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray],
]:
    """Split a combined left+right exterior mirror mesh into (+X left, -X right) submeshes."""
    tris = idx.reshape(-1, 3)
    tri_cx = pos[tris, 0].mean(axis=1)
    left_tris = tris[tri_cx >= 0.0]
    right_tris = tris[tri_cx < 0.0]

    def _compact(sub_tris: np.ndarray):
        if len(sub_tris) == 0:
            return (
                np.zeros((0, 3), dtype=np.float32),
                np.zeros((0, 3), dtype=np.float32),
                np.zeros((0, 2), dtype=np.float32),
                np.zeros((0, 4), dtype=np.float32),
                np.zeros((0,), dtype=np.uint32),
            )
        uniq, inv = np.unique(sub_tris.reshape(-1), return_inverse=True)
        return (pos[uniq], nrm[uniq], uv[uniq], tan4[uniq], inv.astype(np.uint32))

    return _compact(left_tris), _compact(right_tris)


def _split_connected_components(
    pos: np.ndarray,
    nrm: np.ndarray,
    uv: np.ndarray,
    tan4: np.ndarray,
    idx: np.ndarray,
) -> List[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """Split a mesh into vertex-connected triangle components (separates multi-screen meshes like Pagani SUB14)."""
    n = len(pos)
    tris = idx.reshape(-1, 3)
    if len(tris) <= 2 or n < 3:
        return [(pos, nrm, uv, tan4, idx)]

    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for t in tris:
        a, b, c = int(t[0]), int(t[1]), int(t[2])
        ra, rb, rc = find(a), find(b), find(c)
        if rb != ra:
            parent[rb] = ra
        if rc != ra:
            parent[rc] = ra

    comp_tris: Dict[int, List[int]] = {}
    for ti, t in enumerate(tris):
        comp_tris.setdefault(find(int(t[0])), []).append(ti)

    if len(comp_tris) <= 1:
        return [(pos, nrm, uv, tan4, idx)]

    # Merge spatially adjacent vertex islands (gap <= 5 cm) so unwelded sub-quads of the same
    # screen (e.g. ACFL F1 g_LCD) stay together while distant physical screens (e.g. Pagani
    # cluster LCD vs center console screen, >20 cm apart) are cleanly separated!
    raw_groups = list(comp_tris.values())
    bboxes = []
    for tri_indices in raw_groups:
        vi = np.unique(tris[tri_indices].reshape(-1))
        sub = pos[vi]
        bboxes.append((sub.min(axis=0), sub.max(axis=0)))

    m = len(raw_groups)
    gpar = list(range(m))

    def gfind(a: int) -> int:
        while gpar[a] != a:
            gpar[a] = gpar[gpar[a]]
            a = gpar[a]
        return a

    for i in range(m):
        min_i, max_i = bboxes[i]
        for j in range(i + 1, m):
            min_j, max_j = bboxes[j]
            gap = np.maximum(0.0, np.maximum(min_i - max_j, min_j - max_i))
            if float(np.linalg.norm(gap)) <= 0.05:
                ri, rj = gfind(i), gfind(j)
                if ri != rj:
                    gpar[rj] = ri

    merged: Dict[int, List[int]] = {}
    for i, tri_indices in enumerate(raw_groups):
        merged.setdefault(gfind(i), []).extend(tri_indices)

    if len(merged) <= 1:
        return [(pos, nrm, uv, tan4, idx)]

    parts: List[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    for tri_indices in merged.values():
        sub_t = tris[tri_indices]
        uniq, inv = np.unique(sub_t.reshape(-1), return_inverse=True)
        parts.append((pos[uniq], nrm[uniq], uv[uniq], tan4[uniq], inv.astype(np.uint32)))
    return parts


def _ancestor_tokens(node_path: str) -> List[str]:
    return [seg.upper() for seg in node_path.split("/") if seg]


def _make_wheel_align_inv(wheel_mat: np.ndarray) -> np.ndarray:
    """Build a right-multiplying 4x4 inverse matrix that:
    1) Centers the wheel at its KN5 node pivot (-wpos), AND
    2) Removes any baked-in AC1 KN5 camber/toe tilt on the wheel node's X spin axis
       using a minimal-angle SO(3) rotation onto world +X (1, 0, 0).

    Fixes eccentric wheel wobble ("轮胎旋转轴对不齐") on cars whose KN5 WHEEL_* nodes
    carry static camber/toe rotations (e.g. F1 RB20 3.8 deg, WRC Fiesta 2.6 deg, Pagani 1.0 deg)
    without mirroring left/right or altering spin roll.
    """
    m = _orthonormalize_matrix(wheel_mat)
    wpos = m[3, :3].astype(np.float64)
    x_ax = m[0, :3].astype(np.float64)
    xn = float(np.linalg.norm(x_ax))
    if xn > 1e-6:
        x_ax = x_ax / xn
    else:
        x_ax = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    if x_ax[0] < 0.0:
        x_ax = -x_ax

    r_align_t = np.eye(3, dtype=np.float64)
    # Apply minimal-angle tilt correction whenever node X axis is within ~31 deg of world +X
    if x_ax[0] >= 0.85:
        target = np.array([1.0, 0.0, 0.0], dtype=np.float64)
        axis = np.cross(x_ax, target)
        s = float(np.linalg.norm(axis))
        c = float(np.dot(x_ax, target))
        if s > 1e-6:
            ax = axis / s
            k_mat = np.array(
                [
                    [0.0, -ax[2], ax[1]],
                    [ax[2], 0.0, -ax[0]],
                    [-ax[1], ax[0], 0.0],
                ],
                dtype=np.float64,
            )
            r_align = np.eye(3, dtype=np.float64) + s * k_mat + (1.0 - c) * (k_mat @ k_mat)
            # Row-vector convention: p_new = (p - wpos) @ r_align.T
            r_align_t = r_align.T

    out_m = np.eye(4, dtype=np.float32)
    out_m[:3, :3] = r_align_t.astype(np.float32)
    out_m[3, :3] = (-wpos @ r_align_t).astype(np.float32)
    return out_m


def _recenter_wheel_lods_yz(
    wheel_lods: List[Tuple[float, _LodAccumulator]],
) -> Tuple[float, float]:
    """Recenter wheel rim/tyre vertices so their outer cylindrical spin axis passes through (Y=0, Z=0).

    Uses outer-rim vertices (r >= 65% of max radius) from LOD0 so asymmetric spokes or valve stems
    never skew the geometric spin axis. Applies the exact same (-cy, -cz) offset across all LODs.
    Returns (cy, cz) applied (in meters).
    """
    if not wheel_lods:
        return (0.0, 0.0)
    lod0_acc = wheel_lods[0][1]
    pts_list: List[np.ndarray] = []
    for chunks in lod0_acc.groups.values():
        for pos, *_ in chunks:
            if len(pos) > 0:
                pts_list.append(pos)
    if not pts_list:
        return (0.0, 0.0)
    all_pts = np.concatenate(pts_list, axis=0)
    if len(all_pts) < 3:
        return (0.0, 0.0)

    r = np.sqrt(all_pts[:, 1] ** 2 + all_pts[:, 2] ** 2)
    r_max = float(r.max())
    outer = all_pts[r >= r_max * 0.65] if r_max > 0.05 else all_pts
    if len(outer) < 12:
        outer = all_pts
    cy = 0.5 * float(outer[:, 1].min() + outer[:, 1].max())
    cz = 0.5 * float(outer[:, 2].min() + outer[:, 2].max())
    if math.hypot(cy, cz) < 1e-4 or math.hypot(cy, cz) > 0.15:
        return (0.0, 0.0)

    shift = np.array([0.0, cy, cz], dtype=np.float32)
    for _, acc in wheel_lods:
        for key, chunks in acc.groups.items():
            acc.groups[key] = [
                (pos - shift, nrm, uv, tan4, idx, bidx)
                for (pos, nrm, uv, tan4, idx, bidx) in chunks
            ]
    return (cy, cz)


_CORNER_TOKEN_ALIASES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("LF", ("LF", "FL")),
    ("RF", ("RF", "FR")),
    ("LR", ("LR", "RL")),
    ("RR", ("RR",)),
)


def _match_corner_token(tokens: List[str], prefixes: Tuple[str, ...]) -> Optional[str]:
    """Match e.g. WHEEL_LR / DISC_RF / ORECA_03A_DISC_LF_LADX -> 'LR'/'RF'/'LF'.

    CRITICAL: Walk parent-to-child (root -> leaf) and check ALL 4 corners at each ancestor,
    preferring exact AC1 hierarchy dummy names (WHEEL_LR, WHEEL_RR, SUSP_RF, HUB_RF, DISC_RF)
    over cloned child mesh names (e.g. WHEEL_LR/_wheel_lf__009, WHEEL_RR/RIM_RR/RIM_LR_MESH1)!
    """
    # Pass 1: Authoritative exact AC1 parent dummy match (parent-first across all 4 corners)
    for t in tokens:
        for pref in prefixes:
            for suffix, aliases in _CORNER_TOKEN_ALIASES:
                for al in aliases:
                    if t == f"{pref}_{al}":
                        return suffix
    # Pass 2: Prefixed/suffixed substring match (parent-first across all 4 corners)
    for t in tokens:
        for pref in prefixes:
            for suffix, aliases in _CORNER_TOKEN_ALIASES:
                for al in aliases:
                    exact = f"{pref}_{al}"
                    if t.endswith(f"_{exact}") or f"_{exact}_" in t or t.startswith(f"{exact}_"):
                        return suffix
    return None


def _resolve_spatial_corner(
    pos: np.ndarray,
    current_suf: str,
    wheel_positions: Dict[str, Tuple[float, float, float]],
) -> str:
    """Guard against artist copy-pasted corner names (e.g. SUP_UPPER_RR/SUSP_LR_upper_mesh1 or
    misnamed root dummies) by checking actual 3D world centroid against all 4 WHEEL_* hubs.
    """
    if len(pos) == 0 or not wheel_positions or f"WHEEL_{current_suf}" not in wheel_positions:
        return current_suf
    c = pos.mean(axis=0)
    if not np.all(np.isfinite(c)):
        return current_suf
    cx, cy, cz = float(c[0]), float(c[1]), float(c[2])
    cur_w = wheel_positions[f"WHEEL_{current_suf}"]
    d_cur = math.sqrt((cx - cur_w[0]) ** 2 + (cy - cur_w[1]) ** 2 + (cz - cur_w[2]) ** 2)
    if d_cur <= 0.50:
        return current_suf
    best_suf = current_suf
    best_d = d_cur
    for suf in ("LF", "RF", "LR", "RR"):
        wp = wheel_positions.get(f"WHEEL_{suf}")
        if wp is None:
            continue
        d = math.sqrt((cx - wp[0]) ** 2 + (cy - wp[1]) ** 2 + (cz - wp[2]) ** 2)
        if d < best_d:
            best_d = d
            best_suf = suf
    if best_suf != current_suf and best_d < 0.40:
        return best_suf
    return current_suf


def _nearest_wheel_corner(
    pos: np.ndarray,
    wheel_positions: Dict[str, Tuple[float, float, float]],
    max_dist: float = 0.52,
) -> Optional[str]:
    """Return nearest corner ('LF'|'RF'|'LR'|'RR') to a mesh centroid if within max_dist meters."""
    if len(pos) == 0 or not wheel_positions:
        return None
    c = pos.mean(axis=0)
    best_suf = None
    best_d = max_dist
    for suf in ("LF", "RF", "LR", "RR"):
        wp = wheel_positions.get(f"WHEEL_{suf}")
        if wp is None:
            continue
        d = float(math.sqrt((c[0] - wp[0]) ** 2 + (c[1] - wp[1]) ** 2 + (c[2] - wp[2]) ** 2))
        if d < best_d:
            best_d = d
            best_suf = suf
    return best_suf


def _split_mesh_by_wheel_corners(
    pos: np.ndarray,
    nrm: np.ndarray,
    uv: np.ndarray,
    tan4: np.ndarray,
    idx: np.ndarray,
    wheel_positions: Dict[str, Tuple[float, float, float]],
    max_dist: float = 0.55,
) -> Dict[str, Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """Split a combined multi-corner caliper/disc mesh into per-corner ('LF','RF','LR','RR') submeshes."""
    tris = idx.reshape(-1, 3)
    if len(tris) == 0:
        return {}
    tri_c = pos[tris].mean(axis=1)  # (T, 3)
    corners = ["LF", "RF", "LR", "RR"]
    w_arr = np.array([wheel_positions[f"WHEEL_{s}"] for s in corners], dtype=np.float32)  # (4, 3)
    dists = np.linalg.norm(tri_c[:, None, :] - w_arr[None, :, :], axis=2)  # (T, 4)
    nearest_i = np.argmin(dists, axis=1)
    min_d = dists[np.arange(len(tris)), nearest_i]

    out: Dict[str, Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}
    for ci, suf in enumerate(corners):
        mask = (nearest_i == ci) & (min_d <= max_dist)
        if not np.any(mask):
            continue
        sub_t = tris[mask]
        uniq, inv = np.unique(sub_t.reshape(-1), return_inverse=True)
        out[suf] = (pos[uniq], nrm[uniq], uv[uniq], tan4[uniq], inv.astype(np.uint32))
    return out


def _classify_node_part(
    mesh: Ac1Mesh,
    mat_category: str,
    matched_needle_bones: Optional[Dict[str, str]] = None,
    blur_node_names: Optional[Set[str]] = None,
    popup_bone_map: Optional[Dict[str, str]] = None,
) -> Tuple[str, str]:
    """Return (target_mesh_group, bone_name) for an AC1 mesh node.

    target_mesh_group is one of: 'skip', 'exterior', 'interior', 'rim_lf', 'rim_rf', 'rim_lr', 'rim_rr'
    NOTE: Official AC EVO CarRenderer drives:
      - WHEEL_* & DISC_* together (steering + suspension heave + wheel spin)
      - TYRE_*  & SUSP_* together (steering + suspension heave, NO spin -> brake calipers & uprights!)
      - HUB_*   only as non-steering suspension upright base
    """
    tokens = _ancestor_tokens(mesh.node_path)

    # Always skip driver/crew/blur/hidden/collider/damage-glass helpers (NOTE: ARROW_* analog needles are preserved!)
    if not mesh.visible or not mesh.renderable or len(mesh.indices) < 3 or len(mesh.positions) < 3:
        return ("skip", "")
    if mat_category == "skip_damage":
        return ("skip", "")
    if blur_node_names and any(t in blur_node_names for t in tokens):
        return ("skip", "")
    for bad in ("DRIVER:", "AC_CREW", "CREW_", "COCKPIT_LR", "RIM_BLUR", "TYRE_BLUR", "TIRE_BLUR", "WHEEL_BLUR", "BLUR_LF", "BLUR_RF", "BLUR_LR", "BLUR_RR", "BLURRED", "COLLIDER"):
        if any(bad in t for t in tokens):
            return ("skip", "")

    # Check matched analog gauge needle bones first (can be parent group like INT_Needle or ARROW_RPM!)
    if matched_needle_bones:
        for t in reversed(tokens):
            if t in matched_needle_bones:
                return ("interior", matched_needle_bones[t])

    # Check pop-up headlight animated bones (deepest ancestor wins for nested chains like HEADLIGHT_L -> HEADLIGHT_L1)
    if popup_bone_map:
        for t in reversed(tokens):
            if t in popup_bone_map:
                return ("exterior", popup_bone_map[t])

    leaf_up = tokens[-1] if tokens else ""
    is_disc_mesh = (
        mat_category == "disc"
        or any(k in leaf_up for k in ("BRAKEDISC", "BRAKE_DISC", "BRAKE_DISK", "DISK_MESH", "ROTOR"))
        or leaf_up.startswith("DISK_")
        or leaf_up.endswith("_DISK")
        or _match_corner_token(tokens, ("DISC", "DISK", "ROTOR", "BRAKEDISC", "BRAKE_DISC", "BRAKE_DISK")) is not None
    )
    is_caliper_mesh = (
        mat_category == "caliper"
        or any(k in leaf_up for k in ("CALIPER", "BREMBO", "BRAKE_PAD", "BRAKEPAD"))
    )

    # Brake discs (even when AC1 parented them inside WHEEL_LF like Ferrari 499P / Pagani rear) -> exterior DISC_*
    if is_disc_mesh and not is_caliper_mesh:
        suf = _match_corner_token(tokens, ("DISC", "DISK", "ROTOR", "WHEEL", "HUB", "SUSP"))
        if suf:
            return ("exterior", f"DISC_{suf}")
        return ("exterior", "DISC_AUTO")

    # Brake calipers / pads (even if accidentally placed under WHEEL_*) -> exterior SUSP_* (steers without spinning!)
    if is_caliper_mesh:
        suf = _match_corner_token(tokens, ("CALIPER", "SUSP", "HUB", "WHEEL"))
        if suf:
            return ("exterior", f"SUSP_{suf}")
        return ("exterior", "SUSP_AUTO")

    # Check wheel groups (rim + tyre)!
    wheel_suf = _match_corner_token(tokens, ("WHEEL", "RIM"))
    if wheel_suf:
        return (f"rim_{wheel_suf.lower()}", f"WHEEL_{wheel_suf}")

    # Check steering wheel -> interior STEER_BASE
    if any(t in ("STEER_HR", "STEER_LR", "STEERING_WHEEL", "STEER_BASE") or t.startswith("STEER_HR") for t in tokens):
        return ("interior", "STEER_BASE")

    # Check interior cockpit
    if any(t in ("COCKPIT_HR", "INT_BASE", "INTERIOR") or t.startswith("COCKPIT_HR") for t in tokens):
        return ("interior", "COCKPIT_HR")

    # Check hubs / suspension knuckles -> exterior SUSP_* (official AC EVO steering caliper/knuckle bone!)
    susp_suf = _match_corner_token(tokens, ("SUSP", "CALIPER", "HUB", "KNUCKLE", "UPRIGHT"))
    if susp_suf:
        return ("exterior", f"SUSP_{susp_suf}")

    # Interior-categorized materials outside COCKPIT_HR stay in exterior CAR_BODY so they are visible from outside too
    return ("exterior", "CAR_BODY")


class _LodAccumulator:
    """Accumulates submeshes grouped by (batch_name, material_path) into one MeshLodData."""

    def __init__(self, bones: List[Tuple[str, str, np.ndarray]]):
        self.bones = bones
        self.bone_to_idx = {name: i for i, (name, _, _) in enumerate(bones)}
        # (batch_name, mat_path) -> list of (pos, nrm, uv, tan4, idx, bone_idx)
        self.groups: Dict[Tuple[str, str], List[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]]] = {}

    def add(
        self,
        batch_name: str,
        mat_path: str,
        pos: np.ndarray,
        nrm: np.ndarray,
        uv: np.ndarray,
        tan4: np.ndarray,
        idx: np.ndarray,
        bone_name: str = "",
    ) -> None:
        if len(pos) == 0 or len(idx) < 3:
            return
        bidx = self.bone_to_idx.get(bone_name, 0) if self.bones else -1
        self.groups.setdefault((batch_name, mat_path), []).append((pos, nrm, uv, tan4, idx, bidx))

    @property
    def is_empty(self) -> bool:
        return len(self.groups) == 0

    def build_lod_msg(self, lod_msg, lod_in: float = 0.0, cast_shadows: bool = True) -> Tuple[int, int, np.ndarray, np.ndarray]:
        lod_msg.castShadows = cast_shadows
        lod_msg.lodIn = float(lod_in)
        lod_msg.layer = 0

        for bname, bparent, bmat in self.bones:
            b = lod_msg.bones.add()
            b.name = bname
            b.parent = bparent
            _set_matrix_data(b.transform, bmat)

        all_pos: List[np.ndarray] = []
        all_nrm: List[np.ndarray] = []
        all_uv: List[np.ndarray] = []
        all_tan: List[np.ndarray] = []
        all_idx: List[np.ndarray] = []
        all_bidx: List[np.ndarray] = []
        all_bwgt: List[np.ndarray] = []

        v_offset = 0
        i_offset = 0

        # Stable batch order: opaque first, glass/lights after
        for (batch_name, mat_path), chunks in sorted(self.groups.items(), key=lambda kv: kv[0][0]):
            batch_start = i_offset
            batch_idx_count = 0
            for pos, nrm, uv, tan4, idx, bidx in chunks:
                n = len(pos)
                all_pos.append(pos)
                all_nrm.append(nrm)
                all_uv.append(uv)
                all_tan.append(tan4)
                all_idx.append(idx + np.uint32(v_offset))
                if self.bones:
                    bi = np.zeros((n, 4), dtype=np.float32)
                    bw = np.zeros((n, 4), dtype=np.float32)
                    bi[:, 0] = float(max(0, bidx))
                    bw[:, 0] = 1.0
                    all_bidx.append(bi)
                    all_bwgt.append(bw)
                v_offset += n
                batch_idx_count += len(idx)
                i_offset += len(idx)

            bt = lod_msg.batches.add()
            bt.name = batch_name
            bt.startIndex = batch_start
            bt.indexCount = batch_idx_count
            bt.material = mat_path
            bt.lodLevel = 0

        cat_pos = np.concatenate(all_pos, axis=0)
        cat_nrm = np.concatenate(all_nrm, axis=0)
        cat_uv = np.concatenate(all_uv, axis=0)
        cat_tan = np.concatenate(all_tan, axis=0)
        cat_idx = np.concatenate(all_idx, axis=0)
        cat_col = np.zeros((len(cat_pos), 4), dtype=np.float32)

        lod_msg.positions.extend(cat_pos.reshape(-1).tolist())
        lod_msg.normals.extend(cat_nrm.reshape(-1).tolist())
        lod_msg.texcoords.extend(cat_uv.reshape(-1).tolist())
        lod_msg.texcoords1.extend(cat_uv.reshape(-1).tolist())
        lod_msg.tangents.extend(cat_tan.reshape(-1).tolist())
        lod_msg.colors.extend(cat_col.reshape(-1).tolist())
        lod_msg.indices.extend(cat_idx.tolist())
        if self.bones and all_bidx:
            lod_msg.boneIndices.extend(np.concatenate(all_bidx, axis=0).reshape(-1).tolist())
            lod_msg.boneWeights.extend(np.concatenate(all_bwgt, axis=0).reshape(-1).tolist())

        bmin = cat_pos.min(axis=0)
        bmax = cat_pos.max(axis=0)
        lod_msg.boundsMin.x, lod_msg.boundsMin.y, lod_msg.boundsMin.z = float(bmin[0]), float(bmin[1]), float(bmin[2])
        lod_msg.boundsMax.x, lod_msg.boundsMax.y, lod_msg.boundsMax.z = float(bmax[0]), float(bmax[1]), float(bmax[2])
        return len(cat_pos), len(cat_idx) // 3, bmin, bmax


def _finalize_mesh_data(
    lods_data: List[Tuple[float, _LodAccumulator]],
    is_collider: bool = False,
    *,
    use_full_precision_uvs: bool = False,
    lod_out: Optional[float] = 1000.0,
    is_ground: bool = False,
) -> Tuple[bytes, int, int, Tuple[float, float, float], Tuple[float, float, float]]:
    MeshData = get_message_class("MeshData")
    md = MeshData()
    md.type = 0
    md.isVisible = True
    md.isRenderable = True
    if lod_out is not None and lod_out > 0.0:
        md.lodOut = float(lod_out)
    if use_full_precision_uvs and "useFullPrecisionUvs" in md.DESCRIPTOR.fields_by_name:
        md.useFullPrecisionUvs = True
    if is_ground and "irradianceVolumeGroundLevel" in md.DESCRIPTOR.fields_by_name:
        md.irradianceVolumeGroundLevel = True

    total_v0 = 0
    total_t0 = 0
    gmin = np.array([1e9, 1e9, 1e9], dtype=np.float32)
    gmax = np.array([-1e9, -1e9, -1e9], dtype=np.float32)

    last_lod_in = -1.0
    for idx_lod, (lod_in, acc) in enumerate(lods_data):
        if acc.is_empty:
            continue
        # Enforce strictly increasing lodIn so a secondary LOD never shadows LOD0 at distance 0
        if last_lod_in >= 0.0 and lod_in <= last_lod_in + 0.5:
            continue
        last_lod_in = float(lod_in)
        lod_msg = md.lods.add()
        nv, nt, bmin, bmax = acc.build_lod_msg(lod_msg, lod_in=lod_in, cast_shadows=not is_collider)
        if idx_lod == 0:
            total_v0, total_t0 = nv, nt
        gmin = np.minimum(gmin, bmin)
        gmax = np.maximum(gmax, bmax)

    if gmin[0] > 1e8:
        gmin = np.array([-0.5, 0.0, -1.0], dtype=np.float32)
        gmax = np.array([0.5, 1.0, 1.0], dtype=np.float32)
    md.boundsMin.x, md.boundsMin.y, md.boundsMin.z = float(gmin[0]), float(gmin[1]), float(gmin[2])
    md.boundsMax.x, md.boundsMax.y, md.boundsMax.z = float(gmax[0]), float(gmax[1]), float(gmax[2])
    return (
        md.SerializeToString(),
        total_v0,
        total_t0,
        (float(gmin[0]), float(gmin[1]), float(gmin[2])),
        (float(gmax[0]), float(gmax[1]), float(gmax[2])),
    )


def _ensure_rim_canonical_batch(acc: _LodAccumulator) -> None:
    """Ensure static rim LOD has a canonical 'EXT_RIM' batch (renaming the largest batch if absent)."""
    if any(bname == "EXT_RIM" for (bname, _) in acc.groups.keys()):
        return
    if not acc.groups:
        return
    largest_key = max(
        acc.groups.keys(),
        key=lambda k: sum(len(chunk[4]) for chunk in acc.groups[k]),
    )
    chunks = acc.groups.pop(largest_key)
    acc.groups[("EXT_RIM", largest_key[1])] = chunks


def _build_blur_rim_mesh(
    static_lods: List[Tuple[float, _LodAccumulator]],
    fallback_mat_path: str,
) -> bytes:
    """Build companion AC EVO blur-rim mesh with BOTH required cache batches (EXT_RIM_BLUR_STATIC & EXT_RIM_BLUR).

    CRITICAL: Static rim materials converted from AC1 use UberVehicleMaterial (non-velocity-fading),
    so copying static rim/tyre triangles into EXT_RIM_BLUR_STATIC caused BOTH rim_fl and rim_fl_blur
    to draw 100% opaque simultaneously (double-wheel ghosting / "重影" & chrome-shaded tyre overlay).
    Emitting zero-area degenerate triangles satisfies AC EVO 0.10.0 CarRenderer's non-NULL batch cache
    requirement while letting rim_lf..rr.mesh spin cleanly at all speeds with zero ghosting!
    """
    blur_lods: List[Tuple[float, _LodAccumulator]] = []
    deg_pos = np.zeros((3, 3), dtype=np.float32)
    deg_nrm = np.tile(np.array([1.0, 0.0, 0.0], dtype=np.float32), (3, 1))
    deg_uv = np.zeros((3, 2), dtype=np.float32)
    deg_tan = np.tile(np.array([0.0, 1.0, 0.0, -1.0], dtype=np.float32), (3, 1))
    deg_idx = np.array([0, 1, 2], dtype=np.uint32)

    for lod_in, src_acc in static_lods:
        if src_acc.is_empty:
            continue
        b_acc = _LodAccumulator(bones=[])
        primary_mat = fallback_mat_path
        for (bname, mat_path) in src_acc.groups.keys():
            if bname == "EXT_RIM":
                primary_mat = mat_path
                break
        b_acc.add("EXT_RIM_BLUR_STATIC", primary_mat, deg_pos, deg_nrm, deg_uv, deg_tan, deg_idx)
        b_acc.add("EXT_RIM_BLUR", primary_mat, deg_pos, deg_nrm, deg_uv, deg_tan, deg_idx)
        blur_lods.append((lod_in, b_acc))

    raw, *_ = _finalize_mesh_data(blur_lods)
    return raw


def _build_dummy_tyre_mesh() -> bytes:
    """Build an invisible zero-area degenerate MeshData with an 'EXT_TYRE' batch.

    AC EVO 0.10.0 CarRenderer requires base_meshes.tyre_fl..rr to resolve a valid EXT_TYRE cache
    even when AC1's welded rim+tyre geometry is kept inside rim_lf..rr.mesh.
    """
    deg_pos = np.zeros((3, 3), dtype=np.float32)
    deg_nrm = np.tile(np.array([1.0, 0.0, 0.0], dtype=np.float32), (3, 1))
    deg_uv = np.zeros((3, 2), dtype=np.float32)
    deg_tan = np.tile(np.array([0.0, 1.0, 0.0, -1.0], dtype=np.float32), (3, 1))
    deg_idx = np.array([0, 1, 2], dtype=np.uint32)
    acc = _LodAccumulator(bones=[])
    acc.add(
        "EXT_TYRE",
        r"content\cars\common_assets\parts\tyres\materials\EXT_TYRE.material",
        deg_pos,
        deg_nrm,
        deg_uv,
        deg_tan,
        deg_idx,
    )
    raw, *_ = _finalize_mesh_data([(0.0, acc)], is_collider=True)
    return raw


def _ensure_exterior_disc_batch(
    acc: _LodAccumulator,
    disc_mat_path: str,
    wheel_lf_pos: Tuple[float, float, float],
) -> None:
    """Guarantee exterior LOD has an 'EXT_DISC' batch required by AC EVO CarRenderer."""
    if any(bname == "EXT_DISC" for (bname, _) in acc.groups.keys()):
        return
    cx, cy, cz = wheel_lf_pos
    deg_pos = np.array([[cx, cy, cz], [cx, cy, cz], [cx, cy, cz]], dtype=np.float32)
    deg_nrm = np.tile(np.array([1.0, 0.0, 0.0], dtype=np.float32), (3, 1))
    deg_uv = np.zeros((3, 2), dtype=np.float32)
    deg_tan = np.tile(np.array([0.0, 1.0, 0.0, -1.0], dtype=np.float32), (3, 1))
    deg_idx = np.array([0, 1, 2], dtype=np.uint32)
    acc.add("EXT_DISC", disc_mat_path, deg_pos, deg_nrm, deg_uv, deg_tan, deg_idx, bone_name="DISC_LF")


def _make_box_collider(bmin: Tuple[float, float, float], bmax: Tuple[float, float, float]) -> bytes:
    """Generate a clean 8-vertex, 12-triangle box collider MeshData when collider.kn5 is absent."""
    x0, y0, z0 = bmin
    x1, y1, z1 = bmax
    # Slightly inset collider to avoid snagging curbs
    y0 = max(y0, 0.14)
    pos = np.array(
        [
            [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
            [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
        ],
        dtype=np.float32,
    )
    tris = np.array(
        [
            0, 2, 1, 0, 3, 2,  # back (-Z)
            4, 5, 6, 4, 6, 7,  # front (+Z)
            0, 4, 7, 0, 7, 3,  # right (-X)
            1, 2, 6, 1, 6, 5,  # left (+X)
            3, 7, 6, 3, 6, 2,  # top (+Y)
            0, 1, 5, 0, 5, 4,  # bottom (-Y)
        ],
        dtype=np.uint32,
    )
    nrm = np.zeros_like(pos)
    nrm[:, 1] = 1.0
    uv = np.zeros((8, 2), dtype=np.float32)
    tan4 = np.tile(np.array([1.0, 0.0, 0.0, -1.0], dtype=np.float32), (8, 1))
    acc = _LodAccumulator(bones=[])
    acc.add("COLLIDER", "editor/default.material", pos, nrm, uv, tan4, tris)
    raw, *_ = _finalize_mesh_data([(0.0, acc)], is_collider=True)
    return raw


def _is_ac1_tyre_submesh(km: Ac1Mesh, mat_cat: str) -> bool:
    return (mat_cat == "tyre") or any(k in km.name.lower() for k in ("tyre", "tire", "tread", "sidewall"))


def inspect_ac1_wheel_dimensions(
    kn5: Ac1Kn5,
    mat_set: ConvertedMaterialSet,
    blur_node_names: Optional[Set[str]] = None,
) -> Dict[str, Optional[float]]:
    """Measure AC1 LOD0 front & rear 3D rim vs tyre dimensions (aligned & centered at each WHEEL_* hub).

    Used before mesh finalization so 'auto' tyre mode only swaps in an official EVO tyre .mesh
    when the EVO tyre cleanly wraps the AC1 rim in both width (including lateral offset) and diameter.
    """
    default_wheels = {
        "WHEEL_LF": (0.76, 0.32, 1.32),
        "WHEEL_RF": (-0.76, 0.32, 1.32),
        "WHEEL_LR": (0.76, 0.32, -1.32),
        "WHEEL_RR": (-0.76, 0.32, -1.32),
    }
    invs: Dict[str, np.ndarray] = {}
    for wname, fb in default_wheels.items():
        wm = _find_node_world_matrix(kn5, (wname, wname.replace("WHEEL_", "HUB_")))
        if wm is not None:
            invs[wname] = _make_wheel_align_inv(wm)
        else:
            invs[wname] = _translation_matrix(tuple(-c for c in fb))

    blur_up = {b.upper() for b in (blur_node_names or set())}
    accum: Dict[str, List[np.ndarray]] = {
        "front_rim": [], "front_tyre": [],
        "rear_rim": [], "rear_tyre": [],
    }
    for km in kn5.meshes:
        m_info = mat_set.mat_map.get(km.material_id, ("DEFAULT", mat_set.primary_skin_mat_path, "generic"))
        grp, _ = _classify_node_part(km, m_info[2], None, blur_up)
        if grp not in ("rim_lf", "rim_lr"):
            continue
        wkey = "WHEEL_LF" if grp == "rim_lf" else "WHEEL_LR"
        pos, *_ = _transform_mesh_to_space(km, invs[wkey])
        if len(pos) < 3:
            continue
        axle = "front" if grp == "rim_lf" else "rear"
        kind = "tyre" if _is_ac1_tyre_submesh(km, m_info[2]) else "rim"
        accum[f"{axle}_{kind}"].append(pos)

    def _stats(chunks: List[np.ndarray]) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        if not chunks:
            return None, None, None
        pts = np.concatenate(chunks, axis=0)
        bmin = pts.min(axis=0)
        bmax = pts.max(axis=0)
        width = float(bmax[0] - bmin[0])
        # Effective symmetric width required to enclose an off-center rim lip without protrusion
        sym_w = float(max(abs(bmin[0]), abs(bmax[0])) * 2.0)
        diam = float(max(bmax[1] - bmin[1], bmax[2] - bmin[2]))
        return width, sym_w, diam

    fr_w, fr_sym_w, fr_d = _stats(accum["front_rim"])
    ft_w, _, ft_d = _stats(accum["front_tyre"])
    rr_w, rr_sym_w, rr_d = _stats(accum["rear_rim"])
    rt_w, _, rt_d = _stats(accum["rear_tyre"])

    return {
        "has_separable_tyres": bool(accum["front_rim"] and accum["front_tyre"]),
        "front_rim_w": fr_w,
        "front_rim_sym_w": fr_sym_w,
        "front_rim_d": fr_d,
        "front_tyre_w": ft_w,
        "front_tyre_d": ft_d,
        "rear_rim_w": rr_w,
        "rear_rim_sym_w": rr_sym_w,
        "rear_rim_d": rr_d,
        "rear_tyre_w": rt_w,
        "rear_tyre_d": rt_d,
    }


def _clamp_kingpin_axis(
    raw_axis: np.ndarray,
    side_sign: float,
    max_caster_deg: float = 18.0,
    min_caster_deg: float = -2.0,
    max_kpi_deg: float = 14.0,
    min_kpi_deg: float = -2.0,
) -> Tuple[float, float, float]:
    """Clamp a 3D kingpin axis vector to physically valid automotive Caster & KPI bounds."""
    v = np.asarray(raw_axis, dtype=np.float64)
    if v[1] < 0.0:
        v = -v
    if v[1] < 1e-4:
        return (0.0, 1.0, 0.0)
    # Positive caster = top tilts rearward (-Z); positive KPI = top tilts inboard (-side_sign * X)
    caster = math.degrees(math.atan2(-v[2], v[1]))
    kpi = math.degrees(math.atan2(-v[0] * side_sign, v[1]))
    caster = max(min_caster_deg, min(max_caster_deg, caster))
    kpi = max(min_kpi_deg, min(max_kpi_deg, kpi))
    ax = -side_sign * math.tan(math.radians(kpi))
    ay = 1.0
    az = -math.tan(math.radians(caster))
    n = math.sqrt(ax * ax + ay * ay + az * az)
    return (ax / n, ay / n, az / n)


def _is_explicit_steer_rod_tokens(tokens: List[str]) -> Optional[str]:
    """Detect explicit AC1 steering tie-rod node names (e.g. SteerArm_L, LEFTSTEERARM, SUSP_STEER_LF, HUB_LF/armL)."""
    if any(t in ("STEER_HR", "STEER_LR", "STEERING_WHEEL", "STEER_BASE") or t.startswith("STEER_HR") for t in tokens):
        return None
    if any(t == "ARML" for t in tokens) and any("LF" in t for t in tokens):
        return "LF"
    if any(t == "ARMR" for t in tokens) and any("RF" in t for t in tokens):
        return "RF"
    joined = "/".join(tokens)
    if not any(k in joined for k in ("STEERARM", "STEER_ARM", "ARM_STEER", "SUSP_STEER", "STEER_L", "STEER_R", "FRONT_STEER", "TRACKROD", "TIEROD")):
        return None
    if any(k in joined for k in ("_LF", "LEFT", "STEERARM_L", "STEER_ARM_L", "ARM_STEER_L", "STEER_L")):
        return "LF"
    if any(k in joined for k in ("_RF", "RIGHT", "STEERARM_R", "STEER_ARM_R", "ARM_STEER_R", "STEER_R")):
        return "RF"
    return "AUTO"


def analyze_front_suspension_rig(
    kn5: Ac1Kn5,
    wheel_positions: Dict[str, Tuple[float, float, float]],
    susp_ini: Optional[Dict[str, Dict[str, str]]] = None,
) -> FrontSuspensionRig:
    """Analyze AC1 KN5 & physics into a complete 3D front suspension rig:
      - True 3D inclined kingpin axis (`kingpin_pos` + `kingpin_axis` with real Caster & KPI)
      - Articulated steering tie-rods (`SUSP_STEER_LF/RF`, rack-and-pinion solver)
      - Articulated pushrods / pull-rods (`SUSP_PUSHROD_LF/RF`, chassis-rocker solver)

    Priority for kingpin geometry:
      0. Explicit AC1 author `HUB_LF`/`HUB_RF` when already placed inboard of `WHEEL_LF`/`WHEEL_RF` (e.g. 312T, GT40)
      1. 3D exposed upper & lower A-arm outer balljoints (strictly excluding track rods & pushrods/pull-rods!)
      2. AC1 `suspensions.ini [FRONT]` `WBTYRE_BOTTOM` -> `WBTYRE_TOP` kingpin line
      3. Realistic road/GT fallback (`0.065 m` inboard, vertical axis)
    """
    rig = FrontSuspensionRig()
    wlf = wheel_positions.get("WHEEL_LF", (0.76, 0.32, 1.32))
    wrf = wheel_positions.get("WHEEL_RF", (-0.76, 0.32, 1.32))

    # Collect explicit DIR_* LookAt target nodes from KN5 (e.g. DIR_SteerArm_L, DIR_LEFTSTEERARM)
    dir_nodes: Dict[str, Tuple[float, float, float]] = {}
    for nd in kn5.nodes:
        nu = nd.name.upper()
        if nu.startswith("DIR_") or nu.endswith("_DIR"):
            t = nd.world_matrix[3, :3]
            if np.all(np.isfinite(t)) and float(np.linalg.norm(t)) > 0.05:
                dir_nodes[nu] = (float(t[0]), float(t[1]), float(t[2]))

    # 0. Check if AC1 KN5 author explicitly positioned HUB_LF/HUB_RF inboard of WHEEL_LF/WHEEL_RF
    explicit_hubs: Dict[str, Tuple[float, float, float]] = {}
    for suf, wpos in (("LF", wlf), ("RF", wrf)):
        hm = _find_node_world_matrix(kn5, (f"HUB_{suf}",))
        if hm is not None:
            hp = hm[3, :3]
            dx_in = abs(float(wpos[0])) - abs(float(hp[0]))
            if 0.025 <= dx_in <= 0.24 and abs(float(hp[2]) - float(wpos[2])) <= 0.12:
                explicit_hubs[suf] = (float(hp[0]), float(wpos[1]), float(hp[2]))

    # 1. Scan KN5 front suspension meshes: separate explicit tie-rods, A-arms, track rods, and pushrods/pull-rods!
    exact_skip = {
        "HUB_LF", "HUB_RF", "HUB_LR", "HUB_RR",
        "SUSP_LF", "SUSP_RF", "SUSP_LF_MESH", "SUSP_RF_MESH",
    }
    sub_skip = (
        "COCKPIT", "DRIVER", "WHEEL_", "RIM_", "TYRE", "TIRE", "DISC_",
        "COLLIDER", "BLUR", "STICKER", "DECAL", "CABLE", "FILO",
        "WING", "MIRROR", "FENDER", "CHASSIS", "NOSE", "FLOOR", "DIFFUSER",
    )

    # Explicit steering tie-rod meshes grouped by side (keeps SUB0 shaft + SUB1 rod-end together!)
    explicit_steer_pts: Dict[str, List[np.ndarray]] = {"LF": [], "RF": []}
    explicit_steer_paths: Dict[str, List[str]] = {"LF": [], "RF": []}
    explicit_steer_dir: Dict[str, Optional[Tuple[float, float, float]]] = {"LF": None, "RF": None}

    # Candidate front suspension components per side: (mesh_path, comp_idx, is_lower_mesh, x_max, p_in, p_out, z_span, dy)
    side_comps: Dict[str, List[Tuple[str, int, bool, float, np.ndarray, np.ndarray, float, float]]] = {"LF": [], "RF": []}

    for m in kn5.meshes:
        if not m.visible or not m.renderable or len(m.positions) < 3 or len(m.indices) < 3:
            continue
        toks = [t.upper() for t in m.node_path.split("/") if t]
        if any(sk in t for t in toks for sk in sub_skip):
            continue
        if not np.all(np.isfinite(m.world_matrix)) or not np.all(np.isfinite(m.positions)):
            continue
        pts = m.positions @ m.world_matrix[:3, :3] + m.world_matrix[3, :3]
        if not np.all(np.isfinite(pts)):
            continue

        # A. Explicit steering tie-rod node subtree (e.g. Ferrari 312T SteerArm_L SUB0+SUB1, GT40 LEFTSTEERARM, F40 g_Susp_Steer_LF1)
        # Always determine LF (+X) vs RF (-X) spatially from actual 3D vertex centroid to guard against artist copy-pasted names like SUSP_RF/g_Susp_Steer_LF1!
        st_side = _is_explicit_steer_rod_tokens(toks)
        if st_side is not None:
            cx = float(pts[:, 0].mean())
            st_side = "LF" if cx >= 0.0 else "RF"
            wpos = wlf if st_side == "LF" else wrf
            if abs(float(pts[:, 2].mean()) - float(wpos[2])) < 0.50:
                explicit_steer_pts[st_side].append(pts)
                explicit_steer_paths[st_side].append(m.node_path)
                # Look for matching DIR_<node> target
                if explicit_steer_dir[st_side] is None:
                    for tk in toks:
                        for cand in (f"DIR_{tk}", f"{tk}_DIR"):
                            if cand in dir_nodes:
                                explicit_steer_dir[st_side] = dir_nodes[cand]
                                break
                        if explicit_steer_dir[st_side] is not None:
                            break
                continue

        if any(t in exact_skip for t in toks) or any("STEER" in t for t in toks):
            continue

        # Quick spatial filter before splitting connected components
        front_z = 0.5 * (float(wlf[2]) + float(wrf[2]))
        front_y = 0.5 * (float(wlf[1]) + float(wrf[1]))
        if float(pts[:, 2].max()) < front_z - 0.72 or float(pts[:, 2].min()) > front_z + 0.36:
            continue
        if float(pts[:, 2].max() - pts[:, 2].min()) >= 0.95:
            continue
        if float(pts[:, 1].max() - pts[:, 1].min()) >= 0.55:
            continue
        if float(pts[:, 1].min()) < front_y - 0.34 or float(pts[:, 1].max()) > front_y + 0.40:
            continue

        is_lower_mesh = any(k in t for t in toks for k in ("DOWN", "LOW", "BOT", "SOTTO")) and not any(
            k in t for t in toks for k in ("UP", "TOP", "SOPRA")
        )
        dummy_n = np.zeros_like(pts)
        dummy_u = np.zeros((len(pts), 2), dtype=np.float32)
        dummy_t = np.zeros((len(pts), 4), dtype=np.float32)
        comps = _split_strict_mesh_components(pts, dummy_n, dummy_u, dummy_t, m.indices.astype(np.uint32))

        for ci, (cpts, *_rest) in enumerate(comps):
            if len(cpts) < 6:
                continue
            for suf, wpos, sign in (("LF", wlf, 1.0), ("RF", wrf, -1.0)):
                wx, wy, wz = float(wpos[0]), float(wpos[1]), float(wpos[2])
                ax = abs(wx)
                if ax < 0.45:
                    continue
                mask = (cpts[:, 0] * sign) > 0.05
                if int(np.count_nonzero(mask)) < 6:
                    continue
                ps = cpts[mask]
                x_abs = ps[:, 0] * sign
                x_min = float(x_abs.min())
                x_max = float(x_abs.max())
                z_min, z_max = float(ps[:, 2].min()), float(ps[:, 2].max())
                y_min, y_max = float(ps[:, 1].min()), float(ps[:, 1].max())
                if (
                    x_min < 0.36
                    and (0.42 <= x_max <= ax - 0.04)
                    and (x_max - x_min) >= 0.22
                    and z_min >= wz - 0.68
                    and z_max <= wz + 0.32
                    and y_min >= wy - 0.30
                    and y_max <= wy + 0.36
                    and (z_max - z_min) < 0.85
                    and (y_max - y_min) < 0.45
                ):
                    tip = ps[x_abs >= x_max - 0.025]
                    inb = ps[x_abs <= x_min + 0.045]
                    if len(tip) >= 2 and len(inb) >= 2:
                        p_out = tip.mean(axis=0).astype(np.float64)
                        p_in = inb.mean(axis=0).astype(np.float64)
                        z_span = z_max - z_min
                        dy = float(p_out[1] - p_in[1])
                        side_comps[suf].append((m.node_path, ci, is_lower_mesh, x_max, p_in, p_out, z_span, dy))

    # Register explicit AC1 steering tie-rods (Ferrari 312T SteerArm_L, GT40 LEFTSTEERARM, etc.)
    for suf, sign in (("LF", 1.0), ("RF", -1.0)):
        if not explicit_steer_pts[suf]:
            continue
        all_p = np.concatenate(explicit_steer_pts[suf], axis=0)
        x_abs = all_p[:, 0] * sign
        x_min, x_max = float(x_abs.min()), float(x_abs.max())
        if (x_max - x_min) >= 0.16:
            tip = all_p[x_abs >= x_max - 0.025]
            inb = all_p[x_abs <= x_min + 0.045]
            p_out = tuple(float(v) for v in tip.mean(axis=0))
            p_in = explicit_steer_dir[suf] or tuple(float(v) for v in inb.mean(axis=0))
            bname = f"SUSP_STEER_{suf}"
            rig.links[bname] = SuspensionLinkSpec(
                bone_name=bname,
                dir_bone_name=f"DIR_{bname}",
                side=suf,
                mode="rack",
                p_in=p_in,
                p_out=p_out,
            )
            for mp in explicit_steer_paths[suf]:
                rig.whole_mesh_link_map[mp] = bname

    # Classify multi-component suspension meshes per side into: A-arms, steering track rods, pushrods/pull-rods!
    detected_pos: Dict[str, Tuple[float, float, float]] = {}
    detected_axis: Dict[str, Tuple[float, float, float]] = {}
    side_wishbone_comps: Dict[str, List[Tuple[str, int, bool, float, np.ndarray, np.ndarray, float, float]]] = {"LF": [], "RF": []}

    for suf, wpos, sign in (("LF", wlf, 1.0), ("RF", wrf, -1.0)):
        wx, wy, wz = float(wpos[0]), float(wpos[1]), float(wpos[2])
        ax = abs(wx)
        comps = side_comps[suf]
        if not comps:
            continue

        # Identify wide lower A-arms first so we can cleanly separate lower steering track rods!
        wide_lower = [c for c in comps if c[2] and c[6] >= 0.22]
        wide_lower_z = float(np.mean([c[5][2] for c in wide_lower])) if wide_lower else None

        # Handle split-leg lower meshes with no single wide A-arm (e.g. Ferrari SF-24 lf_down_susp):
        # detect a slender forward/rearward steering track rod whose outer pin is >= 14 cm separated in Z
        # from all other horizontal lower arms and offset from wheel center Z.
        horiz_low = [c for c in comps if c[2] and abs(c[7]) < 0.08]
        split_lower_steer = None
        if wide_lower_z is None and len(horiz_low) >= 2 and f"SUSP_STEER_{suf}" not in rig.links:
            best_sep = 0.0
            for c in horiz_low:
                if c[6] >= 0.17 or abs(float(c[5][2]) - wz) < 0.07:
                    continue
                min_other = min(abs(float(c[5][2]) - float(o[5][2])) for o in horiz_low if o is not c)
                if min_other >= 0.14 and min_other > best_sep:
                    best_sep = min_other
                    split_lower_steer = c

        wishbone_arms: List[Tuple[float, np.ndarray]] = []
        steer_rod_cand = split_lower_steer
        pushrod_cand = None

        for comp in comps:
            mp, ci, is_low, x_max, p_in, p_out, z_span, dy = comp
            if comp is split_lower_steer:
                continue
            # Steep diagonal slender rod -> Pushrod / Pull-Rod (mode="rocker", z_span up to 0.25 catches Kick Sauber 0.20)
            if abs(dy) >= 0.09 and z_span < 0.25:
                if pushrod_cand is None or abs(dy) > abs(pushrod_cand[7]):
                    pushrod_cand = comp
                continue
            # Horizontal slender track rod inside a lower suspension mesh that already has a wide A-arm!
            # (z_span < 0.17 catches Alpine 0.14 & Haas 0.11 alongside Red Bull/Aston/Kick/RB)
            if (
                is_low
                and wide_lower_z is not None
                and z_span < 0.17
                and abs(dy) < 0.08
                and abs(float(p_out[2]) - wide_lower_z) >= 0.055
                and f"SUSP_STEER_{suf}" not in rig.links
            ):
                if steer_rod_cand is None or abs(float(p_out[2]) - wide_lower_z) > abs(float(steer_rod_cand[5][2]) - wide_lower_z):
                    steer_rod_cand = comp
                continue
            wishbone_arms.append((x_max, p_out))
            side_wishbone_comps[suf].append(comp)

        if steer_rod_cand is not None:
            mp, ci, _, _, p_in, p_out, _, _ = steer_rod_cand
            bname = f"SUSP_STEER_{suf}"
            rig.links[bname] = SuspensionLinkSpec(
                bone_name=bname,
                dir_bone_name=f"DIR_{bname}",
                side=suf,
                mode="rack",
                p_in=(float(p_in[0]), float(p_in[1]), float(p_in[2])),
                p_out=(float(p_out[0]), float(p_out[1]), float(p_out[2])),
            )
            rig.comp_mesh_link_map.setdefault(mp, {})[ci] = bname

        if pushrod_cand is not None:
            mp, ci, _, _, p_in, p_out, _, _ = pushrod_cand
            bname = f"SUSP_PUSHROD_{suf}"
            rig.links[bname] = SuspensionLinkSpec(
                bone_name=bname,
                dir_bone_name=f"DIR_{bname}",
                side=suf,
                mode="rocker",
                p_in=(float(p_in[0]), float(p_in[1]), float(p_in[2])),
                p_out=(float(p_out[0]), float(p_out[1]), float(p_out[2])),
            )
            rig.comp_mesh_link_map.setdefault(mp, {})[ci] = bname

        # Compute exact 3D kingpin point & axis from outer-reaching wishbone balljoints ONLY!
        if wishbone_arms:
            max_reach = max(a[0] for a in wishbone_arms)
            top_arms = [a for a in wishbone_arms if a[0] >= max_reach - 0.04]
            if top_arms:
                hi_y = max(float(a[1][1]) for a in top_arms)
                lo_y = min(float(a[1][1]) for a in top_arms)
                if (hi_y - lo_y) >= 0.06:
                    mid_y = 0.5 * (hi_y + lo_y)
                    up_pts = np.array([a[1] for a in top_arms if float(a[1][1]) >= mid_y], dtype=np.float64)
                    lo_pts = np.array([a[1] for a in top_arms if float(a[1][1]) < mid_y], dtype=np.float64)
                    p_up = up_pts.mean(axis=0)
                    p_lo = lo_pts.mean(axis=0)
                    # Evaluate 3D kingpin line at y = wheel_y so P_lo & P_up both stay 0.0mm fixed!
                    t_y = max(-0.25, min(1.25, (wy - float(p_lo[1])) / max(float(p_up[1] - p_lo[1]), 1e-4)))
                    p_kp = p_lo + t_y * (p_up - p_lo)
                    kp_x_abs = float(p_kp[0] * sign)
                    kp_z = float(p_kp[2])
                    kp_ax = _clamp_kingpin_axis(p_up - p_lo, sign)
                else:
                    mean_p = np.mean([a[1] for a in top_arms], axis=0)
                    kp_x_abs = float(mean_p[0] * sign)
                    kp_z = float(mean_p[2])
                    kp_ax = (0.0, 1.0, 0.0)

                dx = ax - kp_x_abs
                dz = kp_z - wz
                if 0.04 <= dx <= 0.24:
                    dz = max(-0.10, min(0.08, dz))
                    detected_pos[suf] = (sign * (ax - dx), wy, wz + dz)
                    detected_axis[suf] = kp_ax

    # Priority 0 overrides position if author explicitly placed HUB_LF/HUB_RF inboard of WHEEL_LF/WHEEL_RF
    for suf in ("LF", "RF"):
        if suf in explicit_hubs:
            detected_pos[suf] = explicit_hubs[suf]
            detected_axis.setdefault(suf, (0.0, 1.0, 0.0))

    # Bind exposed upper & lower front wishbone A-arms to official AC EVO LookAt bones
    # (SUSP_ARM_UP_LF/RF + DIR_SUSP_ARM_UP_* & SUSP_ARM_LOW_LF/RF + DIR_SUSP_ARM_LOW_*) so
    # wishbones pivot smoothly with vertical suspension heave in-game while staying 0.0mm fixed on pure steering!
    for suf in ("LF", "RF"):
        wb_comps = side_wishbone_comps[suf]
        if suf not in detected_pos or len(wb_comps) < 2:
            continue
        max_r = max(c[3] for c in wb_comps)
        outer_wb = [c for c in wb_comps if c[3] >= max_r - 0.06]
        if len(outer_wb) < 2:
            continue
        ys = [float(c[5][1]) for c in outer_wb]
        if (max(ys) - min(ys)) < 0.06:
            continue
        mid_y = 0.5 * (max(ys) + min(ys))
        up_list = [c for c in outer_wb if float(c[5][1]) >= mid_y]
        lo_list = [c for c in outer_wb if float(c[5][1]) < mid_y]
        kp_p = np.array(detected_pos[suf], dtype=np.float64)
        kp_a = np.array(detected_axis.get(suf, (0.0, 1.0, 0.0)), dtype=np.float64)
        for tag, mode_str, clist in (("UP", "arm_up", up_list), ("LOW", "arm_low", lo_list)):
            if not clist:
                continue
            p_in_m = np.mean([c[4] for c in clist], axis=0)
            p_out_m = np.mean([c[5] for c in clist], axis=0)
            # Snap DIR target onto exact kingpin line at y=p_out_m.y when within 8 cm so steering causes 0 swing!
            if abs(float(kp_a[1])) > 0.5:
                t_k = (float(p_out_m[1]) - float(kp_p[1])) / float(kp_a[1])
                p_kp_at_y = kp_p + t_k * kp_a
                if float(np.linalg.norm(p_kp_at_y - p_out_m)) <= 0.08:
                    p_out_m = p_kp_at_y
            bname = f"SUSP_ARM_{tag}_{suf}"
            rig.links[bname] = SuspensionLinkSpec(
                bone_name=bname,
                dir_bone_name=f"DIR_{bname}",
                side=suf,
                mode=mode_str,
                p_in=(float(p_in_m[0]), float(p_in_m[1]), float(p_in_m[2])),
                p_out=(float(p_out_m[0]), float(p_out_m[1]), float(p_out_m[2])),
            )
            for c in clist:
                rig.comp_mesh_link_map.setdefault(c[0], {})[c[1]] = bname

    # Keep sponsor decals/stickers under ARM_LF_UP/ARM_RF_UP/ARM_LF_DOWN/ARM_RF_DOWN bound to their parent wishbone!
    if any(k.startswith("SUSP_ARM_") for k in rig.links):
        for m in kn5.meshes:
            if not m.visible or not m.renderable or m.node_path in rig.whole_mesh_link_map:
                continue
            toks = [t.upper() for t in m.node_path.split("/") if t]
            if not any(k in t for t in toks for k in ("STICKER", "DECAL")):
                continue
            for suf in ("LF", "RF"):
                if f"ARM_{suf}_UP" in toks and f"SUSP_ARM_UP_{suf}" in rig.links:
                    rig.whole_mesh_link_map[m.node_path] = f"SUSP_ARM_UP_{suf}"
                    break
                if f"ARM_{suf}_DOWN" in toks and f"SUSP_ARM_LOW_{suf}" in rig.links:
                    rig.whole_mesh_link_map[m.node_path] = f"SUSP_ARM_LOW_{suf}"
                    break

    # Mirror if only one side detected
    if "LF" in detected_pos and "RF" not in detected_pos:
        lx, _, lz = detected_pos["LF"]
        detected_pos["RF"] = (-abs(lx), float(wrf[1]), lz - float(wlf[2]) + float(wrf[2]))
        ax_l = detected_axis.get("LF", (0.0, 1.0, 0.0))
        detected_axis["RF"] = (-ax_l[0], ax_l[1], ax_l[2])
    elif "RF" in detected_pos and "LF" not in detected_pos:
        rx, _, rz = detected_pos["RF"]
        detected_pos["LF"] = (abs(rx), float(wlf[1]), rz - float(wrf[2]) + float(wlf[2]))
        ax_r = detected_axis.get("RF", (0.0, 1.0, 0.0))
        detected_axis["LF"] = (-ax_r[0], ax_r[1], ax_r[2])

    if "LF" in detected_pos and "RF" in detected_pos:
        rig.kingpin_pos = {"HUB_LF": detected_pos["LF"], "HUB_RF": detected_pos["RF"]}
        rig.kingpin_axis = {
            "HUB_LF": detected_axis.get("LF", (0.0, 1.0, 0.0)),
            "HUB_RF": detected_axis.get("RF", (0.0, 1.0, 0.0)),
        }
        return rig

    # 2. Fallback: AC1 suspensions.ini [FRONT] WBTYRE_BOTTOM -> WBTYRE_TOP kingpin line
    kp_dx = 0.065
    kp_dz = 0.0
    kp_ax_lf = (0.0, 1.0, 0.0)
    kp_ax_rf = (0.0, 1.0, 0.0)
    if susp_ini and "FRONT" in susp_ini:
        fr = susp_ini["FRONT"]
        top_s = fr.get("WBTYRE_TOP") or fr.get("STRUT_TYRE")
        bot_s = fr.get("WBTYRE_BOTTOM")
        if top_s and bot_s:
            tx, ty, tz = parse_vec3_str(top_s, (0.07, 0.12, -0.01))
            bx, by, bz = parse_vec3_str(bot_s, (0.06, -0.10, 0.01))
            if (ty - by) > 0.04:
                t = max(0.0, min(1.0, (0.0 - by) / (ty - by)))
                raw_dx = bx + t * (tx - bx)
                raw_dz = bz + t * (tz - bz)
                kp_ax_lf = _clamp_kingpin_axis(np.array([-(tx - bx), ty - by, tz - bz]), +1.0, max_caster_deg=12.0)
                kp_ax_rf = (-kp_ax_lf[0], kp_ax_lf[1], kp_ax_lf[2])
            else:
                raw_dx = 0.5 * (bx + tx)
                raw_dz = 0.5 * (bz + tz)
            if raw_dx > 0.01:
                kp_dx = max(0.045, min(0.100, raw_dx))
                kp_dz = max(-0.035, min(0.035, raw_dz))
        elif bot_s:
            bx, _, bz = parse_vec3_str(bot_s, (0.065, -0.10, 0.0))
            if bx > 0.01:
                kp_dx = max(0.045, min(0.100, bx))
                kp_dz = max(-0.035, min(0.035, bz))

    lf_sign = 1.0 if float(wlf[0]) >= 0.0 else -1.0
    rf_sign = -1.0 if float(wrf[0]) <= 0.0 else 1.0
    rig.kingpin_pos = {
        "HUB_LF": (lf_sign * max(0.25, abs(float(wlf[0])) - kp_dx), float(wlf[1]), float(wlf[2]) + kp_dz),
        "HUB_RF": (rf_sign * max(0.25, abs(float(wrf[0])) - kp_dx), float(wrf[1]), float(wrf[2]) + kp_dz),
    }
    rig.kingpin_axis = {"HUB_LF": kp_ax_lf, "HUB_RF": kp_ax_rf}
    return rig


def compute_front_kingpin_positions(
    kn5: Ac1Kn5,
    wheel_positions: Dict[str, Tuple[float, float, float]],
    susp_ini: Optional[Dict[str, Dict[str, str]]] = None,
) -> Dict[str, Tuple[float, float, float]]:
    """Backward-compatible wrapper returning front kingpin HUB_LF/HUB_RF positions."""
    return analyze_front_suspension_rig(kn5, wheel_positions, susp_ini=susp_ini).kingpin_pos


def convert_meshes(
    car_id: str,
    kn5_lods: List[Tuple[float, Ac1Kn5]],
    collider_kn5: Optional[Ac1Kn5],
    mat_set: ConvertedMaterialSet,
    tyre_mesh_mode: str = "auto",  # "auto" | "evo" | "ac1"
    analog_needle_nodes: Optional[Set[str]] = None,
    display_mesh_paths: Optional[Set[str]] = None,
    skip_mesh_paths: Optional[Set[str]] = None,
    blur_node_names: Optional[Set[str]] = None,
    popup_rig: Optional[PopupLightsRig] = None,
    susp_ini: Optional[Dict[str, Dict[str, str]]] = None,
    synthetic_display_quad: Optional[
        Tuple[
            Tuple[float, float, float],
            Tuple[float, float, float],
            Tuple[float, float, float],
            Tuple[float, float],
            str,
        ]
    ] = None,
) -> ConvertedMeshes:
    """Convert AC1 KN5 LODs + collider into official AC EVO .mesh protobufs."""
    out = ConvertedMeshes()
    car_root = f"content\\cars\\{car_id}"
    lod0_kn5 = kn5_lods[0][1]
    needle_wanted = {n.upper() for n in (analog_needle_nodes or set())}
    disp_paths = set(display_mesh_paths or set())
    skip_paths = set(skip_mesh_paths or set())
    blur_up = {b.upper() for b in (blur_node_names or set())}
    popup_bone_map: Dict[str, str] = dict(popup_rig.bone_name_map) if popup_rig else {}

    # 1. Discover wheel centers & full node matrices (for tilt-free spin axis alignment!)
    default_wheels = {
        "WHEEL_LF": (0.76, 0.32, 1.32),
        "WHEEL_RF": (-0.76, 0.32, 1.32),
        "WHEEL_LR": (0.76, 0.32, -1.32),
        "WHEEL_RR": (-0.76, 0.32, -1.32),
    }
    wheel_align_invs: Dict[str, np.ndarray] = {}
    for wname, fallback in default_wheels.items():
        wm = _find_node_world_matrix(lod0_kn5, (wname, wname.replace("WHEEL_", "HUB_")))
        if wm is not None:
            out.wheel_positions[wname] = (float(wm[3, 0]), float(wm[3, 1]), float(wm[3, 2]))
            wheel_align_invs[wname] = _make_wheel_align_inv(wm)
        else:
            out.wheel_positions[wname] = fallback
            wheel_align_invs[wname] = _translation_matrix(tuple(-c for c in fallback))

    steer_mat = _find_node_world_matrix(lod0_kn5, ("STEER_HR", "STEERING_WHEEL", "STEER_BASE", "STEER_LR"))
    if steer_mat is not None:
        out.steer_matrix = steer_mat
        out.steer_pivot = (float(steer_mat[3, 0]), float(steer_mat[3, 1]), float(steer_mat[3, 2]))
    else:
        out.steer_matrix = _translation_matrix(out.steer_pivot)
    out.steer_rim_center = out.steer_pivot

    # Analyze full 3D front suspension rig (inclined kingpin HUB_LF/RF + articulated SUSP_STEER_* & SUSP_PUSHROD_*)
    front_rig = analyze_front_suspension_rig(lod0_kn5, out.wheel_positions, susp_ini=susp_ini)
    out.kingpin_positions = dict(front_rig.kingpin_pos)
    out.kingpin_axes = dict(front_rig.kingpin_axis)
    out.susp_link_bones = sorted(front_rig.links.keys())

    # Build standard AC EVO exterior skeleton (matching official SF-25 / Giulia GTAm / RX-7 FD):
    # HUB_* (inclined kingpin) -> SUSP_* (caliper/brake duct), WHEEL_* (rim), TYRE_* (tyre), DISC_* (rotor),
    # plus articulated SUSP_STEER_* + DIR_SUSP_STEER_* & SUSP_PUSHROD_* + DIR_SUSP_PUSHROD_*!
    ident = np.eye(4, dtype=np.float32)
    ext_bones: List[Tuple[str, str, np.ndarray]] = [
        ("CAR_BODY", "", ident),
        ("MIRROR_1", "CAR_BODY", _translation_matrix((0.85, 0.90, 0.40))),
        ("MIRROR_2", "CAR_BODY", _translation_matrix((-0.85, 0.90, 0.40))),
    ]
    hub_world_mats: Dict[str, np.ndarray] = {}
    for suffix in ("LF", "RF", "LR", "RR"):
        wpos = out.wheel_positions[f"WHEEL_{suffix}"]
        hpos = front_rig.kingpin_pos.get(f"HUB_{suffix}", wpos)
        haxis = front_rig.kingpin_axis.get(f"HUB_{suffix}", (0.0, 1.0, 0.0))
        hub_mat = _make_kingpin_matrix(hpos, haxis) if suffix in ("LF", "RF") else _translation_matrix(hpos)
        hub_world_mats[suffix] = hub_mat
        try:
            hub_inv = np.linalg.inv(hub_mat).astype(np.float32)
        except np.linalg.LinAlgError:
            hub_inv = _translation_matrix((-hpos[0], -hpos[1], -hpos[2]))
        child_mat = (_translation_matrix(wpos) @ hub_inv).astype(np.float32)
        if float(np.max(np.abs(child_mat - ident))) < 1e-5:
            child_mat = ident
        ext_bones.append((f"HUB_{suffix}", "CAR_BODY", hub_mat))
        ext_bones.append((f"SUSP_{suffix}", f"HUB_{suffix}", child_mat))
        ext_bones.append((f"WHEEL_{suffix}", f"HUB_{suffix}", child_mat))
        ext_bones.append((f"TYRE_{suffix}", f"HUB_{suffix}", child_mat))
        ext_bones.append((f"DISC_{suffix}", f"HUB_{suffix}", child_mat))

    # Register official AC EVO LookAt suspension link bones with exact +X -> DIR_* orientation!
    # (Matches 58/58 official AC EVO DIR_SUSP_* bones: dot(world_row0, normalize(DIR - origin)) == +1.000)
    for bname, spec in sorted(front_rig.links.items()):
        suf = spec.side
        hub_mat = hub_world_mats[suf]
        try:
            hub_inv = np.linalg.inv(hub_mat).astype(np.float32)
        except np.linalg.LinAlgError:
            hub_inv = ident
        if spec.mode == "rack":
            # Steering tie-rod: parented to HUB_* at outer steering knuckle pin, local +X points at DIR_SUSP_STEER_* on CAR_BODY!
            look_w = _make_lookat_matrix(spec.p_out, spec.p_in)
            ext_bones.append((bname, f"HUB_{suf}", (look_w @ hub_inv).astype(np.float32)))
            ext_bones.append((spec.dir_bone_name, "CAR_BODY", _translation_matrix(spec.p_in)))
        else:
            # Pushrod / Pull-rod / Wishbone A-arm: parented to CAR_BODY at chassis pivot, local +X points at DIR_* on HUB_*!
            look_w = _make_lookat_matrix(spec.p_in, spec.p_out)
            ext_bones.append((bname, "CAR_BODY", look_w))
            ext_bones.append((spec.dir_bone_name, f"HUB_{suf}", (_translation_matrix(spec.p_out) @ hub_inv).astype(np.float32)))
    if popup_rig and popup_rig.bones:
        existing_ext_names = {b[0].upper() for b in ext_bones}
        for bname, bpar, bmat in popup_rig.bones:
            if bname.upper() not in existing_ext_names:
                ext_bones.append((bname, bpar, bmat))
                existing_ext_names.add(bname.upper())

    int_bones: List[Tuple[str, str, np.ndarray]] = [
        ("COCKPIT_HR", "", ident),
        ("STEER_BASE", "COCKPIT_HR", out.steer_matrix.copy()),
        ("MIRROR_0", "COCKPIT_HR", _translation_matrix((0.0, 1.05, 0.35))),
    ]

    # Discover and register analog gauge needle bones from LOD0 KN5 node tree
    if needle_wanted:
        try:
            steer_inv = np.linalg.inv(out.steer_matrix).astype(np.float32)
        except np.linalg.LinAlgError:
            steer_inv = ident
        seen_needle_bones: Set[str] = set()
        for nidx, node in enumerate(lod0_kn5.nodes):
            nu = node.name.upper()
            if nu in needle_wanted and nu not in seen_needle_bones:
                if not np.all(np.isfinite(node.world_matrix)) or float(np.max(np.abs(node.world_matrix[3, :3]))) >= 20.0:
                    continue
                # Walk parent_idx chain to collect ancestor node names
                node_tokens: List[str] = []
                cur_i = nidx
                seen_i: Set[int] = set()
                while 0 <= cur_i < len(lod0_kn5.nodes) and cur_i not in seen_i:
                    seen_i.add(cur_i)
                    node_tokens.append(lod0_kn5.nodes[cur_i].name.upper())
                    cur_i = lod0_kn5.nodes[cur_i].parent_idx
                node_tokens.reverse()
                if any(bad in t for t in node_tokens for bad in ("COCKPIT_LR", "DRIVER:", "COLLIDER")):
                    continue
                is_under_steer = any(t in ("STEER_HR", "STEER_BASE", "STEERING_WHEEL") for t in node_tokens[:-1])
                w_orth = _orthonormalize_matrix(node.world_matrix)
                if is_under_steer:
                    bmat = _orthonormalize_matrix(w_orth @ steer_inv)
                    bparent = "STEER_BASE"
                else:
                    bmat = w_orth
                    bparent = "COCKPIT_HR"
                int_bones.append((node.name, bparent, bmat))
                out.matched_needle_bones[nu] = node.name
                seen_needle_bones.add(nu)

    # Track real LOD0 mirror centroids & STEER_BASE vertex positions for rim radius measurement
    mirror_pos_accum: Dict[str, List[np.ndarray]] = {"MIRROR_0": [], "MIRROR_1": [], "MIRROR_2": []}
    steer_verts_lod0: List[np.ndarray] = []

    # Inspect LOD0 wheels to decide whether AC1 wheel has separable rim vs tyre submeshes
    rim_lf_has_rim_only = False
    rim_lf_has_tyre = False
    for km in lod0_kn5.meshes:
        m_info = mat_set.mat_map.get(km.material_id, ("DEFAULT", mat_set.primary_skin_mat_path, "generic"))
        grp, _ = _classify_node_part(km, m_info[2], out.matched_needle_bones, blur_up)
        if grp == "rim_lf":
            if m_info[2] == "tyre" or any(k in km.name.lower() for k in ("tyre", "tire", "tread", "sidewall")):
                rim_lf_has_tyre = True
            else:
                rim_lf_has_rim_only = True

    if tyre_mesh_mode == "ac1":
        strip_ac1_tyres = False
        out.use_evo_tyre_mesh = False
    elif tyre_mesh_mode == "evo":
        strip_ac1_tyres = rim_lf_has_rim_only
        out.use_evo_tyre_mesh = True
    else:  # auto
        if rim_lf_has_rim_only and rim_lf_has_tyre:
            strip_ac1_tyres = True
            out.use_evo_tyre_mesh = True
        else:
            # Rim & tyre are combined in AC1 mesh; keep full AC1 wheel mesh to avoid double-tyre z-fighting!
            strip_ac1_tyres = False
            out.use_evo_tyre_mesh = False

    # Use full tilt-corrected inverse transforms so every wheel's true spin axis aligns with local +X!
    rim_lf_inv = wheel_align_invs["WHEEL_LF"]
    rim_rf_inv = wheel_align_invs["WHEEL_RF"]
    rim_lr_inv = wheel_align_invs["WHEEL_LR"]
    rim_rr_inv = wheel_align_invs["WHEEL_RR"]

    ext_lods: List[Tuple[float, _LodAccumulator]] = []
    int_lods: List[Tuple[float, _LodAccumulator]] = []
    rim_lf_lods: List[Tuple[float, _LodAccumulator]] = []
    rim_rf_lods: List[Tuple[float, _LodAccumulator]] = []
    rim_lr_lods: List[Tuple[float, _LodAccumulator]] = []
    rim_rr_lods: List[Tuple[float, _LodAccumulator]] = []

    # Map secondary LOD materials by name to LOD0 material map!
    lod0_mat_by_name: Dict[str, Tuple[str, str, str]] = {}
    for mid, amat in enumerate(lod0_kn5.materials):
        if mid in mat_set.mat_map:
            lod0_mat_by_name[amat.name.lower()] = mat_set.mat_map[mid]

    for lod_idx, (lod_in, kn5) in enumerate(kn5_lods):
        ext_acc = _LodAccumulator(bones=ext_bones)
        int_acc = _LodAccumulator(bones=int_bones)
        rlf_acc = _LodAccumulator(bones=[])
        rrf_acc = _LodAccumulator(bones=[])
        rlr_acc = _LodAccumulator(bones=[])
        rrr_acc = _LodAccumulator(bones=[])

        for km in kn5.meshes:
            # Skip redundant AC1 4-vert floating text-overlay quads on digital displays
            if lod_idx == 0 and km.node_path in skip_paths:
                continue

            # Resolve material info (LOD0 by ID, secondary LODs by material name)
            if lod_idx == 0:
                m_info = mat_set.mat_map.get(km.material_id)
            else:
                mat_name = kn5.materials[km.material_id].name.lower() if 0 <= km.material_id < len(kn5.materials) else ""
                m_info = lod0_mat_by_name.get(mat_name)
            if m_info is None:
                m_info = ("EXT_SKIN", mat_set.primary_skin_mat_path, "generic")

            batch_name, mat_path, mat_cat = m_info
            grp, bone = _classify_node_part(km, mat_cat, out.matched_needle_bones, blur_up, popup_bone_map)
            if grp == "skip":
                continue

            # Route primary digital cockpit display mesh onto dedicated INT_DISPLAY batch with normalized [0..1] UVs.
            # If the mesh packs multiple disconnected screens (e.g. Pagani cluster LCD + center console screen),
            # only turn the component closest to the steering wheel into live INT_DISPLAY and keep the rest stock!
            if (
                lod_idx == 0
                and km.node_path in disp_paths
                and mat_set.primary_display_mat_path
            ):
                pos, nrm, uv, tan4, idx = _transform_mesh_to_space(km, None)
                if len(pos) >= 3 and len(idx) >= 3:
                    disp_bone = "STEER_BASE" if bone == "STEER_BASE" else "COCKPIT_HR"
                    comps = _split_connected_components(pos, nrm, uv, tan4, idx)
                    best_ci = 0
                    if len(comps) > 1:
                        sx = float(out.steer_pivot[0])
                        best_d = 1e9
                        for ci, (cp, *_rest) in enumerate(comps):
                            span = cp.max(axis=0) - cp.min(axis=0)
                            if float(span[0]) < 0.03 or float(max(span[1], span[2])) < 0.02:
                                continue
                            d = abs(float(cp[:, 0].mean()) - sx)
                            if d < best_d:
                                best_d = d
                                best_ci = ci
                    for ci, (cp, cn, cuv, ctan, cidx) in enumerate(comps):
                        if ci == best_ci:
                            disp_uv = _project_screen_uvs(cp, cn)
                            int_acc.add("INT_DISPLAY", mat_set.primary_display_mat_path, cp, cn, disp_uv, ctan, cidx, bone_name=disp_bone)
                            out.has_display_mesh = True
                            if disp_bone == "STEER_BASE":
                                steer_verts_lod0.append(cp)
                        else:
                            int_acc.add(batch_name, mat_path, cp, cn, cuv, ctan, cidx, bone_name=disp_bone)
                continue

            # Route rear-view mirror surfaces by spatial X onto MIRROR_0 (center interior), MIRROR_1 (left +X), MIRROR_2 (right -X)
            if mat_cat == "mirror" and grp in ("interior", "exterior"):
                pos, nrm, uv, tan4, idx = _transform_mesh_to_space(km, None)
                if len(pos) < 3 or len(idx) < 3:
                    continue
                x_min, x_max = float(pos[:, 0].min()), float(pos[:, 0].max())
                if x_max > 0.35 and x_min < -0.35:
                    # Combined left+right side mirror mesh (e.g. 499P mirrors-glass) -> split into MIRROR_1 & MIRROR_2
                    l_part, r_part = _split_mesh_by_x(pos, nrm, uv, tan4, idx)
                    if len(l_part[0]) >= 3:
                        m1_mat = mat_set.mirror_mat_paths.get("MIRROR_1", mat_path)
                        ext_acc.add("MIRROR_1", m1_mat, *l_part, bone_name="MIRROR_1")
                        if lod_idx == 0:
                            mirror_pos_accum["MIRROR_1"].append(l_part[0])
                    if len(r_part[0]) >= 3:
                        m2_mat = mat_set.mirror_mat_paths.get("MIRROR_2", mat_path)
                        ext_acc.add("MIRROR_2", m2_mat, *r_part, bone_name="MIRROR_2")
                        if lod_idx == 0:
                            mirror_pos_accum["MIRROR_2"].append(r_part[0])
                else:
                    cx = float(pos[:, 0].mean())
                    if abs(cx) < 0.35:
                        m0_mat = mat_set.mirror_mat_paths.get("MIRROR_0", mat_path)
                        int_acc.add("MIRROR_0", m0_mat, pos, nrm, uv, tan4, idx, bone_name="MIRROR_0")
                        if lod_idx == 0:
                            mirror_pos_accum["MIRROR_0"].append(pos)
                    elif cx >= 0.35:
                        m1_mat = mat_set.mirror_mat_paths.get("MIRROR_1", mat_path)
                        ext_acc.add("MIRROR_1", m1_mat, pos, nrm, uv, tan4, idx, bone_name="MIRROR_1")
                        if lod_idx == 0:
                            mirror_pos_accum["MIRROR_1"].append(pos)
                    else:
                        m2_mat = mat_set.mirror_mat_paths.get("MIRROR_2", mat_path)
                        ext_acc.add("MIRROR_2", m2_mat, pos, nrm, uv, tan4, idx, bone_name="MIRROR_2")
                        if lod_idx == 0:
                            mirror_pos_accum["MIRROR_2"].append(pos)
                continue

            if grp in ("rim_lf", "rim_rf", "rim_lr", "rim_rr"):
                is_tyre_sub = (mat_cat == "tyre") or any(k in km.name.lower() for k in ("tyre", "tire", "tread", "sidewall"))
                if strip_ac1_tyres and is_tyre_sub:
                    continue
                suf_r = grp[4:].upper()
                if np.all(np.isfinite(km.world_matrix)) and len(km.positions) > 0:
                    w_pts_chk = km.positions @ km.world_matrix[:3, :3] + km.world_matrix[3, :3]
                    suf_r = _resolve_spatial_corner(w_pts_chk, suf_r, out.wheel_positions)
                if suf_r == "LF":
                    pos, nrm, uv, tan4, idx = _transform_mesh_to_space(km, rim_lf_inv)
                    rlf_acc.add(batch_name, mat_path, pos, nrm, uv, tan4, idx)
                elif suf_r == "RF":
                    pos, nrm, uv, tan4, idx = _transform_mesh_to_space(km, rim_rf_inv)
                    rrf_acc.add(batch_name, mat_path, pos, nrm, uv, tan4, idx)
                elif suf_r == "LR":
                    pos, nrm, uv, tan4, idx = _transform_mesh_to_space(km, rim_lr_inv)
                    rlr_acc.add(batch_name, mat_path, pos, nrm, uv, tan4, idx)
                else:
                    pos, nrm, uv, tan4, idx = _transform_mesh_to_space(km, rim_rr_inv)
                    rrr_acc.add(batch_name, mat_path, pos, nrm, uv, tan4, idx)
            elif grp == "interior":
                pos, nrm, uv, tan4, idx = _transform_mesh_to_space(km, None)
                ib_name, im_path = batch_name, mat_path
                if mat_set.lit_mesh_mat_map:
                    for tok in reversed(_ancestor_tokens(km.node_path)):
                        if tok in mat_set.lit_mesh_mat_map:
                            ib_name, im_path = mat_set.lit_mesh_mat_map[tok]
                            break
                int_acc.add(ib_name, im_path, pos, nrm, uv, tan4, idx, bone_name=bone)
                if lod_idx == 0 and bone == "STEER_BASE" and len(pos) > 0:
                    steer_verts_lod0.append(pos)
            else:
                pos, nrm, uv, tan4, idx = _transform_mesh_to_space(km, None)
                if len(pos) < 3 or len(idx) < 3:
                    continue
                eb_name, em_path = batch_name, mat_path
                split_front_light = None
                split_rear_light = None
                if mat_set.ext_light_mesh_mat_map:
                    toks_ext = _ancestor_tokens(km.node_path)
                    # Check combined front+rear light mesh split keys first (e.g. Ferrari 499P day_rear!)
                    if toks_ext:
                        leaf_t = toks_ext[-1]
                        split_front_light = mat_set.ext_light_mesh_mat_map.get(f"{leaf_t}__FRONT")
                        split_rear_light = mat_set.ext_light_mesh_mat_map.get(f"{leaf_t}__REAR")
                        if split_front_light is None and split_rear_light is None and len(toks_ext) >= 2 and (len(idx) // 3) <= 4500:
                            par_t = toks_ext[-2]
                            split_front_light = mat_set.ext_light_mesh_mat_map.get(f"{par_t}__FRONT")
                            split_rear_light = mat_set.ext_light_mesh_mat_map.get(f"{par_t}__REAR")
                    if split_front_light is None and split_rear_light is None:
                        # Prefer exact leaf match before parent group (prevents body submeshes inheriting parent light!)
                        matched_light = mat_set.ext_light_mesh_mat_map.get(toks_ext[-1]) if toks_ext else None
                        if matched_light is None and len(toks_ext) >= 2:
                            cand_light = mat_set.ext_light_mesh_mat_map.get(toks_ext[-2])
                            if cand_light is not None and (len(idx) // 3) <= 4500:
                                matched_light = cand_light
                        if matched_light is not None:
                            eb_name, em_path = matched_light

                if split_front_light is not None or split_rear_light is not None:
                    tris_lr = idx.reshape(-1, 3)
                    tri_zc = pos[tris_lr][:, :, 2].mean(axis=1)
                    for mask_z, l_pair in (
                        (tri_zc >= 0.0, split_front_light or (eb_name, em_path)),
                        (tri_zc < 0.0, split_rear_light or (eb_name, em_path)),
                    ):
                        if not np.any(mask_z):
                            continue
                        sub_t = tris_lr[mask_z]
                        uniq_l, inv_l = np.unique(sub_t.reshape(-1), return_inverse=True)
                        ext_acc.add(
                            l_pair[0], l_pair[1],
                            pos[uniq_l], nrm[uniq_l], uv[uniq_l], tan4[uniq_l], inv_l.astype(np.uint32),
                            bone_name=bone,
                        )
                    continue

                # Route explicit whole-mesh steering tie-rods & wishbone sponsor decals
                if km.node_path in front_rig.whole_mesh_link_map:
                    ext_acc.add(eb_name, em_path, pos, nrm, uv, tan4, idx, bone_name=front_rig.whole_mesh_link_map[km.node_path])
                    continue

                # Route multi-component front suspension meshes (track rod -> SUSP_STEER_*, pushrod -> SUSP_PUSHROD_*,
                # wishbones -> SUSP_ARM_UP/LOW_*, plus circular wheel hub/backplate components -> SUSP_*/DISC_*)
                if lod_idx == 0 and km.node_path in front_rig.comp_mesh_link_map:
                    comp_map = front_rig.comp_mesh_link_map[km.node_path]
                    comps_s = _split_strict_mesh_components(pos, nrm, uv, tan4, idx)
                    for ci_s, (cp, cn, cuv, ctan, cidx) in enumerate(comps_s):
                        target_b = comp_map.get(ci_s, "CAR_BODY")
                        if target_b == "CAR_BODY":
                            hub_b = _classify_body_in_wheel_component(cp, out.wheel_positions, mat_cat)
                            if hub_b:
                                target_b = hub_b
                        ext_acc.add(eb_name, em_path, cp, cn, cuv, ctan, cidx, bone_name=target_b)
                    continue

                # Spatial corner sanity check for explicit DISC_* / SUSP_* (catches artist copy-pasted names like SUP_UPPER_RR/SUSP_LR)
                if len(bone) == 7 and bone.startswith(("DISC_", "SUSP_")):
                    pref_b, suf_b = bone[:5], bone[5:]
                    real_suf = _resolve_spatial_corner(pos, suf_b, out.wheel_positions)
                    bone = f"{pref_b}{real_suf}"

                # Resolve spatial auto-corner assignment for un-suffixed brake discs / calipers!
                if bone in ("DISC_AUTO", "SUSP_AUTO"):
                    b_prefix = "DISC" if bone == "DISC_AUTO" else "SUSP"
                    span_x = float(pos[:, 0].max() - pos[:, 0].min())
                    span_z = float(pos[:, 2].max() - pos[:, 2].min())
                    if span_x > 0.70 or span_z > 0.90:
                        # Combined multi-corner brake/caliper mesh -> split cleanly per wheel corner!
                        corner_parts = _split_mesh_by_wheel_corners(pos, nrm, uv, tan4, idx, out.wheel_positions)
                        if corner_parts:
                            for csuf, cdata in corner_parts.items():
                                c_bname = "EXT_DISC" if b_prefix == "DISC" else eb_name
                                ext_acc.add(c_bname, em_path, *cdata, bone_name=f"{b_prefix}_{csuf}")
                            continue
                        bone = "CAR_BODY"
                    else:
                        near_suf = _nearest_wheel_corner(pos, out.wheel_positions, max_dist=0.52)
                        bone = f"{b_prefix}_{near_suf}" if near_suf else "CAR_BODY"
                elif bone.startswith("DISC_") and len(bone) == 7:
                    # Guard calipers that share a ksBrakeDisc shader under SUSP_* (e.g. Shelby Cobra 427SC):
                    # a non-circular or off-axis mesh under SUSP_* is a stationary caliper, NEVER a spinning rotor!
                    suf_d = bone[5:]
                    toks_d = _ancestor_tokens(km.node_path)
                    if f"SUSP_{suf_d}" in toks_d and f"DISC_{suf_d}" not in toks_d and f"WHEEL_{suf_d}" not in toks_d:
                        wp_d = out.wheel_positions.get(f"WHEEL_{suf_d}")
                        if wp_d is not None:
                            c_d = pos.mean(axis=0)
                            sp_d = pos.max(axis=0) - pos.min(axis=0)
                            if (
                                math.hypot(float(c_d[1]) - wp_d[1], float(c_d[2]) - wp_d[2]) > 0.04
                                or abs(float(sp_d[1]) - float(sp_d[2])) > 0.045
                            ):
                                bone = f"SUSP_{suf_d}"
                elif bone.startswith("SUSP_") and mat_cat != "caliper":
                    # Guard against inboard wishbone/tie-rod/cable arms stretching toward chassis centerline (|x| < 0.35):
                    # keep chassis-spanning arms anchored on CAR_BODY so they NEVER detach or swing when HUB_* steers!
                    if float(np.min(np.abs(pos[:, 0]))) < 0.35 and float(pos[:, 0].max() - pos[:, 0].min()) > 0.25:
                        bone = "CAR_BODY"
                elif bone == "CAR_BODY" and mat_cat not in ("paint", "glass_ext", "glass_int", "light_glass", "light", "mirror", "skip_damage"):
                    # Extract circular wheel-hub / brake-backplate / rotor sub-components mistakenly welded to CAR_BODY!
                    has_in_wheel = False
                    for wp_w in out.wheel_positions.values():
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
                        comps_w = _split_strict_mesh_components(pos, nrm, uv, tan4, idx)
                        reassigned_any = False
                        comp_targets: List[Tuple[str, Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]] = []
                        for cdata_w in comps_w:
                            tb_w = _classify_body_in_wheel_component(cdata_w[0], out.wheel_positions, mat_cat)
                            if tb_w:
                                reassigned_any = True
                                comp_targets.append((tb_w, cdata_w))
                            else:
                                comp_targets.append(("CAR_BODY", cdata_w))
                        if reassigned_any:
                            for tb_w, cdata_w in comp_targets:
                                cb_w = "EXT_DISC" if (tb_w.startswith("DISC_") and mat_cat == "disc") else eb_name
                                ext_acc.add(cb_w, em_path, *cdata_w, bone_name=tb_w)
                            continue

                if bone.startswith("DISC_") and eb_name != "EXT_DISC" and mat_cat == "disc":
                    eb_name = "EXT_DISC"
                ext_acc.add(eb_name, em_path, pos, nrm, uv, tan4, idx, bone_name=bone)

        # Emit synthetic planar Coherent UI display quad at DISPLAY_DATA when no separable screen mesh existed
        if (
            lod_idx == 0
            and not out.has_display_mesh
            and synthetic_display_quad is not None
            and mat_set.primary_display_mat_path
        ):
            q_ctr, q_right, q_up, (q_w, q_h), q_bone = synthetic_display_quad
            c_v = np.array(q_ctr, dtype=np.float32)
            r_v = np.array(q_right, dtype=np.float32) * (0.5 * float(q_w))
            u_v = np.array(q_up, dtype=np.float32) * (0.5 * float(q_h))
            # Normal pointing toward driver (-Z): right x up (ensure n.z <= 0)
            n_v = np.cross(r_v, u_v)
            nl = float(np.linalg.norm(n_v))
            n_v = (n_v / nl) if nl > 1e-6 else np.array([0.0, 0.15, -0.988], dtype=np.float32)
            if n_v[2] > 0.0:
                n_v = -n_v
            # Vertices: TL(0,0), TR(1,0), BR(1,1), BL(0,1)
            q_pos = np.stack([c_v - r_v + u_v, c_v + r_v + u_v, c_v + r_v - u_v, c_v - r_v - u_v], axis=0).astype(np.float32)
            q_nrm = np.tile(n_v, (4, 1)).astype(np.float32)
            q_uv = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], dtype=np.float32)
            ru = np.array(q_right, dtype=np.float32)
            q_tan = np.tile(np.array([ru[0], ru[1], ru[2], -1.0], dtype=np.float32), (4, 1))
            # Verify triangle winding matches driver-facing normal (CW/CCW check matching AC EVO CULL_FRONT)
            e01 = q_pos[1] - q_pos[0]
            e02 = q_pos[2] - q_pos[0]
            tri_n = np.cross(e01, e02)
            if float(np.dot(tri_n, n_v)) < 0.0:
                q_idx = np.array([0, 2, 1, 0, 3, 2], dtype=np.uint32)
            else:
                q_idx = np.array([0, 1, 2, 0, 2, 3], dtype=np.uint32)
            int_acc.add("INT_DISPLAY", mat_set.primary_display_mat_path, q_pos, q_nrm, q_uv, q_tan, q_idx, bone_name=q_bone)
            out.has_display_mesh = True

        if not ext_acc.is_empty:
            _ensure_exterior_disc_batch(
                ext_acc,
                mat_set.primary_disc_mat_path or mat_set.primary_rim_mat_path,
                out.wheel_positions["WHEEL_LF"],
            )
            ext_lods.append((lod_in, ext_acc))
        if not int_acc.is_empty:
            int_lods.append((lod_in, int_acc))
        if not rlf_acc.is_empty:
            _ensure_rim_canonical_batch(rlf_acc)
            rim_lf_lods.append((lod_in, rlf_acc))
        if not rrf_acc.is_empty:
            _ensure_rim_canonical_batch(rrf_acc)
            rim_rf_lods.append((lod_in, rrf_acc))
        if not rlr_acc.is_empty:
            _ensure_rim_canonical_batch(rlr_acc)
            rim_lr_lods.append((lod_in, rlr_acc))
        if not rrr_acc.is_empty:
            _ensure_rim_canonical_batch(rrr_acc)
            rim_rr_lods.append((lod_in, rrr_acc))

    # Update MIRROR_0/1/2 bone positions to their real 3D centroids before serializing
    for idx_b, (bname, bpar, _) in enumerate(ext_bones):
        if bname in ("MIRROR_1", "MIRROR_2") and mirror_pos_accum[bname]:
            pts = np.concatenate(mirror_pos_accum[bname], axis=0)
            c = pts.mean(axis=0)
            ext_bones[idx_b] = (bname, bpar, _translation_matrix((float(c[0]), float(c[1]), float(c[2]))))
    for idx_b, (bname, bpar, _) in enumerate(int_bones):
        if bname == "MIRROR_0" and mirror_pos_accum["MIRROR_0"]:
            pts = np.concatenate(mirror_pos_accum["MIRROR_0"], axis=0)
            c = pts.mean(axis=0)
            int_bones[idx_b] = (bname, bpar, _translation_matrix((float(c[0]), float(c[1]), float(c[2]))))

    # Measure actual 3D steering wheel rim plane (coaxial with STEER_BASE) & grip centerline radius
    if steer_verts_lod0:
        sv = np.concatenate(steer_verts_lod0, axis=0).astype(np.float64)
        sc = out.steer_matrix[3, :3].astype(np.float64)
        u_fwd = out.steer_matrix[2, :3].astype(np.float64)
        n_f = float(np.linalg.norm(u_fwd))
        u_fwd = (u_fwd / n_f) if n_f > 1e-5 else np.array([0.0, 0.0, 1.0], dtype=np.float64)
        if u_fwd[2] < 0.0:
            u_fwd = -u_fwd
        world_up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
        u_left = np.cross(world_up, u_fwd)
        nl = float(np.linalg.norm(u_left))
        u_left = (u_left / nl) if nl > 1e-5 else np.array([1.0, 0.0, 0.0], dtype=np.float64)
        if u_left[0] < 0.0:
            u_left = -u_left
        u_up = np.cross(u_fwd, u_left)
        nu = float(np.linalg.norm(u_up))
        u_up = (u_up / nu) if nu > 1e-5 else np.array([0.0, 1.0, 0.0], dtype=np.float64)

        rel = sv - sc
        rx = rel @ u_left
        ry = rel @ u_up
        rz = rel @ u_fwd
        radial_d = np.sqrt(rx * rx + ry * ry)
        if len(radial_d) > 8:
            p75 = float(np.percentile(radial_d, 75))
            outer_mask = radial_d >= p75
            # Prefer horizontal 9-and-3 o'clock grip band vertices (handles both round & butterfly/F1 wheels!)
            grip_mask = (np.abs(ry) <= 0.055) & (np.abs(rx) >= max(0.065, p75 * 0.65))
            use_grip = int(np.count_nonzero(grip_mask)) >= 16
            plane_mask = grip_mask if use_grip else outer_mask
            rim_axial = float(np.median(rz[plane_mask]))
            rim_center = sc + rim_axial * u_fwd
            out.steer_rim_center = (float(rim_center[0]), float(rim_center[1]), float(rim_center[2]))
            if use_grip:
                p90_x = float(np.percentile(np.abs(rx[grip_mask]), 90))
                out.steer_radius_m = max(0.098, min(0.185, p90_x - 0.015))
            else:
                p92 = float(np.percentile(radial_d, 92))
                out.steer_radius_m = max(0.098, min(0.185, p92 - 0.015))

    # Recenter each wheel's (Y, Z) cylindrical spin axis to exact (0, 0) across all LODs and shift HUB_* by (0, cy, cz)
    # so the inboard kingpin -> wheel local offset is preserved!
    for wname, wlods in (
        ("WHEEL_LF", rim_lf_lods),
        ("WHEEL_RF", rim_rf_lods),
        ("WHEEL_LR", rim_lr_lods),
        ("WHEEL_RR", rim_rr_lods),
    ):
        cy, cz = _recenter_wheel_lods_yz(wlods)
        if cy != 0.0 or cz != 0.0:
            ox, oy, oz = out.wheel_positions[wname]
            nwpos = (ox, oy + cy, oz + cz)
            out.wheel_positions[wname] = nwpos
            hub_name = wname.replace("WHEEL_", "HUB_")
            if hub_name in out.kingpin_positions:
                kx, ky, kz = out.kingpin_positions[hub_name]
                out.kingpin_positions[hub_name] = (kx, ky + cy, kz + cz)
            new_hub_mat = None
            for idx_b, (bname, bpar, bmat) in enumerate(ext_bones):
                if bname == hub_name:
                    nm = bmat.copy()
                    nm[3, 1] = float(nm[3, 1]) + cy
                    nm[3, 2] = float(nm[3, 2]) + cz
                    ext_bones[idx_b] = (bname, bpar, nm)
                    new_hub_mat = nm
                    break
            # Keep LookAt link bones & DIR_* targets under HUB_* locked to their exact 3D pins so dot(+X, DIR) == +1.000!
            if new_hub_mat is not None:
                try:
                    new_hub_inv = np.linalg.inv(new_hub_mat).astype(np.float32)
                    suf_r = wname.replace("WHEEL_", "")
                    for idx_b, (bname, bpar, bmat) in enumerate(ext_bones):
                        if bpar != hub_name:
                            continue
                        spec_match = front_rig.links.get(bname)
                        if spec_match is not None and spec_match.mode == "rack":
                            ext_bones[idx_b] = (bname, bpar, (_make_lookat_matrix(spec_match.p_out, spec_match.p_in) @ new_hub_inv).astype(np.float32))
                        elif bname.startswith("DIR_SUSP_"):
                            orig_b = bname[4:]
                            sp_d = front_rig.links.get(orig_b)
                            if sp_d is not None and sp_d.side == suf_r:
                                ext_bones[idx_b] = (bname, bpar, (_translation_matrix(sp_d.p_out) @ new_hub_inv).astype(np.float32))
                except np.linalg.LinAlgError:
                    pass

    # Serialize exterior.mesh
    if not ext_lods:
        raise ValueError("No renderable exterior geometry found in AC1 KN5!")
    ext_bytes, ev, et, ebmin, ebmax = _finalize_mesh_data(ext_lods)
    out.files[f"{car_root}\\meshes\\{car_id}_exterior.mesh"] = ext_bytes
    out.total_exterior_verts = ev
    out.total_exterior_tris = et
    out.bounds_min = ebmin
    out.bounds_max = ebmax

    # Serialize interior.mesh (optional)
    if int_lods:
        int_bytes, iv, it, _, _ = _finalize_mesh_data(int_lods)
        out.files[f"{car_root}\\meshes\\{car_id}_interior.mesh"] = int_bytes
        out.has_interior = True
        out.total_interior_verts = iv
        out.total_interior_tris = it

    # Serialize front & rear static + blur rims (with actual 3D rim diameter measurement!)
    rim_fallback_mat = mat_set.primary_rim_mat_path or mat_set.primary_skin_mat_path
    if rim_lf_lods:
        rlf_bytes, _, _, rlf_min, rlf_max = _finalize_mesh_data(rim_lf_lods)
        out.files[f"{car_root}\\meshes\\{car_id}_rim_lf.mesh"] = rlf_bytes
        out.has_rim_lf = True
        out.files[f"{car_root}\\meshes\\{car_id}_rim_blur_lf.mesh"] = _build_blur_rim_mesh(rim_lf_lods, rim_fallback_mat)
        out.has_rim_blur_lf = True
        out.front_rim_width_m = float(rlf_max[0] - rlf_min[0])
        if strip_ac1_tyres:
            out.front_rim_diam_m = float(max(rlf_max[1] - rlf_min[1], rlf_max[2] - rlf_min[2]))
    if rim_rf_lods:
        rrf_bytes, *_ = _finalize_mesh_data(rim_rf_lods)
        out.files[f"{car_root}\\meshes\\{car_id}_rim_rf.mesh"] = rrf_bytes
        out.has_rim_rf = True
        out.files[f"{car_root}\\meshes\\{car_id}_rim_blur_rf.mesh"] = _build_blur_rim_mesh(rim_rf_lods, rim_fallback_mat)
        out.has_rim_blur_rf = True
    elif rim_lf_lods:
        out.files[f"{car_root}\\meshes\\{car_id}_rim_rf.mesh"] = out.files[f"{car_root}\\meshes\\{car_id}_rim_lf.mesh"]
        out.has_rim_rf = True
        out.files[f"{car_root}\\meshes\\{car_id}_rim_blur_rf.mesh"] = out.files[f"{car_root}\\meshes\\{car_id}_rim_blur_lf.mesh"]
        out.has_rim_blur_rf = True
        out.warnings.append("WHEEL_RF not found separately; reused WHEEL_LF mesh for right side.")

    if rim_lr_lods:
        rlr_bytes, _, _, rlr_min, rlr_max = _finalize_mesh_data(rim_lr_lods)
        out.files[f"{car_root}\\meshes\\{car_id}_rim_lr.mesh"] = rlr_bytes
        out.has_rim_lr = True
        out.files[f"{car_root}\\meshes\\{car_id}_rim_blur_lr.mesh"] = _build_blur_rim_mesh(rim_lr_lods, rim_fallback_mat)
        out.has_rim_blur_lr = True
        out.rear_rim_width_m = float(rlr_max[0] - rlr_min[0])
        if strip_ac1_tyres:
            out.rear_rim_diam_m = float(max(rlr_max[1] - rlr_min[1], rlr_max[2] - rlr_min[2]))
    if rim_rr_lods:
        rrr_bytes, *_ = _finalize_mesh_data(rim_rr_lods)
        out.files[f"{car_root}\\meshes\\{car_id}_rim_rr.mesh"] = rrr_bytes
        out.has_rim_rr = True
        out.files[f"{car_root}\\meshes\\{car_id}_rim_blur_rr.mesh"] = _build_blur_rim_mesh(rim_rr_lods, rim_fallback_mat)
        out.has_rim_blur_rr = True
    elif rim_lr_lods:
        out.files[f"{car_root}\\meshes\\{car_id}_rim_rr.mesh"] = out.files[f"{car_root}\\meshes\\{car_id}_rim_lr.mesh"]
        out.has_rim_rr = True
        out.files[f"{car_root}\\meshes\\{car_id}_rim_blur_rr.mesh"] = out.files[f"{car_root}\\meshes\\{car_id}_rim_blur_lr.mesh"]
        out.has_rim_blur_rr = True

    # Emit invisible EXT_TYRE cache dummy when AC1 rim+tyre stays welded in rim_*.mesh (required by 0.10.0 CarRenderer!)
    if not out.use_evo_tyre_mesh:
        dummy_tp = f"{car_root}\\meshes\\{car_id}_tyre_dummy.mesh"
        out.files[dummy_tp] = _build_dummy_tyre_mesh()
        out.dummy_tyre_mesh_path = dummy_tp

    # Serialize collider.mesh
    col_path = f"{car_root}\\collider\\{car_id}_collider.mesh"
    col_written = False
    if collider_kn5 is not None and collider_kn5.meshes:
        c_acc = _LodAccumulator(bones=[])
        for cm in collider_kn5.meshes:
            if len(cm.positions) >= 3 and len(cm.indices) >= 3:
                pos, nrm, uv, tan4, idx = _transform_mesh_to_space(cm, None)
                c_acc.add("COLLIDER", "editor/default.material", pos, nrm, uv, tan4, idx)
        if not c_acc.is_empty:
            c_bytes, *_ = _finalize_mesh_data([(0.0, c_acc)], is_collider=True)
            out.files[col_path] = c_bytes
            col_written = True
    if not col_written:
        out.files[col_path] = _make_box_collider(ebmin, ebmax)

    return out
