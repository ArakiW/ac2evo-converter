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
class ConvertedMeshes:
    files: Dict[str, bytes] = field(default_factory=dict)
    bounds_min: Tuple[float, float, float] = (-0.9, 0.0, -2.2)
    bounds_max: Tuple[float, float, float] = (0.9, 1.3, 2.2)
    wheel_positions: Dict[str, Tuple[float, float, float]] = field(default_factory=dict)
    kingpin_positions: Dict[str, Tuple[float, float, float]] = field(default_factory=dict)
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
    """Match e.g. DISC_LF / DISC_FL / ORECA_03A_DISC_LF_LADX -> 'LF'."""
    for suffix, aliases in _CORNER_TOKEN_ALIASES:
        for pref in prefixes:
            for al in aliases:
                exact = f"{pref}_{al}"
                for t in tokens:
                    if t == exact or t.endswith(f"_{exact}") or f"_{exact}_" in t or t.startswith(f"{exact}_"):
                        return suffix
    return None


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

    # Always skip driver/crew/blur/hidden/collider helpers (NOTE: ARROW_* analog needles are preserved!)
    if not mesh.visible or not mesh.renderable or len(mesh.indices) < 3 or len(mesh.positions) < 3:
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
        or any(k in leaf_up for k in ("BRAKEDISC", "BRAKE_DISC", "BRAKE_DISK", "ROTOR"))
        or _match_corner_token(tokens, ("DISC", "ROTOR", "BRAKEDISC", "BRAKE_DISC", "BRAKE_DISK")) is not None
    )
    is_caliper_mesh = (
        mat_category == "caliper"
        or any(k in leaf_up for k in ("CALIPER", "BREMBO", "BRAKE_PAD", "BRAKEPAD"))
    )

    # Brake discs (even when AC1 parented them inside WHEEL_LF like Ferrari 499P / Pagani rear) -> exterior DISC_*
    if is_disc_mesh and not is_caliper_mesh:
        suf = _match_corner_token(tokens, ("DISC", "ROTOR", "WHEEL", "HUB", "SUSP"))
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


def _finalize_mesh_data(lods_data: List[Tuple[float, _LodAccumulator]], is_collider: bool = False) -> Tuple[bytes, int, int, Tuple[float, float, float], Tuple[float, float, float]]:
    MeshData = get_message_class("MeshData")
    md = MeshData()
    md.type = 0
    md.isVisible = True
    md.isRenderable = True
    md.lodOut = 1000.0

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


def compute_front_kingpin_positions(
    kn5: Ac1Kn5,
    wheel_positions: Dict[str, Tuple[float, float, float]],
    susp_ini: Optional[Dict[str, Dict[str, str]]] = None,
) -> Dict[str, Tuple[float, float, float]]:
    """Compute true inboard 3D front kingpin / steering axis positions for HUB_LF and HUB_RF.

    Matches official AC EVO open-wheel (SF-25) & road/GT (296 GT3, Giulia GTAm, RX-7 FD) rigging
    where `HUB_LF/RF` sits at the inboard kingpin pivot and `SUSP_*/WHEEL_*/TYRE_*/DISC_*` are
    children at `local = wheel_pos - kingpin_pos`.

    Priority:
      1. 3D exposed front wishbone outer balljoint tips (open-wheel F1 / Formula / exposed arms)
      2. AC1 `suspensions.ini [FRONT]` `WBTYRE_TOP` / `WBTYRE_BOTTOM` interpolated at hub Y=0
      3. Realistic road/GT fallback (`0.065 m` inboard of wheel center)
    """
    wlf = wheel_positions.get("WHEEL_LF", (0.76, 0.32, 1.32))
    wrf = wheel_positions.get("WHEEL_RF", (-0.76, 0.32, 1.32))

    # 1. Detect exposed static front wishbone arms reaching inboard->outboard toward each front wheel
    exact_skip = {
        "HUB_LF", "HUB_RF", "HUB_LR", "HUB_RR",
        "SUSP_LF", "SUSP_RF", "SUSP_LF_MESH", "SUSP_RF_MESH",
    }
    sub_skip = (
        "COCKPIT", "DRIVER", "WHEEL_", "RIM_", "TYRE", "TIRE", "DISC_",
        "COLLIDER", "BLUR", "STEER", "STICKER", "DECAL", "CABLE", "FILO",
        "WING", "MIRROR", "FENDER", "CHASSIS", "NOSE", "FLOOR", "DIFFUSER",
    )

    side_arms: Dict[str, List[Tuple[float, float, float, float]]] = {"LF": [], "RF": []}
    for m in kn5.meshes:
        if not m.visible or not m.renderable or len(m.positions) < 6:
            continue
        toks = [t.upper() for t in m.node_path.split("/") if t]
        if any(t in exact_skip for t in toks):
            continue
        if any(sk in t for t in toks for sk in sub_skip):
            continue
        if not np.all(np.isfinite(m.world_matrix)) or not np.all(np.isfinite(m.positions)):
            continue
        pts = m.positions @ m.world_matrix[:3, :3] + m.world_matrix[3, :3]
        if not np.all(np.isfinite(pts)):
            continue

        for suf, wpos, sign in (("LF", wlf, 1.0), ("RF", wrf, -1.0)):
            wx, wy, wz = float(wpos[0]), float(wpos[1]), float(wpos[2])
            ax = abs(wx)
            if ax < 0.45:
                continue
            mask = (pts[:, 0] * sign) > 0.05
            if int(np.count_nonzero(mask)) < 6:
                continue
            ps = pts[mask]
            x_abs = ps[:, 0] * sign
            x_min = float(x_abs.min())
            x_max = float(x_abs.max())
            z_min, z_max = float(ps[:, 2].min()), float(ps[:, 2].max())
            y_min, y_max = float(ps[:, 1].min()), float(ps[:, 1].max())
            # Slender front suspension arm spanning chassis -> outer balljoint inboard of wheel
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
                if len(tip) >= 2:
                    tx = float((tip[:, 0] * sign).mean())
                    ty = float(tip[:, 1].mean())
                    tz = float(tip[:, 2].mean())
                    side_arms[suf].append((x_max, tx, ty, tz))

    detected: Dict[str, Tuple[float, float, float]] = {}
    for suf, wpos, sign in (("LF", wlf, 1.0), ("RF", wrf, -1.0)):
        arms = side_arms[suf]
        if not arms:
            continue
        max_reach = max(a[0] for a in arms)
        top_arms = [a for a in arms if a[0] >= max_reach - 0.035]
        if not top_arms:
            continue
        hi = max(top_arms, key=lambda a: a[2])
        lo = min(top_arms, key=lambda a: a[2])
        if (hi[2] - lo[2]) >= 0.04:
            # Midpoint of upper & lower wishbone outer balljoints minimizes max drift on both arms
            kp_x_abs = 0.5 * (hi[1] + lo[1])
            kp_z = 0.5 * (hi[3] + lo[3])
        else:
            kp_x_abs = float(np.mean([a[1] for a in top_arms]))
            kp_z = float(np.mean([a[3] for a in top_arms]))

        ax = abs(float(wpos[0]))
        dx = ax - kp_x_abs
        dz = kp_z - float(wpos[2])
        if 0.04 <= dx <= 0.24:
            dz = max(-0.10, min(0.08, dz))
            detected[suf] = (sign * (ax - dx), float(wpos[1]), float(wpos[2]) + dz)

    if "LF" in detected and "RF" not in detected:
        lx, ly, lz = detected["LF"]
        detected["RF"] = (-abs(lx), float(wrf[1]), lz - float(wlf[2]) + float(wrf[2]))
    elif "RF" in detected and "LF" not in detected:
        rx, ry, rz = detected["RF"]
        detected["LF"] = (abs(rx), float(wlf[1]), rz - float(wrf[2]) + float(wlf[2]))

    if "LF" in detected and "RF" in detected:
        return {"HUB_LF": detected["LF"], "HUB_RF": detected["RF"]}

    # 2. Fallback: AC1 suspensions.ini [FRONT] WBTYRE_TOP / WBTYRE_BOTTOM kingpin line at hub Y=0
    kp_dx = 0.065
    kp_dz = 0.0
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
    return {
        "HUB_LF": (lf_sign * max(0.25, abs(float(wlf[0])) - kp_dx), float(wlf[1]), float(wlf[2]) + kp_dz),
        "HUB_RF": (rf_sign * max(0.25, abs(float(wrf[0])) - kp_dx), float(wrf[1]), float(wrf[2]) + kp_dz),
    }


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

    # Compute true inboard front kingpin pivots (HUB_LF / HUB_RF) matching official AC EVO cars
    # (SF-25, 296 GT3, Giulia GTAm, RX-7 FD): HUB_LF/RF sits at the inboard steering axis while
    # SUSP_*/WHEEL_*/TYRE_*/DISC_* are children at local = (wheel_pos - kingpin_pos)!
    front_kingpins = compute_front_kingpin_positions(lod0_kn5, out.wheel_positions, susp_ini=susp_ini)
    out.kingpin_positions = dict(front_kingpins)

    # Build standard AC EVO exterior skeleton:
    # HUB_* -> SUSP_* (steering caliper/knuckle/brake duct), WHEEL_* (rim), TYRE_* (tyre), DISC_* (spinning rotor)!
    ident = np.eye(4, dtype=np.float32)
    ext_bones: List[Tuple[str, str, np.ndarray]] = [
        ("CAR_BODY", "", ident),
        ("MIRROR_1", "CAR_BODY", _translation_matrix((0.85, 0.90, 0.40))),
        ("MIRROR_2", "CAR_BODY", _translation_matrix((-0.85, 0.90, 0.40))),
    ]
    for suffix in ("LF", "RF", "LR", "RR"):
        wpos = out.wheel_positions[f"WHEEL_{suffix}"]
        hpos = front_kingpins.get(f"HUB_{suffix}", wpos)
        child_off = (wpos[0] - hpos[0], wpos[1] - hpos[1], wpos[2] - hpos[2])
        child_mat = _translation_matrix(child_off) if (abs(child_off[0]) > 1e-5 or abs(child_off[1]) > 1e-5 or abs(child_off[2]) > 1e-5) else ident
        ext_bones.append((f"HUB_{suffix}", "CAR_BODY", _translation_matrix(hpos)))
        ext_bones.append((f"SUSP_{suffix}", f"HUB_{suffix}", child_mat))
        ext_bones.append((f"WHEEL_{suffix}", f"HUB_{suffix}", child_mat))
        ext_bones.append((f"TYRE_{suffix}", f"HUB_{suffix}", child_mat))
        ext_bones.append((f"DISC_{suffix}", f"HUB_{suffix}", child_mat))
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
                if grp == "rim_lf":
                    pos, nrm, uv, tan4, idx = _transform_mesh_to_space(km, rim_lf_inv)
                    rlf_acc.add(batch_name, mat_path, pos, nrm, uv, tan4, idx)
                elif grp == "rim_rf":
                    pos, nrm, uv, tan4, idx = _transform_mesh_to_space(km, rim_rf_inv)
                    rrf_acc.add(batch_name, mat_path, pos, nrm, uv, tan4, idx)
                elif grp == "rim_lr":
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
                if mat_set.ext_light_mesh_mat_map:
                    toks_ext = _ancestor_tokens(km.node_path)
                    # Prefer exact leaf match before parent group (prevents body submeshes inheriting parent light!)
                    matched_light = mat_set.ext_light_mesh_mat_map.get(toks_ext[-1]) if toks_ext else None
                    if matched_light is None and len(toks_ext) >= 2:
                        cand_light = mat_set.ext_light_mesh_mat_map.get(toks_ext[-2])
                        if cand_light is not None and (len(idx) // 3) <= 4500:
                            matched_light = cand_light
                    if matched_light is not None:
                        eb_name, em_path = matched_light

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
                elif bone.startswith("SUSP_") and mat_cat != "caliper":
                    # Guard against inboard wishbone/tie-rod/cable arms stretching toward chassis centerline (|x| < 0.35):
                    # keep chassis-spanning arms anchored on CAR_BODY so they NEVER detach or swing when HUB_* steers!
                    if float(np.min(np.abs(pos[:, 0]))) < 0.35 and float(pos[:, 0].max() - pos[:, 0].min()) > 0.25:
                        bone = "CAR_BODY"

                if bone.startswith("DISC_") and eb_name != "EXT_DISC" and mat_cat == "disc":
                    eb_name = "EXT_DISC"
                ext_acc.add(eb_name, em_path, pos, nrm, uv, tan4, idx, bone_name=bone)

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
            for idx_b, (bname, bpar, bmat) in enumerate(ext_bones):
                if bname == hub_name:
                    nhpos = (float(bmat[3, 0]), float(bmat[3, 1]) + cy, float(bmat[3, 2]) + cz)
                    ext_bones[idx_b] = (bname, bpar, _translation_matrix(nhpos))
                    break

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
