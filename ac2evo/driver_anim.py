"""Analytical 2-bone IK seated driver pose & 201-frame steering animation generator for AC EVO.

Matches Kunos AC EVO's exact driver skeleton hierarchy (verified against driver_dummy_full_test.mesh
and official 0.10.0 ks_ferrari_296_gt3 / ks_ferrari_sf_25 / ks_toyota_supra_mkiv animations):
  - Row-vector matrix convention: p_world = p_local @ M_leaf @ ... @ M_root
  - Arm limb axis is local +X for both Left and Right arms (L1 = 0.277 m, L2 = 0.231..0.234 m)
  - steering_animation has 201 frames (f0..f200) at 30 fps with play_type = PulseAndReverse (1):
      f100 = 0 deg (straight ahead)
      f100 -> f200 = 0 -> +360 deg (turning right / clockwise from driver view)
      f100 -> f0   = 0 -> -360 deg (turning left  / counter-clockwise from driver view)
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

import numpy as np

from .proto_loader import get_message_class


# Exact Kunos AC EVO driver bone local rest offsets (from sdk.kspkg driver_dummy_full_test.mesh)
_T_ABDOM_LW = np.array([0.0, 0.100, -0.013], dtype=np.float64)
_T_ABDOM_UP = np.array([0.0, 0.117, 0.000], dtype=np.float64)
_T_CEST = np.array([0.0, 0.135, 0.000], dtype=np.float64)
_T_NECK = np.array([0.0, 0.178, 0.033], dtype=np.float64)
_T_HEAD = np.array([0.0, 0.072, 0.025], dtype=np.float64)

_T_L_SH = np.array([0.061, 0.079, 0.017], dtype=np.float64)
_T_R_SH = np.array([-0.061, 0.079, 0.017], dtype=np.float64)
_T_L_ARM = np.array([0.116, 0.010, 0.003], dtype=np.float64)
_T_R_ARM = np.array([0.116, -0.010, 0.003], dtype=np.float64)
_T_L_FORE = np.array([0.277, 0.000, 0.000], dtype=np.float64)
_T_R_FORE = np.array([0.277, -0.004, -0.002], dtype=np.float64)
_T_L_HAND = np.array([0.231, 0.000, 0.000], dtype=np.float64)
_T_R_HAND = np.array([0.234, -0.003, 0.003], dtype=np.float64)

_L1 = 0.277
_L2_L = 0.231
_L2_R = 0.234

# Exact steering-rim grip centerline in LeftHand / RightHand local bone space
# (measured directly on official ks_ferrari_sf_25 f100: LeftHand is the WRIST, palm sits +9.5cm along +X
# and 3.1cm inward toward the palm face so curled fingers & thumb wrap tightly around the rim tube!)
PALM_GRIP_LOCAL_L = np.array([0.095, -0.019, -0.031], dtype=np.float64)
PALM_GRIP_LOCAL_R = np.array([0.095, -0.019, 0.031], dtype=np.float64)


def _orthonormalize_rot3(raw: np.ndarray) -> np.ndarray:
    u, _, vt = np.linalg.svd(np.asarray(raw, dtype=np.float64))
    r = u @ vt
    if float(np.linalg.det(r)) < 0.0:
        u[:, -1] *= -1.0
        r = u @ vt
    return r


# Official Kunos AC EVO driver_dummy_full_test.mesh finger rest translations + closed-grip local rotations
# (derived from official ks_ferrari_sf_25 / ks_ferrari_296_gt3 f100 steering grip, cleanly SVD-orthonormalized)
_FINGER_GRIP_SPECS: List[Tuple[str, List[List[float]], List[float]]] = [
    # Left hand (thumb + 4 fingers curling in -Z / -Y around PALM_GRIP_LOCAL_L)
    ("LeftHandThumb1",  [[0.822, -0.444, -0.460], [0.239, 0.967, -0.507], [0.626, 0.286, 0.842]], [0.0186, -0.0362,  0.0129]),
    ("LeftHandThumb2",  [[0.880,  0.475,  0.016], [-0.475, 0.880, 0.000], [-0.014, -0.008, 1.000]], [0.0460,  0.0000,  0.0000]),
    ("LeftHandThumb3",  [[0.860,  0.510, -0.020], [-0.510, 0.860, 0.000], [0.017,  0.010, 1.000]], [0.0338,  0.0000,  0.0000]),
    ("LeftHandIndex1",  [[0.780,  0.040, -0.625], [0.610, 0.240,  0.755], [0.180, -0.970, 0.165]], [0.0996, -0.0291,  0.0162]),
    ("LeftHandIndex2",  [[0.423, -0.906,  0.000], [0.906, 0.423,  0.000], [0.000,  0.000, 1.000]], [0.0351,  0.0000,  0.0000]),
    ("LeftHandIndex3",  [[0.766, -0.643,  0.000], [0.643, 0.766,  0.000], [0.000,  0.000, 1.000]], [0.0253,  0.0000,  0.0000]),
    ("LeftHandMiddle1", [[0.680, -0.095, -0.727], [0.725, 0.180,  0.665], [0.088, -0.979, 0.185]], [0.0982, -0.0044,  0.0094]),
    ("LeftHandMiddle2", [[0.469, -0.883,  0.000], [0.883, 0.469,  0.000], [0.000,  0.000, 1.000]], [0.0410,  0.0000,  0.0000]),
    ("LeftHandMiddle3", [[0.819, -0.574,  0.000], [0.574, 0.819,  0.000], [0.000,  0.000, 1.000]], [0.0240,  0.0000,  0.0000]),
    ("LeftHandRing1",   [[0.580, -0.170, -0.797], [0.785, 0.145,  0.602], [0.025, -0.975, 0.220]], [0.0960,  0.0180,  0.0024]),
    ("LeftHandRing2",   [[0.469, -0.883,  0.000], [0.883, 0.469,  0.000], [0.000,  0.000, 1.000]], [0.0397,  0.0000,  0.0000]),
    ("LeftHandRing3",   [[0.819, -0.574,  0.000], [0.574, 0.819,  0.000], [0.000,  0.000, 1.000]], [0.0212,  0.0000,  0.0000]),
    ("LeftHandPinky1",  [[0.220, -0.450, -0.865], [0.915, 0.045,  0.400], [-0.055, -0.908, 0.415]], [0.0876,  0.0385, -0.0040]),
    ("LeftHandPinky2",  [[0.423, -0.906,  0.000], [0.906, 0.423,  0.000], [0.000,  0.000, 1.000]], [0.0375,  0.0000,  0.0000]),
    ("LeftHandPinky3",  [[0.819, -0.574,  0.000], [0.574, 0.819,  0.000], [0.000,  0.000, 1.000]], [0.0200,  0.0000,  0.0000]),
    # Right hand (mirror-symmetric thumb + 4 fingers curling in +Z / -Y around PALM_GRIP_LOCAL_R)
    ("RightHandThumb1",  [[0.860, -0.370,  0.345], [0.190, 0.860,  0.470], [-0.470, -0.340, 0.815]], [0.0185, -0.0324, -0.0112]),
    ("RightHandThumb2",  [[0.880,  0.475,  0.035], [-0.475, 0.880, 0.000], [-0.031, -0.017, 0.999]], [0.0460,  0.0000,  0.0000]),
    ("RightHandThumb3",  [[0.860,  0.510,  0.045], [-0.510, 0.860, 0.000], [-0.039, -0.023, 0.999]], [0.0338,  0.0000,  0.0000]),
    ("RightHandIndex1",  [[0.840,  0.030,  0.540], [0.510, 0.255, -0.820], [-0.155, 0.965, 0.210]], [0.0995, -0.0263, -0.0145]),
    ("RightHandIndex2",  [[0.423, -0.906,  0.000], [0.906, 0.423,  0.000], [0.000,  0.000, 1.000]], [0.0351,  0.0000,  0.0000]),
    ("RightHandIndex3",  [[0.766, -0.643,  0.000], [0.643, 0.766,  0.000], [0.000,  0.000, 1.000]], [0.0253,  0.0000,  0.0000]),
    ("RightHandMiddle1", [[0.760, -0.050,  0.648], [0.630, 0.235, -0.740], [-0.105, 0.970, 0.215]], [0.0981, -0.0041, -0.0087]),
    ("RightHandMiddle2", [[0.469, -0.883,  0.000], [0.883, 0.469,  0.000], [0.000,  0.000, 1.000]], [0.0410,  0.0000,  0.0000]),
    ("RightHandMiddle3", [[0.819, -0.574,  0.000], [0.574, 0.819,  0.000], [0.000,  0.000, 1.000]], [0.0240,  0.0000,  0.0000]),
    ("RightHandRing1",   [[0.690, -0.165,  0.705], [0.715, 0.210, -0.665], [-0.035, 0.964, 0.265]], [0.0960,  0.0159, -0.0027]),
    ("RightHandRing2",   [[0.469, -0.883,  0.000], [0.883, 0.469,  0.000], [0.000,  0.000, 1.000]], [0.0397,  0.0000,  0.0000]),
    ("RightHandRing3",   [[0.819, -0.574,  0.000], [0.574, 0.819,  0.000], [0.000,  0.000, 1.000]], [0.0212,  0.0000,  0.0000]),
    ("RightHandPinky1",  [[0.310, -0.425,  0.850], [0.945, 0.110, -0.305], [0.035,  0.898, 0.438]], [0.0877,  0.0342,  0.0029]),
    ("RightHandPinky2",  [[0.423, -0.906,  0.000], [0.906, 0.423,  0.000], [0.000,  0.000, 1.000]], [0.0375,  0.0000,  0.0000]),
    ("RightHandPinky3",  [[0.819, -0.574,  0.000], [0.574, 0.819,  0.000], [0.000,  0.000, 1.000]], [0.0200,  0.0000,  0.0000]),
]


def _norm(v: np.ndarray, fallback: Tuple[float, float, float] = (1.0, 0.0, 0.0)) -> np.ndarray:
    n = float(np.linalg.norm(v))
    if n < 1e-8 or not math.isfinite(n):
        return np.array(fallback, dtype=np.float64)
    return v / n


def _rot_x(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]], dtype=np.float64)


def _rot_y(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[c, 0.0, -s], [0.0, 1.0, 0.0], [s, 0.0, c]], dtype=np.float64)


def _rot_z(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[c, s, 0.0], [-s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)


def _make_m4(rot3: np.ndarray, trans: np.ndarray) -> np.ndarray:
    m = np.eye(4, dtype=np.float64)
    m[:3, :3] = rot3
    m[3, :3] = trans
    return m


def _basis_from_x_hint_z(x_axis: np.ndarray, z_hint: np.ndarray) -> np.ndarray:
    """Build a right-handed orthonormal 3x3 row-basis matrix with row0 = x_axis and row2 ~ z_hint."""
    ex = _norm(x_axis, (0.0, 0.0, 1.0))
    ey = np.cross(z_hint, ex)
    if float(np.linalg.norm(ey)) < 1e-5:
        alt = np.array([0.0, 1.0, 0.0], dtype=np.float64) if abs(ex[1]) < 0.8 else np.array([1.0, 0.0, 0.0], dtype=np.float64)
        ey = np.cross(alt, ex)
    ey = _norm(ey, (0.0, -1.0, 0.0))
    ez = _norm(np.cross(ex, ey), (1.0, 0.0, 0.0))
    return np.vstack([ex, ey, ez])


def _solve_2bone_ik(
    shoulder_pos: np.ndarray,
    target_wrist: np.ndarray,
    pole_pos: np.ndarray,
    l1: float,
    l2: float,
) -> Tuple[np.ndarray, np.ndarray]:
    """Return (elbow_pos, clamped_wrist_pos) in world coordinates."""
    vec = target_wrist - shoulder_pos
    dist = float(np.linalg.norm(vec))
    min_d = max(0.08, abs(l1 - l2) + 0.04)
    max_d = (l1 + l2) * 0.985
    dir_v = _norm(vec, (0.0, 0.0, 1.0))
    clamped_d = max(min_d, min(max_d, dist))
    wrist = shoulder_pos + dir_v * clamped_d

    # Law of cosines for shoulder angle
    cos_a = max(-1.0, min(1.0, (l1 * l1 + clamped_d * clamped_d - l2 * l2) / (2.0 * l1 * clamped_d)))
    sin_a = math.sqrt(max(0.0, 1.0 - cos_a * cos_a))

    # Pole vector projected perpendicular to dir_v points elbow outward & downward naturally
    pole_dir = pole_pos - shoulder_pos
    bend_dir = pole_dir - float(np.dot(pole_dir, dir_v)) * dir_v
    if float(np.linalg.norm(bend_dir)) < 1e-5:
        bend_dir = np.array([0.0, -1.0, 0.0], dtype=np.float64)
        bend_dir = bend_dir - float(np.dot(bend_dir, dir_v)) * dir_v
    bend_dir = _norm(bend_dir, (0.0, -1.0, 0.0))

    elbow = shoulder_pos + l1 * (cos_a * dir_v + sin_a * bend_dir)
    return elbow, wrist


def _write_frame(frame_msg, mat: np.ndarray) -> None:
    frame_msg.m00 = float(mat[0, 0]); frame_msg.m01 = float(mat[0, 1]); frame_msg.m02 = float(mat[0, 2]); frame_msg.m03 = float(mat[0, 3])
    frame_msg.m10 = float(mat[1, 0]); frame_msg.m11 = float(mat[1, 1]); frame_msg.m12 = float(mat[1, 2]); frame_msg.m13 = float(mat[1, 3])
    frame_msg.m20 = float(mat[2, 0]); frame_msg.m21 = float(mat[2, 1]); frame_msg.m22 = float(mat[2, 2]); frame_msg.m23 = float(mat[2, 3])
    frame_msg.m30 = float(mat[3, 0]); frame_msg.m31 = float(mat[3, 1]); frame_msg.m32 = float(mat[3, 2]); frame_msg.m33 = float(mat[3, 3])


def _extract_steer_frame(
    steer_matrix: np.ndarray,
    steer_radius_m: float,
    steer_rim_center: Optional[Tuple[float, float, float]] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]:
    """Return (rim_center, u_left, u_up, u_fwd, radius) of the steering wheel in car world space."""
    m = np.asarray(steer_matrix, dtype=np.float64)
    center = np.array(steer_rim_center, dtype=np.float64) if steer_rim_center is not None else m[3, :3].copy()
    # Extract column-axis u_fwd (pointing forward into dash, +Z in car space)
    u_fwd = _norm(m[2, :3], (0.0, -0.22, 0.975))
    if u_fwd[2] < 0.0:
        u_fwd = -u_fwd
    # Build clean wheel plane orthonormal axes: u_left points toward +X (car left), u_up points toward +Y (up)
    world_up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    u_left = _norm(np.cross(world_up, u_fwd), (1.0, 0.0, 0.0))
    if u_left[0] < 0.0:
        u_left = -u_left
    u_up = _norm(np.cross(u_fwd, u_left), (0.0, 1.0, 0.0))
    radius = max(0.098, min(0.185, float(steer_radius_m)))
    return center, u_left, u_up, u_fwd, radius


def _hand_wheel_angle_deg(frame_idx: int, total_frames: int = 201) -> float:
    """Compute effective gripping hand angle around the wheel for frame 0..200.

    Official AC EVO steering_animation convention:
      f100 = 0 deg (center)
      f100 -> f200 = 0 -> +360 deg (right turn / clockwise from driver)
      f100 -> f0   = 0 -> -360 deg (left turn / counter-clockwise from driver)
    Tracks wheel 1:1 through +/-135 deg, then smoothly transitions across +/-180..360 deg
    back to 0 deg at f0/f200 so arms never hyper-extend or snap on full-lock spins.
    """
    half = (total_frames - 1) * 0.5  # 100.0
    raw_deg = (frame_idx - half) * (360.0 / half)  # -360 .. +360
    abs_d = abs(raw_deg)
    sign = 1.0 if raw_deg >= 0.0 else -1.0
    if abs_d <= 135.0:
        return raw_deg
    # Smoothly ease from 135 deg at |raw|=135 -> 0 deg at |raw|=360
    t = (abs_d - 135.0) / (360.0 - 135.0)  # 0..1
    return sign * 135.0 * 0.5 * (1.0 + math.cos(math.pi * t))


def build_driver_animations(
    driver_eyes: Tuple[float, float, float],
    steer_matrix: np.ndarray,
    steer_radius_m: float = 0.155,
    steer_lock_deg: float = 450.0,
    steer_rim_center: Optional[Tuple[float, float, float]] = None,
) -> Tuple[bytes, bytes]:
    """Generate both (base_pose_bytes, steer_animation_bytes) aligned to the car's exact 3D steering wheel.

    Returns:
        (driver_position_animation_bytes, driver_steer_animation_bytes)
    """
    AnimData = get_message_class("AnimationData")
    w_center, u_left, u_up, u_fwd, radius = _extract_steer_frame(
        steer_matrix, steer_radius_m, steer_rim_center=steer_rim_center
    )

    # 1. Compute torso chain so shoulders sit ergonomically behind the steering wheel rim
    #    and helmet stays cleanly below roofline / aligned with driver_eyes.
    #    Upper-body chain (COG -> A_Hips -> A_Abdom_LW -> A_Abdom_UP -> A_CEST -> A_Neck -> A_Head):
    r_hips = _rot_x(-34.0)
    r_abd_lw = _rot_x(6.0)
    r_abd_up = _rot_x(14.0)
    r_cest = _rot_x(10.0)
    r_neck = _rot_x(4.0)
    r_head = np.array([[0.0, 0.98, 0.19], [0.0, -0.19, 0.98], [1.0, 0.0, 0.0]], dtype=np.float64)

    # Compute local torso chain relative to A_Hips = (0,0,0) so we can solve exact hip_pos
    m_hips_0 = _make_m4(r_hips, np.zeros(3))
    m_abd_lw = _make_m4(r_abd_lw, _T_ABDOM_LW)
    m_abd_up = _make_m4(r_abd_up, _T_ABDOM_UP)
    m_cest = _make_m4(r_cest, _T_CEST)
    m_neck = _make_m4(r_neck, _T_NECK)
    m_head = _make_m4(r_head, _T_HEAD)

    w_abd_lw_0 = m_abd_lw @ m_hips_0
    w_abd_up_0 = m_abd_up @ w_abd_lw_0
    w_cest_0 = m_cest @ w_abd_up_0
    w_head_0 = m_head @ m_neck @ w_cest_0

    # Shoulder mid-point offset relative to A_Hips (A_CEST + (0, 0.079, 0.017))
    sh_mid_rel = (np.array([0.0, 0.079, 0.017, 1.0]) @ w_cest_0)[:3]
    head_rel = w_head_0[3, :3]

    # Target shoulder midpoint: centered with wheel X, ~0.03m above rim center, ~0.44m behind rim center.
    # Because the WRIST sits ~7.5cm behind the gripped PALM, shoulder-to-wrist reach is ~0.37m (natural ~105 deg elbow bend).
    target_sh_x = float(w_center[0])
    target_sh_y = float(w_center[1]) + 0.03
    target_sh_z = float(w_center[2]) - 0.44

    # Also keep driver's head comfortably near driver_eyes height (never poking through low prototypes like 499P!)
    eye_y = float(driver_eyes[1])
    max_sh_y_from_eye = eye_y - float(head_rel[1] - sh_mid_rel[1]) - 0.02
    target_sh_y = min(target_sh_y, max_sh_y_from_eye)
    # Keep hips above car floor
    hip_pos = np.array([
        target_sh_x - float(sh_mid_rel[0]),
        max(0.08, target_sh_y - float(sh_mid_rel[1])),
        target_sh_z - float(sh_mid_rel[2]),
    ], dtype=np.float64)

    # Final torso world matrices
    m_cog = np.eye(4, dtype=np.float64)
    m_hips = _make_m4(r_hips, hip_pos)
    w_hips = m_hips @ m_cog
    w_abd_lw = m_abd_lw @ w_hips
    w_abd_up = m_abd_up @ w_abd_lw
    w_cest = m_cest @ w_abd_up

    # Shoulder base rotations (matching Kunos driver rig local frame)
    r_l_sh = _orthonormalize_rot3(np.array([[0.91, 0.05, 0.42], [0.04, 0.98, -0.21], [-0.42, 0.21, 0.89]], dtype=np.float64))
    r_r_sh = _orthonormalize_rot3(np.array([[-0.93, 0.05, 0.37], [0.02, -0.98, 0.18], [0.37, 0.18, 0.91]], dtype=np.float64))
    m_l_sh = _make_m4(r_l_sh, _T_L_SH)
    m_r_sh = _make_m4(r_r_sh, _T_R_SH)
    w_l_sh = m_l_sh @ w_cest
    w_r_sh = m_r_sh @ w_cest

    l_sh_world = (np.append(_T_L_ARM, 1.0) @ w_l_sh)[:3]
    r_sh_world = (np.append(_T_R_ARM, 1.0) @ w_r_sh)[:3]
    inv_w_l_sh_rot = w_l_sh[:3, :3].T
    inv_w_r_sh_rot = w_r_sh[:3, :3].T

    # Full 30-bone curled racing glove grip matching official ks_ferrari_sf_25 / ks_ferrari_296_gt3
    finger_tracks: List[Tuple[str, np.ndarray]] = [
        (bname, _make_m4(_orthonormalize_rot3(rot3), np.array(trans, dtype=np.float64)))
        for bname, rot3, trans in _FINGER_GRIP_SPECS
    ]

    def solve_arms_for_angle(angle_deg: float) -> Dict[str, np.ndarray]:
        rad = math.radians(angle_deg)
        c, s = math.cos(rad), math.sin(rad)
        # Exact 3D rim grip centerline points (9 o'clock for left palm, 3 o'clock for right palm)
        rim_radial_l = c * u_left + s * u_up
        l_rim_pt = w_center + radius * rim_radial_l
        r_rim_pt = w_center - radius * rim_radial_l

        # Natural elbow pole points: outward & downward relative to shoulders
        l_pole = l_sh_world + np.array([0.24, -0.34, 0.05], dtype=np.float64)
        r_pole = r_sh_world + np.array([-0.24, -0.34, 0.05], dtype=np.float64)

        # Pass 1: estimate hand orientation (row0 along approach+upward+forward matching SF-25/296 GT3,
        #         row2 pointing radially along rim_radial_l), back-solve exact WRIST target so PALM hits rim!
        l_hand_x = _norm(_norm(l_rim_pt - l_sh_world) * 0.55 + u_fwd * 0.65 + u_up * 0.36)
        r_hand_x = _norm(_norm(r_rim_pt - r_sh_world) * 0.55 + u_fwd * 0.65 + u_up * 0.36)
        w_l_hand_r = _basis_from_x_hint_z(l_hand_x, rim_radial_l)
        w_r_hand_r = _basis_from_x_hint_z(r_hand_x, rim_radial_l)

        l_wrist_target = l_rim_pt - (PALM_GRIP_LOCAL_L @ w_l_hand_r)
        r_wrist_target = r_rim_pt - (PALM_GRIP_LOCAL_R @ w_r_hand_r)
        l_elbow, l_wrist = _solve_2bone_ik(l_sh_world, l_wrist_target, l_pole, _L1, _L2_L)
        r_elbow, r_wrist = _solve_2bone_ik(r_sh_world, r_wrist_target, r_pole, _L1, _L2_R)

        # Pass 2: refine hand orientation smoothly toward solved forearm direction while locking PALM dead-on rim!
        l_fo_dir = _norm(l_wrist - l_elbow)
        r_fo_dir = _norm(r_wrist - r_elbow)
        l_hand_x = _norm(l_fo_dir * 0.55 + u_fwd * 0.55 + u_up * 0.22)
        r_hand_x = _norm(r_fo_dir * 0.55 + u_fwd * 0.55 + u_up * 0.22)
        w_l_hand_r = _basis_from_x_hint_z(l_hand_x, rim_radial_l)
        w_r_hand_r = _basis_from_x_hint_z(r_hand_x, rim_radial_l)

        l_wrist_target = l_rim_pt - (PALM_GRIP_LOCAL_L @ w_l_hand_r)
        r_wrist_target = r_rim_pt - (PALM_GRIP_LOCAL_R @ w_r_hand_r)
        l_elbow, l_wrist = _solve_2bone_ik(l_sh_world, l_wrist_target, l_pole, _L1, _L2_L)
        r_elbow, r_wrist = _solve_2bone_ik(r_sh_world, r_wrist_target, r_pole, _L1, _L2_R)

        # Final world bases for upper arm & forearm
        l_up_dir = _norm(l_elbow - l_sh_world)
        l_fo_dir = _norm(l_wrist - l_elbow)
        r_up_dir = _norm(r_elbow - r_sh_world)
        r_fo_dir = _norm(r_wrist - r_elbow)

        w_l_arm_r = _basis_from_x_hint_z(l_up_dir, _norm(-l_up_dir * 0.2 + u_up * 0.7 + u_fwd * 0.7))
        w_l_fore_r = _basis_from_x_hint_z(l_fo_dir, rim_radial_l)
        w_r_arm_r = _basis_from_x_hint_z(r_up_dir, _norm(r_up_dir * 0.2 + u_up * 0.7 + u_fwd * 0.7))
        w_r_fore_r = _basis_from_x_hint_z(r_fo_dir, rim_radial_l)

        # Convert world rotations back to local parent space (R_local = R_world @ R_parent^T)
        m_l_arm = _make_m4(w_l_arm_r @ inv_w_l_sh_rot, _T_L_ARM)
        m_l_fore = _make_m4(w_l_fore_r @ w_l_arm_r.T, _T_L_FORE)
        m_l_hand = _make_m4(w_l_hand_r @ w_l_fore_r.T, _T_L_HAND)

        m_r_arm = _make_m4(w_r_arm_r @ inv_w_r_sh_rot, _T_R_ARM)
        m_r_fore = _make_m4(w_r_fore_r @ w_r_arm_r.T, _T_R_FORE)
        m_r_hand = _make_m4(w_r_hand_r @ w_r_fore_r.T, _T_R_HAND)

        return {
            "LEFT_Shoulder": m_l_sh,
            "LeftArm": m_l_arm,
            "LeftForeArm": m_l_fore,
            "LeftHand": m_l_hand,
            "RIGHT_Shoulder": m_r_sh,
            "RightArm": m_r_arm,
            "RighttForeArm": m_r_fore,
            "RightHand": m_r_hand,
        }

    # 2. Build base_pose (driver_position.animation) using exact center frame (0 deg)
    center_arms = solve_arms_for_angle(0.0)
    l_upleg_rot = _orthonormalize_rot3(np.array([[-0.08, -0.44, 0.90], [0.39, 0.82, 0.43], [-0.92, 0.38, 0.10]], dtype=np.float64))
    l_leg_rot = _orthonormalize_rot3(np.array([[0.54, -0.84, 0.0], [0.84, 0.54, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64))
    r_upleg_rot = _orthonormalize_rot3(np.array([[-0.08, -0.43, 0.90], [0.22, 0.87, 0.44], [-0.97, 0.24, 0.02]], dtype=np.float64))
    r_leg_rot = _orthonormalize_rot3(np.array([[0.56, -0.83, 0.0], [0.83, 0.56, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64))

    base_bones: List[Tuple[str, np.ndarray]] = [
        ("COG", m_cog),
        ("A_Hips", m_hips),
        ("A_Abdom_LW", m_abd_lw),
        ("A_Abdom_UP", m_abd_up),
        ("A_CEST", m_cest),
        ("A_Neck", m_neck),
        ("A_Head", m_head),
        ("RIGHT_Shoulder", center_arms["RIGHT_Shoulder"]),
        ("RightArm", center_arms["RightArm"]),
        ("RighttForeArm", center_arms["RighttForeArm"]),
        ("RightHand", center_arms["RightHand"]),
        ("LEFT_Shoulder", center_arms["LEFT_Shoulder"]),
        ("LeftArm", center_arms["LeftArm"]),
        ("LeftForeArm", center_arms["LeftForeArm"]),
        ("LeftHand", center_arms["LeftHand"]),
        ("LeftUpLeg", _make_m4(l_upleg_rot, np.array([0.091, -0.067, 0.0]))),
        ("LeftLeg", _make_m4(l_leg_rot, np.array([0.407, 0.0, 0.0]))),
        ("RightUpLeg", _make_m4(r_upleg_rot, np.array([-0.091, -0.067, 0.0]))),
        ("RightLeg", _make_m4(r_leg_rot, np.array([0.407, 0.0, 0.0]))),
    ]
    base_bones.extend(finger_tracks)

    base_anim = AnimData()
    base_anim.importSettings.framesPerSecond = 30.0
    btake = base_anim.takes.add()
    btake.name = "Take 001"
    btake.framesPerSecond = 30.0
    for bname, mat in base_bones:
        tr = btake.tracks.add()
        tr.bone = bname
        for _ in range(2):
            _write_frame(tr.frames.add(), mat)

    # 3. Build 201-frame driver_steer.animation (arm tracks + shoulder tracks + curled finger grip)
    n_frames = 201
    steer_bone_order = [
        "RIGHT_Shoulder", "RightArm", "RighttForeArm", "RightHand",
        "LEFT_Shoulder", "LeftArm", "LeftForeArm", "LeftHand",
    ]
    per_bone_frames: Dict[str, List[np.ndarray]] = {bn: [] for bn in steer_bone_order}
    for fi in range(n_frames):
        ang = _hand_wheel_angle_deg(fi, n_frames)
        solved = solve_arms_for_angle(ang)
        for bn in steer_bone_order:
            per_bone_frames[bn].append(solved[bn])

    steer_anim = AnimData()
    steer_anim.importSettings.framesPerSecond = 30.0
    stake = steer_anim.takes.add()
    stake.name = "Take 001"
    stake.framesPerSecond = 30.0
    for bn in steer_bone_order:
        tr = stake.tracks.add()
        tr.bone = bn
        for mat in per_bone_frames[bn]:
            _write_frame(tr.frames.add(), mat)
    for fbn, fmat in finger_tracks:
        tr = stake.tracks.add()
        tr.bone = fbn
        for _ in range(n_frames):
            _write_frame(tr.frames.add(), fmat)

    return base_anim.SerializeToString(), steer_anim.SerializeToString()
