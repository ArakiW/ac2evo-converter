"""AC1 lights.ini & exterior light meshes -> AC EVO official VehicleLight & CarLightingSystemData converter.

Verified directly against official AC EVO 0.10.0 cars (ks_alfa_romeo_giulia_gtam,
ks_ferrari_296_gt3, ks_ferrari_f2004):
  FunctionMask1 (RGB, front Z >= 0 vs rear Z < 0 split automatically in shader):
    - R: Front = light_daylight,   Rear = light_rear (tail lights)
    - G: Front = light_lowbeam,    Rear = light_brake (brake lights)
    - B: Front = light_highbeam,   Rear = light_rainfog (rain/fog/F1 rear light)
  FunctionMask2 (RGB):
    - R: Front = lf/rf_indicator,  Rear = lr/rr_indicator (turn signals / hazard)
    - G: Rear  = light_reverse     (reverse lights)
    - B: Front = lf/rf_special,    Rear = lr/rr_special
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from .ac1_reader import Ac1CarPackage, Ac1Kn5, parse_vec3_str
from .proto_loader import get_message_class


@dataclass
class ExteriorLightSpec:
    node_name_upper: str
    material_id: int
    # (R, G, B) 0..255 channel masks for FunctionMask1 & FunctionMask2
    f1_rgb: Tuple[int, int, int] = (0, 0, 0)
    f2_rgb: Tuple[int, int, int] = (0, 0, 0)
    # Normalized linear RGB tint color for the dominant light role
    color_rgb: Tuple[float, float, float] = (1.0, 1.0, 1.0)
    role_tag: str = "head"
    is_front: bool = True


@dataclass
class ExteriorLightDiscovery:
    # NODE_NAME_UPPER -> ExteriorLightSpec
    mesh_specs: Dict[str, ExteriorLightSpec] = field(default_factory=dict)
    # Measured 3D positions for physical 3D spotlights in ActorData.car.lights
    front_left_pos: Optional[Tuple[float, float, float]] = None
    front_right_pos: Optional[Tuple[float, float, float]] = None
    rear_left_pos: Optional[Tuple[float, float, float]] = None
    rear_right_pos: Optional[Tuple[float, float, float]] = None
    rain_pos: Optional[Tuple[float, float, float]] = None
    has_front_lights: bool = False
    has_rear_lights: bool = False
    has_brake_lights: bool = False
    has_reverse_lights: bool = False
    has_rain_lights: bool = False
    has_indicators: bool = False


def _normalize_light_rgb(rgb: Tuple[float, float, float], fallback: Tuple[float, float, float]) -> Tuple[float, float, float]:
    peak = max(float(rgb[0]), float(rgb[1]), float(rgb[2]), 0.0)
    if peak < 1e-4:
        return fallback
    return (
        max(0.0, min(1.0, float(rgb[0]) / peak)),
        max(0.0, min(1.0, float(rgb[1]) / peak)),
        max(0.0, min(1.0, float(rgb[2]) / peak)),
    )


def _is_interior_or_ignored_path(tokens: List[str]) -> bool:
    for bad in (
        "COCKPIT_HR", "COCKPIT_LR", "INT_BASE", "INTERIOR", "STEER_HR", "STEER_LR",
        "STEER_BASE", "STEERING_WHEEL", "DRIVER:", "AC_CREW", "CREW_", "COLLIDER",
        "ARROW_", "NEEDLE", "DASH_", "DISPLAY", "LCD", "SPEEDO", "TACHO", "RPM_",
        "GAUGE", "DIAL", "WHEEL_", "RIM_",
    ):
        if any(bad in t for t in tokens):
            return True
    return False


def _merge_rgb_mask(a: Tuple[int, int, int], b: Tuple[int, int, int]) -> Tuple[int, int, int]:
    return (max(a[0], b[0]), max(a[1], b[1]), max(a[2], b[2]))


def discover_exterior_lights(
    car: Ac1CarPackage,
    kn5: Ac1Kn5,
) -> ExteriorLightDiscovery:
    """Discover all AC1 exterior lights (head, DRL, high, tail, brake, reverse, indicator, rain) + 3D positions."""
    out = ExteriorLightDiscovery()
    lights_ini = car.get_ini("lights.ini")

    # Index exterior KN5 meshes by uppercase node token -> list of (material_id, world_pts)
    node_meshes: Dict[str, List[Tuple[int, np.ndarray]]] = {}
    for km in kn5.meshes:
        if not km.visible or not km.renderable or len(km.positions) < 3 or len(km.indices) < 3:
            continue
        toks = [t.upper() for t in km.node_path.split("/") if t]
        if _is_interior_or_ignored_path(toks):
            continue
        m = km.world_matrix
        if not np.all(np.isfinite(m)) or not np.all(np.isfinite(km.positions)):
            continue
        pts = km.positions @ m[:3, :3] + m[3, :3]
        if not np.all(np.isfinite(pts)):
            continue
        # Register under both exact mesh name and parent group tokens (AC1 lights.ini often references parent node)
        for tok in set(toks[-2:]):
            node_meshes.setdefault(tok, []).append((km.material_id, pts))

    front_l_pts: List[np.ndarray] = []
    front_r_pts: List[np.ndarray] = []
    rear_l_pts: List[np.ndarray] = []
    rear_r_pts: List[np.ndarray] = []
    rain_pts: List[np.ndarray] = []

    def _register(
        tok_up: str,
        mat_id: int,
        pts: np.ndarray,
        f1: Tuple[int, int, int],
        f2: Tuple[int, int, int],
        col: Tuple[float, float, float],
        role_tag: str,
        is_front: bool,
    ) -> None:
        if tok_up in out.mesh_specs:
            prev = out.mesh_specs[tok_up]
            prev.f1_rgb = _merge_rgb_mask(prev.f1_rgb, f1)
            prev.f2_rgb = _merge_rgb_mask(prev.f2_rgb, f2)
            if role_tag not in prev.role_tag:
                prev.role_tag = f"{prev.role_tag}_{role_tag}"
        else:
            out.mesh_specs[tok_up] = ExteriorLightSpec(
                node_name_upper=tok_up,
                material_id=mat_id,
                f1_rgb=f1,
                f2_rgb=f2,
                color_rgb=col,
                role_tag=role_tag,
                is_front=is_front,
            )

        # Accumulate 3D physical light emitter coordinates
        if is_front and (f1[1] > 0 or f1[2] > 0 or f1[0] > 0):
            lp = pts[pts[:, 0] >= 0.0]
            rp = pts[pts[:, 0] < 0.0]
            if len(lp) > 0:
                front_l_pts.append(lp)
            if len(rp) > 0:
                front_r_pts.append(rp)
        elif not is_front:
            if f1[2] > 0 and f1[0] == 0 and f1[1] == 0:
                rain_pts.append(pts)
            elif f1[0] > 0 or f1[1] > 0:
                lp = pts[pts[:, 0] >= 0.0]
                rp = pts[pts[:, 0] < 0.0]
                if len(lp) > 0:
                    rear_l_pts.append(lp)
                if len(rp) > 0:
                    rear_r_pts.append(rp)

    # 1. Parse AC1 lights.ini sections ([LIGHT_*], [BRAKE_*], [REVERSE_*], [BLINKER_*])
    for sec_name, sec in lights_ini.items():
        su = sec_name.upper()
        if not any(su.startswith(p) for p in ("LIGHT_", "BRAKE_", "REVERSE_", "BLINKER_", "FOG_")):
            continue
        raw_name = (sec.get("NAME") or "").strip()
        if not raw_name:
            continue
        tok_up = raw_name.upper()
        matches = node_meshes.get(tok_up)
        if not matches:
            continue

        raw_col = parse_vec3_str(sec.get("COLOR"), (0.0, 0.0, 0.0))
        role_str = f"{su} {tok_up} {sec.get('ROLE', '').upper()}"
        all_pts = np.concatenate([p for _, p in matches], axis=0)
        cx = float(all_pts[:, 0].mean())
        cz = float(all_pts[:, 2].mean())
        is_front = cz >= 0.20

        # Check material/color signature (red vs amber vs white)
        nr, ng, nb = _normalize_light_rgb(raw_col, (1.0, 0.98, 0.94) if is_front else (1.0, 0.02, 0.01))
        is_amber = (nr > 0.7 and 0.18 <= ng <= 0.72 and nb < 0.25)

        if su.startswith("BRAKE_") or any(k in role_str for k in ("BRAKE", "STOP_LIGHT", "STOPLIGHT")):
            f1, f2 = (0, 255, 0), (0, 0, 0)
            col = _normalize_light_rgb(raw_col, (1.0, 0.02, 0.01))
            rtag = "brake"
            is_front = False
            out.has_brake_lights = True
        elif su.startswith("REVERSE_") or any(k in role_str for k in ("REVERSE", "RETROMARCIA", "BACKLIGHT")):
            f1, f2 = (0, 0, 0), (0, 255, 0)
            col = _normalize_light_rgb(raw_col, (1.0, 1.0, 1.0))
            rtag = "reverse"
            is_front = False
            out.has_reverse_lights = True
        elif su.startswith("BLINKER_") or any(k in role_str for k in ("TURN", "BLINK", "INDICAT", "FRECC", "HAZARD")) or is_amber:
            f1, f2 = (0, 0, 0), (255, 0, 0)
            col = _normalize_light_rgb(raw_col, (1.0, 0.30, 0.0))
            rtag = "ind_f" if is_front else "ind_r"
            out.has_indicators = True
        elif is_front:
            if any(k in role_str for k in ("DRL", "DAYLIGHT", "DAY_LIGHT", "POS_", "POSITION", "PARK")):
                f1, f2 = (255, 0, 0), (0, 0, 255)
                rtag = "drl"
            elif any(k in role_str for k in ("HIGHBEAM", "HIGH_BEAM", "ABBAGL")):
                f1, f2 = (0, 0, 255), (0, 0, 0)
                rtag = "high"
            elif any(k in role_str for k in ("LOWBEAM", "LOW_BEAM", "ANABBAGL")):
                f1, f2 = (0, 255, 0), (0, 0, 0)
                rtag = "low"
            else:
                # Standard AC1 headlight illuminates on both lowbeam & highbeam/flash!
                f1, f2 = (0, 255, 255), (0, 0, 0)
                rtag = "head"
            col = _normalize_light_rgb(raw_col, (1.0, 0.98, 0.94))
            out.has_front_lights = True
        else:
            # Rear [LIGHT_*]: distinguish rain/fog/F1 center light vs rear tail light
            if su.startswith("FOG_") or any(k in role_str for k in ("RAIN", "FOG", "F1_LIGHT", "REAR_LED")):
                f1, f2 = (0, 0, 255), (0, 0, 0)
                col = _normalize_light_rgb(raw_col, (1.0, 0.02, 0.01))
                rtag = "rain"
                out.has_rain_lights = True
            elif abs(cx) < 0.22 and (all_pts[:, 0].max() - all_pts[:, 0].min()) < 0.35 and not any(
                k in role_str for k in ("PLATE", "LICENSE", "TARGA", "THIRD", "3RD", "CENTRAL_BRAKE")
            ):
                # Single centered rear lamp (F1/LMP rain light or central rear fog)
                f1, f2 = (0, 0, 255), (0, 0, 0)
                col = _normalize_light_rgb(raw_col, (1.0, 0.02, 0.01))
                rtag = "rain"
                out.has_rain_lights = True
            else:
                f1, f2 = (255, 0, 0), (0, 0, 0)
                col = _normalize_light_rgb(raw_col, (1.0, 0.02, 0.01))
                rtag = "rear"
                out.has_rear_lights = True

        mat_id = matches[0][0]
        _register(tok_up, mat_id, all_pts, f1, f2, col, rtag, is_front)

    # 2. Heuristic fallback for cars with missing/sparse lights.ini: scan exterior light-named meshes
    if not out.mesh_specs:
        for km in kn5.meshes:
            if not km.visible or not km.renderable or len(km.positions) < 3 or len(km.indices) < 3:
                continue
            toks = [t.upper() for t in km.node_path.split("/") if t]
            if _is_interior_or_ignored_path(toks):
                continue
            mname = kn5.materials[km.material_id].name.lower() if 0 <= km.material_id < len(kn5.materials) else ""
            # Skip transparent glass covers over lights (keep the reflective lamp emitter inside)
            if any(g in mname for g in ("glass", "window", "lens_clear", "cover")):
                continue
            combined = f"{km.name.lower()} {mname}"
            if not any(k in combined for k in ("headlight", "taillight", "brakelight", "stoplight", "rearlight", "rainlight", "reverselight")):
                continue
            m = km.world_matrix
            if not np.all(np.isfinite(m)):
                continue
            pts = km.positions @ m[:3, :3] + m[3, :3]
            cz = float(pts[:, 2].mean())
            tok_up = km.name.upper()
            if "brake" in combined or "stop" in combined:
                _register(tok_up, km.material_id, pts, (255, 255, 0), (0, 0, 0), (1.0, 0.02, 0.01), "rear_brake", False)
                out.has_rear_lights = True
                out.has_brake_lights = True
            elif "reverse" in combined:
                _register(tok_up, km.material_id, pts, (0, 0, 0), (0, 255, 0), (1.0, 1.0, 1.0), "reverse", False)
                out.has_reverse_lights = True
            elif "rain" in combined:
                _register(tok_up, km.material_id, pts, (0, 0, 255), (0, 0, 0), (1.0, 0.02, 0.01), "rain", False)
                out.has_rain_lights = True
            elif cz >= 0.20:
                _register(tok_up, km.material_id, pts, (0, 255, 255), (0, 0, 0), (1.0, 0.98, 0.94), "head", True)
                out.has_front_lights = True
            else:
                _register(tok_up, km.material_id, pts, (255, 0, 0), (0, 0, 0), (1.0, 0.02, 0.01), "rear", False)
                out.has_rear_lights = True

    def _centroid(chunks: List[np.ndarray]) -> Optional[Tuple[float, float, float]]:
        if not chunks:
            return None
        pts = np.concatenate(chunks, axis=0)
        c = pts.mean(axis=0)
        return (float(c[0]), float(c[1]), float(c[2]))

    out.front_left_pos = _centroid(front_l_pts)
    out.front_right_pos = _centroid(front_r_pts)
    out.rear_left_pos = _centroid(rear_l_pts)
    out.rear_right_pos = _centroid(rear_r_pts)
    out.rain_pos = _centroid(rain_pts)
    return out


def build_car_lighting_system(
    lights_info: Optional[ExteriorLightDiscovery] = None,
    is_race_car: bool = False,
) -> bytes:
    """Build a complete official AC EVO 0.10.0 CarLightingSystemData (.carlightingsystem).

    Drives all 3 headlight stages (DRL/Off -> LowBeam+Rear -> HighBeam+LowBeam+Rear),
    brake lights, reverse lights, flashing, indicators/hazards, and blinking rain/pit lights.
    """
    LightSys = get_message_class("CarLightingSystemData")
    ls = LightSys()

    # Enum lookups from live descriptor
    sl_desc = LightSys.DESCRIPTOR.fields_by_name["main_lights"].message_type.fields_by_name["shared_lights"].message_type
    cat_vals = {v.name: v.number for v in sl_desc.fields_by_name["category"].enum_type.values}
    mp_desc = sl_desc.fields_by_name["materials_parameters"].message_type
    fn_vals = {v.name: v.number for v in mp_desc.fields_by_name["light_function"].enum_type.values}

    def add_mp(
        sl_msg,
        fn_name: str,
        intensity: float,
        emitter: float = 0.0,
        glass: float = 0.0,
        blinker_name: str = "",
    ) -> None:
        mp = sl_msg.materials_parameters.add()
        mp.light_function = fn_vals.get(fn_name, 0)
        mp.intensity_when_on = float(intensity)
        mp.emitter_intensity_on = float(emitter)
        mp.intensity_glass_when_on = float(glass)
        if blinker_name:
            mp.blinker_name = blinker_name
            mp.deprecated_can_blink = True
            if "200ms" in blinker_name:
                mp.deprecated_blink_duration_s_when_on = 0.2
                mp.deprecated_blink_duration_s_when_off = 0.2
            elif "300ms" in blinker_name:
                mp.deprecated_blink_duration_s_when_on = 0.3
                mp.deprecated_blink_duration_s_when_off = 0.3
            else:
                mp.deprecated_blink_duration_s_when_on = 0.5
                mp.deprecated_blink_duration_s_when_off = 0.5

    def add_group(container, cat_name: str, entries: List[Tuple[str, float, float, float, str]], auto_stop: float = 0.0) -> None:
        sl = container.shared_lights.add()
        sl.category = cat_vals.get(cat_name, 0)
        if auto_stop > 0.0:
            sl.auto_stop_time_s = float(auto_stop)
        for fn_name, inten, emit, gl, blk in entries:
            add_mp(sl, fn_name, inten, emit, gl, blk)

    # 3 standard AC EVO main_lights stages:
    #   Stage 0: Lights Off (DRL active, brake/flash/indicators/hazard work!)
    #   Stage 1: Low Beam + Rear Tail Lights
    #   Stage 2: High Beam + Low Beam + Rear Tail Lights
    for stage_idx in (0, 1, 2):
        ml = ls.main_lights.add()
        main_entries: List[Tuple[str, float, float, float, str]] = [
            ("CarLightingFunction_light_daylight", 3.5, 0.04, 0.25, ""),
            ("CarLightingFunction_light_lf_special", 3.5, 0.04, 0.25, ""),
            ("CarLightingFunction_light_rf_special", 3.5, 0.04, 0.25, ""),
        ]
        if stage_idx >= 1:
            main_entries.append(("CarLightingFunction_light_lowbeam", 8.0, 0.45, 0.55, ""))
            main_entries.append(("CarLightingFunction_light_rear", 2.5, 0.12, 0.25, ""))
        if stage_idx >= 2:
            main_entries.append(("CarLightingFunction_light_highbeam", 14.0, 1.00, 0.90, ""))
        add_group(ml, "CarLightingCategory_Main_Lights", main_entries)

        # Brake lights: drive BOTH light_brake (dedicated brake mesh) AND brighten light_rear if no separate brake mesh!
        has_dedicated_brake = bool(lights_info and lights_info.has_brake_lights)
        brake_entries = [("CarLightingFunction_light_brake", 22.0, 1.00, 2.50, "")]
        if not has_dedicated_brake:
            brake_entries.append(("CarLightingFunction_light_rear", 20.0, 1.00, 2.50, ""))
        add_group(ml, "CarLightingCategory_Brake_Lights", brake_entries)

        # Highbeam flash (200ms)
        flash_entries = [("CarLightingFunction_light_highbeam", 14.0, 1.00, 1.00, "ON_200ms_200ms")]
        if stage_idx == 0:
            flash_entries.append(("CarLightingFunction_light_lowbeam", 8.0, 0.40, 0.60, "ON_200ms_200ms"))
        add_group(ml, "CarLightingCategory_Flashing", flash_entries, auto_stop=1.0)

        # Indicators & Hazards (500ms blink)
        add_group(
            ml,
            "CarLightingCategory_Direction_Left_Light",
            [
                ("CarLightingFunction_light_lf_indicator", 8.0, 0.0, 0.80, "ON_500ms_500ms"),
                ("CarLightingFunction_light_lr_indicator", 8.0, 0.0, 0.80, "ON_500ms_500ms"),
            ],
        )
        add_group(
            ml,
            "CarLightingCategory_Direction_Right_Light",
            [
                ("CarLightingFunction_light_rf_indicator", 8.0, 0.0, 0.80, "ON_500ms_500ms"),
                ("CarLightingFunction_light_rr_indicator", 8.0, 0.0, 0.80, "ON_500ms_500ms"),
            ],
        )
        add_group(
            ml,
            "CarLightingCategory_Warning_Lights",
            [
                ("CarLightingFunction_light_lf_indicator", 8.0, 0.0, 0.80, "ON_500ms_500ms"),
                ("CarLightingFunction_light_rf_indicator", 8.0, 0.0, 0.80, "ON_500ms_500ms"),
                ("CarLightingFunction_light_lr_indicator", 8.0, 0.0, 0.80, "ON_500ms_500ms"),
                ("CarLightingFunction_light_rr_indicator", 8.0, 0.0, 0.80, "ON_500ms_500ms"),
            ],
        )

    # Shared lights (active across all headlight stages): Reverse & Rain/Fog lights
    add_group(
        ls.shared_main_lights,
        "CarLightingCategory_Reverse_Lights",
        [("CarLightingFunction_light_reverse", 8.0, 0.25, 0.50, "")],
    )
    add_group(
        ls.shared_main_lights,
        "CarLightingCategory_Rain_Lights",
        [("CarLightingFunction_light_rainfog", 12.0, 1.00, 0.60, "ON_300ms_300ms" if is_race_car else "")],
    )

    # Pit limiter blinking rain light on race/F1 cars
    if is_race_car or (lights_info and lights_info.has_rain_lights):
        add_group(
            ls.pit_limiter,
            "CarLightingCategory_Pit_Limiter",
            [("CarLightingFunction_light_rainfog", 12.0, 1.00, 0.60, "ON_200ms_200ms")],
        )

    # 19 official intensity filter speeds (indices 0..18 match CarLightingFunction enum)
    ls.intensity_filters.extend(
        [
            80.0, 80.0, 80.0, 80.0, 80.0, 60.0, 60.0,
            40.0, 40.0, 40.0, 40.0,
            40.0, 40.0, 40.0, 40.0,
            0.0, 0.0, 0.0, 0.0,
        ]
    )

    # Standard Kunos blinker definitions
    for bname, start_off, t_on, t_off in (
        ("ON_500ms_500ms", False, 0.5, 0.5),
        ("ON_200ms_200ms", False, 0.2, 0.2),
        ("OFF_200ms_200ms", True, 0.2, 0.2),
        ("ON_300ms_300ms", False, 0.3, 0.3),
    ):
        b = ls.blinkers.add()
        b.name = bname
        b.start_blinking_off = start_off
        b.blink_duration_s_when_on = t_on
        b.blink_duration_s_when_off = t_off

    return ls.SerializeToString()


def populate_actor_physical_lights(
    actor_car,
    lights_info: Optional[ExteriorLightDiscovery],
    bounds_min: Tuple[float, float, float],
    bounds_max: Tuple[float, float, float],
) -> None:
    """Populate ActorData.car.lights with accurate 3D physical emitters (front, rear, rain)."""
    bmin, bmax = bounds_min, bounds_max
    car_h = max(1.0, bmax[1] - bmin[1])

    l_desc = actor_car.DESCRIPTOR.fields_by_name["lights"].message_type
    loc_vals = {v.name: v.number for v in l_desc.fields_by_name["location"].enum_type.values}
    fn_vals = {v.name: v.number for v in l_desc.fields_by_name["light_functions"].enum_type.values}

    def _set_tf(t_msg, pos, rot) -> None:
        t_msg.position.x, t_msg.position.y, t_msg.position.z = float(pos[0]), float(pos[1]), float(pos[2])
        t_msg.rotation.x, t_msg.rotation.y, t_msg.rotation.z = float(rot[0]), float(rot[1]), float(rot[2])
        t_msg.scale.x, t_msg.scale.y, t_msg.scale.z = 1.0, 1.0, 1.0

    fl_pos = (lights_info.front_left_pos if lights_info and lights_info.front_left_pos else None) or (
        bmax[0] * 0.68, car_h * 0.48, bmax[2] - 0.04
    )
    fr_pos = (lights_info.front_right_pos if lights_info and lights_info.front_right_pos else None) or (
        bmin[0] * 0.68, car_h * 0.48, bmax[2] - 0.04
    )
    rl_pos = (lights_info.rear_left_pos if lights_info and lights_info.rear_left_pos else None) or (
        bmax[0] * 0.64, car_h * 0.56, bmin[2] + 0.04
    )
    rr_pos = (lights_info.rear_right_pos if lights_info and lights_info.rear_right_pos else None) or (
        bmin[0] * 0.64, car_h * 0.56, bmin[2] + 0.04
    )

    front_fns = [
        fn_vals.get("CarLightingFunction_light_daylight", 0),
        fn_vals.get("CarLightingFunction_light_lowbeam", 1),
        fn_vals.get("CarLightingFunction_light_highbeam", 2),
    ]
    rear_fns = [
        fn_vals.get("CarLightingFunction_light_rear", 3),
        fn_vals.get("CarLightingFunction_light_brake", 4),
    ]

    for dbg_name, loc_name, pos, rot, fns in (
        ("front left", "PhysicalLightType_FrontLeft", fl_pos, (-80.0, 0.0, 0.0), front_fns),
        ("front right", "PhysicalLightType_FrontRight", fr_pos, (-80.0, 0.0, 0.0), front_fns),
        ("rear left", "PhysicalLightType_RearLeft", rl_pos, (116.5, 0.0, -180.0), rear_fns),
        ("rear right", "PhysicalLightType_RearRight", rr_pos, (116.5, 0.0, -180.0), rear_fns),
    ):
        li = actor_car.lights.add()
        li.debug_name = dbg_name
        li.location = loc_vals.get(loc_name, 0)
        _set_tf(li.transform, pos, rot)
        for fn in fns:
            li.light_functions.append(fn)

    if lights_info and lights_info.rain_pos:
        rl = actor_car.lights.add()
        rl.debug_name = "rain light"
        rl.location = loc_vals.get("PhysicalLightType_Rain", 4)
        _set_tf(rl.transform, lights_info.rain_pos, (116.5, 0.0, -180.0))
        rl.light_functions.append(fn_vals.get("CarLightingFunction_light_rainfog", 5))
