"""AC1 car physics (data/ INI + LUT) -> AC EVO official physics protobufs converter."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .ac1_reader import Ac1CarPackage, parse_float_str, parse_int_str, parse_vec3_str
from .instruments_converter import parse_ac1_inline_or_file_lut
from .proto_loader import get_message_class
from .sdk_bridge import OfficialAssetCatalog, TyreCatalogEntry


# AC1 dynamic controller INPUT name -> AC EVO DynamicControllerStageData.Input enum value
_AC1_CTRL_INPUT_MAP: Dict[str, int] = {
    "BRAKE": 1,
    "GAS": 2,
    "LATG": 3,
    "LONG": 4,
    "STEER": 5,
    "SPEED_KMH": 6,
    "SPEEDKMH": 6,
    "SPEED": 6,
    "GEAR": 7,
    "SLIPANGLE_FRONT_AVG": 10,
    "SLIPANGLE_REAR_AVG": 11,
    "SLIPANGLE_FRONT_MAX": 12,
    "SLIPANGLE_REAR_MAX": 13,
    "OVERSTEER_FACTOR": 14,
    "REAR_SPEED_RATIO": 15,
    "STEER_DEG": 16,
    "CONST": 17,
    "RPMS": 18,
    "RPM": 18,
    "SLIPRATIO_FRONT_AVG": 25,
    "SLIPRATIO_REAR_AVG": 26,
    "SLIPRATIO_AVG": 26,
    "SLIPRATIO_FRONT_MAX": 27,
    "SLIPRATIO_REAR_MAX": 28,
    "SLIPRATIO_MAX": 28,
    "ERS_CHARGE": 31,
    "KERS_CHARGE": 31,
}


@dataclass
class ConvertedPhysics:
    files: Dict[str, bytes] = field(default_factory=dict)
    front_tyre: Optional[TyreCatalogEntry] = None
    rear_tyre: Optional[TyreCatalogEntry] = None
    wheelbase_m: float = 2.55
    cg_location: float = 0.50
    track_front_m: float = 1.50
    track_rear_m: float = 1.50
    base_y_front: float = -0.20
    base_y_rear: float = -0.20
    mass_kg: float = 1350.0
    max_power_hp: float = 250.0
    max_torque_nm: float = 300.0
    redline_rpm: int = 7500
    gear_count: int = 6
    traction_type: str = "RWD"   # RWD, FWD, AWD
    has_turbo: bool = False
    max_boost_bar: float = 0.0
    has_ers: bool = False
    has_drs: bool = False
    steer_lock_deg: float = 450.0
    is_h_shifter: bool = True
    fuel_max_l: float = 60.0
    graphics_offset: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    graphics_pitch_deg: float = 0.0
    driver_eyes: Tuple[float, float, float] = (0.33, 1.08, -0.20)
    performance_index: float = 10.0
    warnings: List[str] = field(default_factory=list)


def _set_v3(v3_msg, xyz: Tuple[float, float, float]) -> None:
    v3_msg.x = float(xyz[0])
    v3_msg.y = float(xyz[1])
    v3_msg.z = float(xyz[2])


def _make_curve_ex(points: List[Tuple[float, float]]) -> bytes:
    """Serialize a monotonic, finite, >=2-point CurveDataEx protobuf."""
    CurveEx = get_message_class("CurveDataEx")
    # 1. Drop any non-finite pairs
    valid = [(float(t), float(v)) for t, v in points if math.isfinite(float(t)) and math.isfinite(float(v))]
    # 2. Sort ascending by t and deduplicate identical t keys (keeping latest value)
    valid.sort(key=lambda p: p[0])
    dedup: List[Tuple[float, float]] = []
    for t, v in valid:
        if dedup and abs(t - dedup[-1][0]) < 1e-7:
            dedup[-1] = (t, v)
        else:
            dedup.append((t, v))
    # 3. Guarantee at least 2 strictly increasing points (AC1 aero LUTs often have 1 constant row)
    if not dedup:
        dedup = [(0.0, 0.0), (1.0, 0.0)]
    elif len(dedup) == 1:
        t0, v0 = dedup[0]
        span = 10.0 if abs(t0) < 1e4 else 1.0
        dedup = [(t0 - span, v0), (t0 + span, v0)]

    c = CurveEx()
    for t, val in dedup:
        pt = c.points.add()
        pt.t = t
        pt.value = val
    return c.SerializeToString()


def _parse_tyre_dimensions(tyres_ini: Dict[str, Dict[str, str]], section: str) -> Tuple[float, float, float]:
    sec = tyres_ini.get(section, {})
    w = parse_float_str(sec.get("WIDTH"), 0.225)
    r = parse_float_str(sec.get("RADIUS"), 0.315)
    rim_r = parse_float_str(sec.get("RIM_RADIUS"), r * 0.68)
    # Clamp sanity (allow wide F1 / LMP rear slicks up to 500 mm)
    w = max(0.145, min(0.500, w))
    r = max(0.24, min(0.42, r))
    rim_r = max(0.15, min(r - 0.03, rim_r))
    return (w, r, rim_r)


def match_car_tyres(
    car: Ac1CarPackage,
    catalog: OfficialAssetCatalog,
    front_rim_diam_m: Optional[float] = None,
    rear_rim_diam_m: Optional[float] = None,
) -> Tuple[TyreCatalogEntry, TyreCatalogEntry]:
    """Match AC1 front & rear tyres to the closest official AC EVO dry tyres (including F1 & GT3 slicks)."""
    tyres_ini = car.get_ini("tyres.ini")
    car_ini = car.get_ini("car.ini")
    fw, fr, frim = _parse_tyre_dimensions(tyres_ini, "FRONT")
    rw, rr, rrim = _parse_tyre_dimensions(tyres_ini, "REAR")
    # Prefer measured 3D rim bead-seat diameter (outer lip minus ~18mm flange) so tyre fits rim with zero gap
    if front_rim_diam_m is not None and 0.30 < front_rim_diam_m < 0.72:
        frim = max(0.15, min(fr - 0.025, (front_rim_diam_m - 0.018) * 0.5))
    if rear_rim_diam_m is not None and 0.30 < rear_rim_diam_m < 0.72:
        rrim = max(0.15, min(rr - 0.025, (rear_rim_diam_m - 0.018) * 0.5))

    screen_name = str(car.ui_info.get("name") or car_ini.get("INFO", {}).get("SCREEN_NAME") or "")
    tags_str = " ".join(str(t) for t in car.ui_info.get("tags", []))
    hint_str = f"{car.car_id} {screen_name} {car.ui_info.get('class', '')} {tags_str}".lower()
    is_f1 = any(k in hint_str for k in ("f1", "formula 1", "formula_1", "formula1", "open wheel", "openwheel", "grand prix"))
    is_race = is_f1 or any(
        k in hint_str
        for k in ("race", "gt3", "gt2", "gt4", "lmp", "lmh", "lmdh", "cup", "dtm", "slick", "formula")
    )
    pref_cat = "f1" if is_f1 else ("racing_slicks" if is_race else "road")
    front_tyre = catalog.match_tyre(fw, fr, frim, preferred_category=pref_cat)
    rear_tyre = catalog.match_tyre(rw, rr, rrim, preferred_category=pref_cat)
    return front_tyre, rear_tyre


def _build_suspension_geometry(
    susp_ini: Dict[str, Dict[str, str]],
    section: str,
    is_front: bool,
    warnings: List[str],
):
    SuspGeo = get_message_class("SuspensionGeometryData")
    g = SuspGeo()
    sec = susp_ini.get(section, {})
    stype = sec.get("TYPE", "DWB").upper()

    g.basic_data.hubMass = max(10.0, min(120.0, parse_float_str(sec.get("HUB_MASS"), 35.0)))
    g.basic_data.toeOutLinear = parse_float_str(sec.get("TOE_OUT"), 0.0)
    # AC1 STATIC_CAMBER is in degrees
    g.basic_data.staticCamber = parse_float_str(sec.get("STATIC_CAMBER"), -1.0)
    g.basic_data.rimOffset = parse_float_str(sec.get("RIM_OFFSET"), 0.0)

    if stype == "STRUT" and "STRUT_CAR" in sec:
        _set_v3(g.strut.carStrut, parse_vec3_str(sec.get("STRUT_CAR"), (0.14, 0.45, -0.05)))
        _set_v3(g.strut.tyreStrut, parse_vec3_str(sec.get("STRUT_TYRE"), (0.05, -0.14, 0.02)))
        _set_v3(g.strut.carBottomWBF, parse_vec3_str(sec.get("WBCAR_BOTTOM_FRONT"), (0.34, -0.14, 0.05)))
        _set_v3(g.strut.carBottomWBR, parse_vec3_str(sec.get("WBCAR_BOTTOM_REAR"), (0.34, -0.14, -0.25)))
        _set_v3(g.strut.tyreBottomWB, parse_vec3_str(sec.get("WBTYRE_BOTTOM"), (0.05, -0.14, 0.02)))
        _set_v3(g.strut.carSteer, parse_vec3_str(sec.get("WBCAR_STEER"), (0.34, -0.07, 0.12 if is_front else -0.12)))
        _set_v3(g.strut.tyreSteer, parse_vec3_str(sec.get("WBTYRE_STEER"), (0.05, -0.07, 0.12 if is_front else -0.12)))
    elif "WBCAR_TOP_FRONT" in sec and "WBCAR_BOTTOM_FRONT" in sec:
        _set_v3(g.dW_data.carTopFront, parse_vec3_str(sec.get("WBCAR_TOP_FRONT"), (0.38, 0.12, 0.16)))
        _set_v3(g.dW_data.carTopRear, parse_vec3_str(sec.get("WBCAR_TOP_REAR"), (0.38, 0.12, -0.16)))
        _set_v3(g.dW_data.tyreTop, parse_vec3_str(sec.get("WBTYRE_TOP"), (0.06, 0.14, 0.0)))
        _set_v3(g.dW_data.carBottomFront, parse_vec3_str(sec.get("WBCAR_BOTTOM_FRONT"), (0.42, -0.12, 0.20)))
        _set_v3(g.dW_data.carBottomRear, parse_vec3_str(sec.get("WBCAR_BOTTOM_REAR"), (0.42, -0.12, -0.20)))
        _set_v3(g.dW_data.tyreBottom, parse_vec3_str(sec.get("WBTYRE_BOTTOM"), (0.06, -0.12, 0.0)))
        _set_v3(g.dW_data.carSteer, parse_vec3_str(sec.get("WBCAR_STEER"), (0.40, -0.04, 0.14 if is_front else -0.14)))
        _set_v3(g.dW_data.tyreSteer, parse_vec3_str(sec.get("WBTYRE_STEER"), (0.06, -0.04, 0.14 if is_front else -0.14)))
    else:
        # Clean, stable Double Wishbone fallback geometry (prevents NaN suspension collapse for ML/AXLE/missing INI)
        if stype not in ("DWB", "DW", "STRUT"):
            warnings.append(f"Suspension {section} type {stype!r} mapped to stable Double Wishbone geometry.")
        _set_v3(g.dW_data.carTopFront, (0.38, 0.12, 0.16))
        _set_v3(g.dW_data.carTopRear, (0.38, 0.12, -0.16))
        _set_v3(g.dW_data.tyreTop, (0.06, 0.14, 0.0))
        _set_v3(g.dW_data.carBottomFront, (0.42, -0.12, 0.20))
        _set_v3(g.dW_data.carBottomRear, (0.42, -0.12, -0.20))
        _set_v3(g.dW_data.tyreBottom, (0.06, -0.12, 0.0))
        _set_v3(g.dW_data.carSteer, (0.40, -0.04, 0.14 if is_front else -0.14))
        _set_v3(g.dW_data.tyreSteer, (0.06, -0.04, 0.14 if is_front else -0.14))

    return g


def _build_coilover(susp_ini: Dict[str, Dict[str, str]], section: str, mass_kg: float):
    Coil = get_message_class("CoiloverData")
    c = Coil()
    sec = susp_ini.get(section, {})
    default_k = max(18000.0, min(140000.0, mass_kg * 26.0))
    spring_rate = parse_float_str(sec.get("SPRING_RATE"), default_k)
    spring_rate = max(12000.0, min(350000.0, spring_rate))
    c.springRate = spring_rate

    rod_len = parse_float_str(sec.get("ROD_LENGTH"), 0.08)
    bump_up = max(0.015, abs(parse_float_str(sec.get("BUMPSTOP_UP"), 0.05)))
    bump_dn = max(0.025, abs(parse_float_str(sec.get("BUMPSTOP_DN"), 0.065)))
    bump_rate = max(200.0, parse_float_str(sec.get("BUMP_STOP_RATE"), 50000.0) / 100.0)

    c.bumpStopUp.Range = bump_up
    c.bumpStopUp.Reference = 0.01
    c.bumpStopUp.Force = min(3000.0, max(300.0, bump_rate))
    c.bumpStopUp.Gamma = 1.8
    c.bumpStopUp.length = 0.025
    c.bumpStopUp.damping = 800.0

    c.bumpStopDown.Range = bump_dn
    c.bumpStopDown.Reference = 0.01
    c.bumpStopDown.Force = min(3000.0, max(400.0, bump_rate))
    c.bumpStopDown.Gamma = 1.5
    c.bumpStopDown.length = 0.025
    c.bumpStopDown.damping = 800.0

    c.collar_position = max(0.02, min(0.20, rod_len if rod_len > 0.01 else 0.08))

    d_bump = max(800.0, min(25000.0, parse_float_str(sec.get("DAMP_BUMP"), 3200.0)))
    d_reb = max(1000.0, min(30000.0, parse_float_str(sec.get("DAMP_REBOUND"), 4800.0)))
    d_fb = max(500.0, min(18000.0, parse_float_str(sec.get("DAMP_FAST_BUMP"), d_bump * 0.55)))
    d_fr = max(600.0, min(22000.0, parse_float_str(sec.get("DAMP_FAST_REBOUND"), d_reb * 0.55)))
    c.damper.slow.bump = d_bump
    c.damper.slow.rebound = d_reb
    c.damper.fast.bump = d_fb
    c.damper.fast.rebound = d_fr
    c.damper.fastThresholdBump = max(0.05, parse_float_str(sec.get("DAMP_FAST_BUMPTHRESHOLD"), 0.25))
    c.damper.fastThresholdRebound = max(0.05, parse_float_str(sec.get("DAMP_FAST_REBOUNDTHRESHOLD"), 0.25))
    return c


def convert_physics(
    car: Ac1CarPackage,
    catalog: OfficialAssetCatalog,
    body_bounds_min: Tuple[float, float, float],
    body_bounds_max: Tuple[float, float, float],
    wheel_positions: Dict[str, Tuple[float, float, float]],
    front_rim_diam_m: Optional[float] = None,
    rear_rim_diam_m: Optional[float] = None,
) -> ConvertedPhysics:
    """Convert AC1 data/*.ini & *.lut into complete official AC EVO physics files."""
    car_id = car.car_id
    data_root = f"content\\cars\\{car_id}\\data"
    out = ConvertedPhysics()

    car_ini = car.get_ini("car.ini")
    eng_ini = car.get_ini("engine.ini")
    drv_ini = car.get_ini("drivetrain.ini")
    susp_ini = car.get_ini("suspensions.ini")
    brk_ini = car.get_ini("brakes.ini")
    aero_ini = car.get_ini("aero.ini")
    tyres_ini = car.get_ini("tyres.ini")

    CarData = get_message_class("CarData")
    EngineData = get_message_class("EngineData")
    DrivetrainData = get_message_class("DrivetrainData")
    GearBoxData = get_message_class("GearBoxData")
    ClutchData = get_message_class("ClutchData")
    BrakesData = get_message_class("BrakesData")
    WingData = get_message_class("WingData")
    TurboData = get_message_class("TurboData")
    CarSetupData = get_message_class("CarSetupData")
    CarSetupDataLimits = get_message_class("CarSetupDataLimits")
    AiCarData = get_message_class("AiCarData")

    cd = CarData()

    # 1. General
    screen_name = (
        car.ui_info.get("name")
        or car_ini.get("INFO", {}).get("SCREEN_NAME")
        or car_id.replace("_", " ").title()
    )
    mass_kg = parse_float_str(car_ini.get("BASIC", {}).get("TOTALMASS"), 1350.0)
    mass_kg = max(450.0, min(3500.0, mass_kg))
    out.mass_kg = mass_kg

    fuel_init = max(10.0, parse_float_str(car_ini.get("FUEL", {}).get("FUEL"), 30.0))
    fuel_max = max(fuel_init, parse_float_str(car_ini.get("FUEL", {}).get("MAX_FUEL"), 60.0))
    out.fuel_max_l = fuel_max

    bw = max(1.3, min(2.4, body_bounds_max[0] - body_bounds_min[0]))
    bh = max(0.7, min(2.0, body_bounds_max[1] - body_bounds_min[1]))
    bl = max(2.8, min(6.0, body_bounds_max[2] - body_bounds_min[2]))
    inertia_vec = parse_vec3_str(car_ini.get("BASIC", {}).get("INERTIA"), (bw, bh, bl))

    cd.general.totalMass = mass_kg
    cd.general.screenName = screen_name
    _set_v3(cd.general.tankPosition, parse_vec3_str(car_ini.get("FUELTANK", {}).get("POSITION"), (0.0, -0.15, -1.1)))
    cd.general.fuel = fuel_init
    cd.general.maxFuel = fuel_max
    cd.general.kgPerLiter = 0.755
    _set_v3(cd.general.body_box_sizes, inertia_vec)
    cd.general.pickupFrontHeight = parse_float_str(car_ini.get("RIDE", {}).get("PICKUP_FRONT_HEIGHT"), -0.32)
    cd.general.pickupRearHeight = parse_float_str(car_ini.get("RIDE", {}).get("PICKUP_REAR_HEIGHT"), -0.32)
    cd.general.torsionalStiffness = 22000.0
    cd.general.torsionalDamping = 50.0

    # Graphics offset & pitch
    g_off = parse_vec3_str(car_ini.get("BASIC", {}).get("GRAPHICS_OFFSET"), (0.0, -0.45, 0.0))
    g_pitch = parse_float_str(car_ini.get("BASIC", {}).get("GRAPHICS_PITCH_ROTATION"), 0.0)
    out.graphics_offset = g_off
    out.graphics_pitch_deg = g_pitch
    _set_v3(cd.bodyMeshOffset.position, g_off)
    _set_v3(cd.bodyMeshOffset.rotation, (g_pitch, 0.0, 0.0))
    _set_v3(cd.bodyMeshOffset.scale, (1.0, 1.0, 1.0))

    # Driver eye position
    out.driver_eyes = parse_vec3_str(car_ini.get("GRAPHICS", {}).get("DRIVEREYES"), (0.33, 1.08, -0.20))

    # 2. Suspensions & Wheelbase / Track
    # Measure exact 3D wheel hub geometry from KN5 (authoritative visual wheel/brake/suspension reference!)
    kn5_wb = 2.55
    kn5_tf = 1.50
    kn5_tr = 1.50
    has_kn5_all4 = all(k in wheel_positions for k in ("WHEEL_LF", "WHEEL_RF", "WHEEL_LR", "WHEEL_RR"))
    if has_kn5_all4:
        kn5_wlf_z = 0.5 * (float(wheel_positions["WHEEL_LF"][2]) + float(wheel_positions["WHEEL_RF"][2]))
        kn5_wlr_z = 0.5 * (float(wheel_positions["WHEEL_LR"][2]) + float(wheel_positions["WHEEL_RR"][2]))
        kn5_wb = max(1.8, abs(kn5_wlf_z - kn5_wlr_z))
        kn5_tf = max(1.1, abs(float(wheel_positions["WHEEL_LF"][0]) - float(wheel_positions["WHEEL_RF"][0])))
        kn5_tr = max(1.1, abs(float(wheel_positions["WHEEL_LR"][0]) - float(wheel_positions["WHEEL_RR"][0])))
    else:
        kn5_wlf_z = None
        kn5_wlr_z = None
        if "WHEEL_LF" in wheel_positions and "WHEEL_LR" in wheel_positions:
            kn5_wb = max(1.8, abs(wheel_positions["WHEEL_LF"][2] - wheel_positions["WHEEL_LR"][2]))
        if "WHEEL_LF" in wheel_positions and "WHEEL_RF" in wheel_positions:
            kn5_tf = max(1.1, abs(wheel_positions["WHEEL_LF"][0] - wheel_positions["WHEEL_RF"][0]))
        if "WHEEL_LR" in wheel_positions and "WHEEL_RR" in wheel_positions:
            kn5_tr = max(1.1, abs(wheel_positions["WHEEL_LR"][0] - wheel_positions["WHEEL_RR"][0]))

    wb = parse_float_str(susp_ini.get("BASIC", {}).get("WHEELBASE"), kn5_wb)
    cg = parse_float_str(susp_ini.get("BASIC", {}).get("CG_LOCATION"), 0.48)
    cg = max(0.32, min(0.68, cg))
    tf = parse_float_str(susp_ini.get("FRONT", {}).get("TRACK"), kn5_tf)
    tr = parse_float_str(susp_ini.get("REAR", {}).get("TRACK"), kn5_tr)
    # Apply symmetric AC1 [GRAPHICS_OFFSETS] wheel offsets so wide-body stances match visual fenders
    gfx_off = susp_ini.get("GRAPHICS_OFFSETS", {})
    wlf_off = parse_float_str(gfx_off.get("WHEEL_LF"), 0.0)
    wrf_off = parse_float_str(gfx_off.get("WHEEL_RF"), 0.0)
    if wlf_off > 0.0 and wrf_off < 0.0:
        tf += 2.0 * min(0.10, (wlf_off - wrf_off) * 0.5)
    wlr_off = parse_float_str(gfx_off.get("WHEEL_LR"), 0.0)
    wrr_off = parse_float_str(gfx_off.get("WHEEL_RR"), 0.0)
    if wlr_off > 0.0 and wrr_off < 0.0:
        tr += 2.0 * min(0.12, (wlr_off - wrr_off) * 0.5)

    # Sync physics wheel hub X/Z coordinates to 3D exterior.mesh wheel positions whenever AC1 INI diverges > 1.5 cm!
    # (Fixes ACFL F1 2024 shared suspensions.ini dZ up to 7.7 cm, Ferrari 312T dZr=10.1 cm, GT3/Countach track offsets
    # so AC EVO in-game wheels, brake discs, calipers, and wishbones align to < 1 mm!)
    if has_kn5_all4 and kn5_wlf_z is not None and kn5_wlr_z is not None:
        if abs(wb - kn5_wb) > 0.015:
            wb = kn5_wb
        if abs(tf - kn5_tf) > 0.015:
            tf = kn5_tf
        if abs(tr - kn5_tr) > 0.015:
            tr = kn5_tr
        phys_zf = wb * (1.0 - cg)
        phys_zr = -wb * cg
        if max(abs((kn5_wlf_z + g_off[2]) - phys_zf), abs((kn5_wlr_z + g_off[2]) - phys_zr)) > 0.015:
            new_gz = float(phys_zf - kn5_wlf_z)
            g_off = (g_off[0], g_off[1], new_gz)
            out.graphics_offset = g_off
            _set_v3(cd.bodyMeshOffset.position, g_off)

    byf = parse_float_str(susp_ini.get("FRONT", {}).get("BASEY"), -0.20)
    byr = parse_float_str(susp_ini.get("REAR", {}).get("BASEY"), -0.20)

    out.wheelbase_m = wb
    out.cg_location = cg
    out.track_front_m = tf
    out.track_rear_m = tr
    out.base_y_front = byf
    out.base_y_rear = byr

    cd.suspensions.wheel_base = wb
    cd.suspensions.longitudinal_cg_location = cg
    cd.suspensions.base_y_front = byf
    cd.suspensions.base_y_rear = byr
    cd.suspensions.track_front = tf
    cd.suspensions.track_rear = tr
    cd.suspensions.damage.minVelocity = 40.0
    cd.suspensions.damage.gain = 0.0004
    cd.suspensions.damage.maxDamage = 0.05

    coil_f = _build_coilover(susp_ini, "FRONT", mass_kg)
    coil_r = _build_coilover(susp_ini, "REAR", mass_kg)
    susp_f = _build_suspension_geometry(susp_ini, "FRONT", True, out.warnings)
    susp_r = _build_suspension_geometry(susp_ini, "REAR", False, out.warnings)

    cd.suspensions.coilover_front.CopyFrom(coil_f)
    cd.suspensions.coilover_rear.CopyFrom(coil_r)
    cd.suspensions.suspension_geometry_front.CopyFrom(susp_f)
    cd.suspensions.suspension_geometry_rear.CopyFrom(susp_r)

    arb_f = max(0.0, parse_float_str(susp_ini.get("ARB", {}).get("FRONT"), 24000.0))
    arb_r = max(0.0, parse_float_str(susp_ini.get("ARB", {}).get("REAR"), 12000.0))
    cd.suspensions.arbFront.stiffness = arb_f
    cd.suspensions.arbRear.stiffness = arb_r

    cf_path = f"{data_root}\\{car_id}_front.coilover"
    cr_path = f"{data_root}\\{car_id}_rear.coilover"
    sf_path = f"{data_root}\\{car_id}_front.suspension"
    sr_path = f"{data_root}\\{car_id}_rear.suspension"
    cd.suspensions.coilover_front_path = cf_path
    cd.suspensions.coilover_rear_path = cr_path
    cd.suspensions.front_suspension_path = sf_path
    cd.suspensions.rear_suspension_path = sr_path
    out.files[cf_path] = coil_f.SerializeToString()
    out.files[cr_path] = coil_r.SerializeToString()
    out.files[sf_path] = susp_f.SerializeToString()
    out.files[sr_path] = susp_r.SerializeToString()

    # 3. Tyres (auto-matched to official AC EVO common tyres & tyre meshes, including F1/GT3 slicks)
    front_tyre, rear_tyre = match_car_tyres(
        car=car,
        catalog=catalog,
        front_rim_diam_m=front_rim_diam_m,
        rear_rim_diam_m=rear_rim_diam_m,
    )
    is_race = front_tyre.category in ("f1_2025", "f1_2026", "f1_2004", "racing_slicks") or any(
        k in (f"{car_id} {screen_name} {car.ui_info.get('class', '')} {' '.join(str(t) for t in car.ui_info.get('tags', []))}").lower()
        for k in ("race", "gt3", "gt2", "gt4", "lmp", "lmh", "f1", "formula", "cup", "slick")
    )
    out.front_tyre = front_tyre
    out.rear_tyre = rear_tyre
    cd.frontTyreCompounds.append(front_tyre.tyre_path)
    cd.rearTyreCompounds.append(rear_tyre.tyre_path)

    # 4. Engine & Torque Curve (+ Turbo if present)
    eng = EngineData()
    eng_data_sec = eng_ini.get("ENGINE_DATA", {})
    eng_hdr_sec = eng_ini.get("HEADER", {})
    power_lut_name = eng_hdr_sec.get("POWER_CURVE", "power.lut")
    power_pts = car.get_lut(power_lut_name) or car.get_lut("power.lut")
    if not power_pts:
        # Clean synthetic torque curve if power.lut absent
        power_pts = [(0, 120), (1000, 180), (2500, 240), (4500, 290), (6000, 285), (7200, 250), (7800, 200)]
        out.warnings.append("power.lut missing; synthesized default torque curve.")

    # Ensure monotonic sorted by RPM and positive low-RPM floor so launch/starter never stalls
    power_pts = sorted(power_pts, key=lambda p: p[0])
    if power_pts:
        first_pos_tq = next((v for _, v in power_pts if v > 10.0), 80.0)
        if power_pts[0][0] > 50.0:
            power_pts.insert(0, (0.0, max(40.0, first_pos_tq * 0.55)))
        elif power_pts[0][1] < 25.0:
            power_pts[0] = (power_pts[0][0], max(40.0, first_pos_tq * 0.55))
    rpm_min = max(500, parse_int_str(eng_data_sec.get("MINIMUM"), 850))
    rpm_lim = max(rpm_min + 2000, parse_int_str(eng_data_sec.get("LIMITER"), int(power_pts[-1][0])))
    out.redline_rpm = rpm_lim

    # Compute peak torque & HP for specs & PI
    max_tq = max(p[1] for p in power_pts) if power_pts else 280.0
    max_hp = max((p[0] * p[1]) / 7127.0 for p in power_pts) if power_pts else 250.0

    # Check AC1 turbos
    turbo_idx = 0
    total_boost = 0.0
    while f"TURBO_{turbo_idx}" in eng_ini:
        tsec = eng_ini[f"TURBO_{turbo_idx}"]
        t_max_b = max(0.0, parse_float_str(tsec.get("MAX_BOOST"), 0.8))
        t_wg = max(0.0, parse_float_str(tsec.get("WASTEGATE"), t_max_b))
        eff_boost = min(t_max_b, t_wg) if t_wg > 0 else t_max_b
        if eff_boost < 0.02:
            # Skip dummy/no-op AC1 TURBO sections (e.g., MAX_BOOST=1e-8 on NA GT3 mods)
            turbo_idx += 1
            continue
        t = TurboData()
        t.max_boost = t_max_b
        t.lag_UP = max(0.5, min(0.999, parse_float_str(tsec.get("LAG_UP"), 0.985)))
        t.lag_DN = max(0.5, min(0.999, parse_float_str(tsec.get("LAG_DN"), 0.98)))
        t.rpm_Ref = max(1500.0, parse_float_str(tsec.get("REFERENCE_RPM"), 3200.0))
        t.gamma_Rpm = max(0.5, parse_float_str(tsec.get("GAMMA"), 2.5))
        t.gamma_Gas = 1.0
        t.wastegate = t_wg
        t.nominal_Boost = eff_boost
        total_boost += eff_boost
        tpath = f"{data_root}\\{car_id}{turbo_idx}.turbo"
        out.files[tpath] = t.SerializeToString()
        eng.turbos.add().CopyFrom(t)
        eng.turbos_to_load.append(tpath)
        turbo_idx += 1

    if turbo_idx > 0 and total_boost > 0.05:
        out.has_turbo = True
        out.max_boost_bar = total_boost
        eng.max_turbo_boost = total_boost
        max_tq *= (1.0 + total_boost)
        max_hp *= (1.0 + total_boost)

    out.max_torque_nm = max_tq
    out.max_power_hp = max_hp

    # Read gearbox shift timings early so clutch/autoblip profiles match the gearbox
    gb_sec = drv_ini.get("GEARBOX", {})
    gear_up_ms = max(15.0, parse_float_str(gb_sec.get("CHANGE_UP_TIME"), 160.0))
    gear_dn_ms = max(20.0, parse_float_str(gb_sec.get("CHANGE_DN_TIME"), 190.0))
    is_h = parse_int_str(gb_sec.get("SUPPORTS_SHIFTER"), 1) != 0

    # Build curves (HEADER_POWER, coast, throttle, autoblip, upshift, downshift)
    # Verified directly against all 71 official AC EVO cars in content.kspkg:
    #   - throttle.curve:   BOTH axes on 0..100 scale (0..1 caps engine to 1% throttle -> ~0.001 HP!)
    #   - coast.curve:      positive idle-hold torque (+25..+45 Nm) below rpm_min, 0 near idle, negative above
    #   - up/downShift:     1.0 (engaged) -> 0.0 (disengaged during shift) -> 1.0 (re-engaged)
    #   - autoBlipProfile:  t axis in MILLISECONDS (0..250 ms), value 0..1
    power_curve_path = f"{data_root}\\HEADER_POWER.curve"
    coast_curve_path = f"{data_root}\\coast.curve"
    throttle_curve_path = f"{data_root}\\throttle.curve"
    autoblip_curve_path = f"{data_root}\\autoBlipProfile.curve"
    upshift_curve_path = f"{data_root}\\upShiftProfile.curve"
    downshift_curve_path = f"{data_root}\\downShiftProfile.curve"

    coast_ref = eng_ini.get("COAST_REF", {})
    coast_rpm = max(float(rpm_min) + 1200.0, min(float(rpm_lim), parse_float_str(coast_ref.get("RPM"), float(rpm_lim))))
    coast_tq = max(15.0, min(max_tq * 0.45, abs(parse_float_str(coast_ref.get("TORQUE"), max_tq * 0.16))))
    idle_hold_tq = max(25.0, min(60.0, max_tq * 0.10))
    idle_zero_rpm = float(rpm_min) + 180.0
    coast_start_rpm = idle_zero_rpm + 220.0
    mid_coast_rpm = 0.5 * (coast_start_rpm + coast_rpm)
    coast_pts = [
        (0.0, idle_hold_tq),
        (max(100.0, float(rpm_min) * 0.5), idle_hold_tq),
        (float(rpm_min), idle_hold_tq * 0.8),
        (idle_zero_rpm, 0.0),
        (coast_start_rpm, -coast_tq * 0.18),
        (mid_coast_rpm, -coast_tq * 0.55),
        (coast_rpm, -coast_tq),
        (float(rpm_lim + 1500), -coast_tq * 1.2),
    ]

    up_s = max(0.08, min(0.55, gear_up_ms / 1000.0))
    dn_s = max(0.08, min(0.65, gear_dn_ms / 1000.0))
    up_drop = min(0.04, up_s * 0.18)
    dn_drop = min(0.04, dn_s * 0.18)
    blip_hold_ms = max(60.0, min(220.0, gear_dn_ms * 0.72))
    blip_end_ms = max(blip_hold_ms + 30.0, min(300.0, gear_dn_ms * 0.98))

    out.files[power_curve_path] = _make_curve_ex(power_pts)
    out.files[coast_curve_path] = _make_curve_ex(coast_pts)
    out.files[throttle_curve_path] = _make_curve_ex([
        (0.0, 0.0), (20.0, 18.0), (40.0, 38.0), (60.0, 60.0), (80.0, 82.0), (100.0, 100.0)
    ])
    out.files[autoblip_curve_path] = _make_curve_ex([
        (0.0, 0.0), (18.0, 0.85), (blip_hold_ms, 0.75), (blip_end_ms, 0.0)
    ])
    out.files[upshift_curve_path] = _make_curve_ex([
        (0.0, 1.0), (up_drop, 0.0), (up_s * 0.80, 0.0), (up_s, 1.0)
    ])
    out.files[downshift_curve_path] = _make_curve_ex([
        (0.0, 1.0), (dn_drop, 0.0), (dn_s * 0.80, 0.0), (dn_s, 1.0)
    ])

    eng.inertia = max(0.04, min(0.5, parse_float_str(eng_data_sec.get("INERTIA"), 0.14)))
    eng.powerCurve = power_curve_path
    eng.coastCurve = coast_curve_path
    eng.throttleResponseCurve = throttle_curve_path
    eng.minimum = rpm_min
    eng.limiter = rpm_lim
    eng.limiterCycles = 16
    eng.nominal_rpm = float(rpm_lim)
    eng.starterEngineTorque = max(30.0, max_tq * 0.12)

    # Always populate default EngineMapData (powerMult=1.0, powerBased throttle model)
    emap = eng.maps.add()
    emap.powerMult = 1.0
    emap.consumptionMult = 1.0
    emap.throttleResponseCurve = throttle_curve_path
    emap.throttleGainKRPM = 1.0
    emap.throttleRefRPMMove = 0.5
    emap.type = 1  # ThrottleType.powerBased (renamed from cervone in 0.10.0)
    emap.throttling_factor = 0.5

    eng_path = f"{data_root}\\{car_id}.carengine"
    out.files[eng_path] = eng.SerializeToString()
    cd.engine.CopyFrom(eng)
    cd.engine_path = eng_path

    # 5. Drivetrain & Gearbox & Clutch
    drv = DrivetrainData()
    tr_str = drv_ini.get("TRACTION", {}).get("TYPE", "RWD").upper()
    diff_sec = drv_ini.get("DIFFERENTIAL", {})
    drv.differential_data.power = max(0.0, min(1.0, parse_float_str(diff_sec.get("POWER"), 0.25)))
    drv.differential_data.coast = max(0.0, min(1.0, parse_float_str(diff_sec.get("COAST"), 0.25)))
    drv.differential_data.preload = max(0.0, parse_float_str(diff_sec.get("PRELOAD"), 20.0))
    front_share = max(0.05, min(0.85, parse_float_str(drv_ini.get("AWD", {}).get("FRONT_SHARE"), 0.38)))

    if tr_str == "FWD":
        drv.tractionType = 1  # FWD
        out.traction_type = "FWD"
    elif tr_str in ("AWD", "AWD2", "4WD"):
        # FourWD (2) uses mechanical center/front/rear differentials without requiring electronic awd_clutches
        drv.tractionType = 2  # FourWD
        out.traction_type = "AWD"
        drv.differential_data.front_share = front_share
        drv.FourWD_differentials.frontDiff.power = 0.15
        drv.FourWD_differentials.frontDiff.coast = 0.10
        drv.FourWD_differentials.frontDiff.preload = 10.0
        drv.FourWD_differentials.rearDiff.power = drv.differential_data.power
        drv.FourWD_differentials.rearDiff.coast = drv.differential_data.coast
        drv.FourWD_differentials.rearDiff.preload = drv.differential_data.preload
        drv.FourWD_differentials.centerDiff.type = 4  # DifferentialType.EpicyclicLSD
        drv.FourWD_differentials.centerDiff.power = 0.35
        drv.FourWD_differentials.centerDiff.coast = 0.25
        drv.FourWD_differentials.centerDiff.preload = 20.0
        drv.FourWD_differentials.centerDiff.front_share = front_share
    else:
        drv.tractionType = 0  # RWD
        out.traction_type = "RWD"

    # Realistic driveline torsional compliance matching modern official AC EVO cars
    if is_race:
        drv.stiffness = 1500.0
        drv.damping_ratio = 0.25
        drv.max_torsion_deg = 6.0
        drv.non_linear_model = True
        drv.stiffness_mult = 3.0
    else:
        drv.stiffness = 650.0
        drv.damping_ratio = 0.15
        drv.max_torsion_deg = 13.0
        drv.non_linear_model = True
        drv.stiffness_mult = 3.0

    drv_path = f"{data_root}\\{car_id}.drivetrain"
    out.files[drv_path] = drv.SerializeToString()
    cd.drivetrain.CopyFrom(drv)
    cd.drivetrain_path = drv_path

    # Gearbox
    gb = GearBoxData()
    gsec = drv_ini.get("GEARS", {})
    gcount = max(4, min(8, parse_int_str(gsec.get("COUNT"), 6)))
    out.gear_count = gcount
    gb.gear_count = gcount
    default_ratios = [3.6, 2.35, 1.72, 1.31, 1.03, 0.84, 0.70, 0.60]
    fwd_ratios = [max(0.3, abs(parse_float_str(gsec.get(f"GEAR_{i}"), default_ratios[i - 1]))) for i in range(1, gcount + 1)]
    gear_1_ratio = fwd_ratios[0]
    rev_ratio = parse_float_str(gsec.get("GEAR_R"), -max(gear_1_ratio * 1.15, 3.4))
    rev_mag = abs(rev_ratio)
    # Guard against ultra-tall AC1 mod reverse ratios (e.g. Sauber F1 GEAR_R=-1.864 vs GEAR_1=2.445) that stall in reverse
    if rev_mag < max(gear_1_ratio * 1.05, 2.5):
        rev_mag = min(6.0, max(gear_1_ratio * 1.18, 2.8))
    rev_ratio = -rev_mag
    gr = gb.gears.add(); gr.name = "R"; gr.ratio = rev_ratio
    gn = gb.gears.add(); gn.name = "N"; gn.ratio = 0.0
    for i, ratio in enumerate(fwd_ratios, start=1):
        gg = gb.gears.add(); gg.name = str(i); gg.ratio = ratio
    gb.final_ratio = max(1.5, min(7.0, parse_float_str(gsec.get("FINAL"), 3.5)))

    gb.gear_up_time = gear_up_ms
    gb.gear_dn_time = gear_dn_ms
    out.is_h_shifter = is_h
    gb.is_shifter_supported = is_h
    dp_sec = drv_ini.get("DOWNSHIFT_PROTECTION", {})
    dp_overrev = max(400, min(1500, parse_int_str(dp_sec.get("OVERREV"), 600)))
    if not is_h:
        gb.auto_cut_off_time = min(80.0, gear_up_ms)
        gb.gas_cut_off_level = 0.25
        gb.has_dual_clutch = (gear_up_ms <= 55.0)
        gb.autoblip.isElectronic = True
        gb.downshift_protection.isActive = True
        gb.downshift_protection.overrev = dp_overrev
        # Never lock N/R out of paddle downshifts (lockN=True prevents shifting 1 -> N -> R!)
        gb.downshift_protection.lockN = False
    gb.valid_shift_rpm_window = max(800.0, min(2000.0, parse_float_str(gb_sec.get("VALID_SHIFT_RPM_WINDOW"), 1000.0)))
    gb.controls_window_gain = max(0.2, min(0.8, parse_float_str(gb_sec.get("CONTROLS_WINDOW_GAIN"), 0.4)))
    gb.gearbox_inertia = max(0.005, parse_float_str(gb_sec.get("INERTIA"), 0.02))
    gb.autoblip.profile = autoblip_curve_path
    gb.autoshifter.up = max(rpm_min + 1000, int(rpm_lim * 0.95))
    gb.autoshifter.slipThreshold = 0.95
    gb.autoshifter.gasCutoffTime = min(0.25, max(0.015, gear_up_ms / 1000.0))
    gb.damageRpmWindow = 100.0

    gb_path = f"{data_root}\\{car_id}.gearbox"
    out.files[gb_path] = gb.SerializeToString()
    cd.gearbox.CopyFrom(gb)
    cd.gearbox_path = gb_path

    # Clutch
    cl = ClutchData()
    cl_sec = drv_ini.get("CLUTCH", {})
    ac_sec = drv_ini.get("AUTOCLUTCH", {})
    cl.clutch_inertia = 0.02
    cl.clutch_max_torque = max(max_tq * 1.4, parse_float_str(cl_sec.get("MAX_TORQUE"), max_tq * 1.5))
    cl.autoclutch.upshiftProfile = upshift_curve_path
    cl.autoclutch.downShiftProfile = downshift_curve_path
    if not is_h:
        cl.autoclutch.forcedOn = True
        cl.autoclutch.useOnChanges = True
    ac_min = parse_int_str(ac_sec.get("MIN_RPM"), min(rpm_min, 2000))
    ac_max = parse_int_str(ac_sec.get("MAX_RPM"), max(ac_min + 1000, rpm_min + 1200))
    # Keep autoclutch engagement start at or below idle RPM so launching in 1st & Reverse never stalls/slips indefinitely
    ac_min = max(800, min(ac_min, rpm_min))
    ac_max = max(ac_min + 600, min(ac_max, max(ac_min + 1200, int(rpm_lim * 0.65))))
    cl.autoclutch.min_rpms = ac_min
    cl.autoclutch.max_rpms = ac_max
    cl_path = f"{data_root}\\{car_id}.clutch"
    out.files[cl_path] = cl.SerializeToString()
    cd.clutch.CopyFrom(cl)
    cd.clutch_path = cl_path

    # 6. Brakes
    brk = BrakesData()
    bsec = brk_ini.get("DATA", {})
    brk.totalTorque = max(1200.0, min(9000.0, parse_float_str(bsec.get("MAX_TORQUE"), mass_kg * 2.2)))
    bias_raw = parse_float_str(bsec.get("FRONT_SHARE"), 0.68)
    brk.frontBias = bias_raw * 100.0 if bias_raw <= 1.0 else bias_raw
    brk.frontBias = max(50.0, min(85.0, brk.frontBias))
    brk.handBrakeTorque = max(800.0, parse_float_str(bsec.get("HANDBRAKE_TORQUE"), 1600.0))
    brk.biasStep = 0.5
    brk_path = f"{data_root}\\{car_id}.brakesystem"
    out.files[brk_path] = brk.SerializeToString()
    cd.brakes.CopyFrom(brk)
    cd.brakes_path = brk_path

    # 7. Electronics (ABS) & Controls
    abs_s0 = cd.electronics.ABS.settings.add()
    abs_s0.minSlipRatio = -1.0; abs_s0.maxSlipRatio = -1.0; abs_s0.maxTorqueVariation = 0.7
    abs_s1 = cd.electronics.ABS.settings.add()
    abs_s1.minSlipRatio = 0.07; abs_s1.maxSlipRatio = 0.08; abs_s1.refSlipAngledeg = 8.0
    abs_s1.cutLevel = 0.3; abs_s1.maxTorqueVariation = 1.0
    cd.electronics.ABS.frequency = 25.0
    cd.electronics.ABS.channels = 2
    cd.electronics.ABS.minSpeedKmh = 20.0

    ctrl_sec = car_ini.get("CONTROLS", {})
    cd.controls.ffMult = max(0.5, min(4.0, parse_float_str(ctrl_sec.get("FFMULT"), 1.6)))
    cd.controls.steer_lock = max(180.0, min(900.0, abs(parse_float_str(ctrl_sec.get("STEER_LOCK"), 450.0))))
    out.steer_lock_deg = float(cd.controls.steer_lock)
    # Preserve steering sign matching front tie-rod z (verified 100% across all 71 official AC EVO cars:
    # front-steer rack carSteer.z > 0 -> steerRatio > 0; rear-steer rack carSteer.z < 0 -> steerRatio < 0)
    if susp_f.HasField("strut"):
        front_steer_z = susp_f.strut.carSteer.z + susp_f.strut.tyreSteer.z
    else:
        front_steer_z = susp_f.dW_data.carSteer.z + susp_f.dW_data.tyreSteer.z
    sr_raw = parse_float_str(ctrl_sec.get("STEER_RATIO"), 15.0)
    sr_mag = max(8.0, min(25.0, abs(sr_raw)))
    sr_sign = -1.0 if front_steer_z < -1e-5 else (1.0 if front_steer_z > 1e-5 else (-1.0 if sr_raw < 0 else 1.0))
    cd.controls.steerRatio = sr_sign * sr_mag
    cd.controls.linearSteerRodRatio = max(0.0005, min(0.01, abs(parse_float_str(ctrl_sec.get("LINEAR_STEER_ROD_RATIO"), 0.0022))))
    cd.controls.steerAssist = 1.0

    # Box collider (underbody skid block positioned safely above wheel contact patch)
    bc = cd.boxColliders.add()
    box_y = max(-0.28, min(byf, byr) - 0.05)
    _set_v3(bc.center, (0.0, box_y, 0.0))
    _set_v3(bc.size, (bw * 0.85, 0.10, bl * 0.78))

    # 8. Aero Wings
    cd.aero.slip_gain_mult = 1.0
    cd.aero.speed_factor_mult = 2.0
    w_idx = 0
    while f"WING_{w_idx}" in aero_ini:
        wsec = aero_ini[f"WING_{w_idx}"]
        w = WingData()
        w.name = wsec.get("NAME", f"WING_{w_idx}")
        w.chord = max(0.05, parse_float_str(wsec.get("CHORD"), 1.0))
        w.span = max(0.05, parse_float_str(wsec.get("SPAN"), bw))
        _set_v3(w.position, parse_vec3_str(wsec.get("POSITION"), (0.0, 0.1, 0.0)))
        w.cd_gain = parse_float_str(wsec.get("CD_GAIN"), 1.0)
        w.cl_gain = parse_float_str(wsec.get("CL_GAIN"), 1.0)
        w.angle = parse_float_str(wsec.get("ANGLE"), 0.0)
        w.yaw_gain = parse_float_str(wsec.get("YAW_CL_GAIN"), 0.0)

        cl_lut_name = wsec.get("LUT_AOA_CL", "")
        cd_lut_name = wsec.get("LUT_AOA_CD", "")
        cl_pts = car.get_lut(cl_lut_name) if cl_lut_name else []
        cd_pts = car.get_lut(cd_lut_name) if cd_lut_name else []
        if not cl_pts:
            cl_pts = [(-10.0, 0.0), (0.0, 0.05), (10.0, 0.15)]
        if not cd_pts:
            cd_pts = [(-10.0, 0.32), (0.0, 0.30 if w_idx == 0 else 0.04), (10.0, 0.35)]
        cl_path = f"{data_root}\\wing_{w_idx}_AOA_CL.curve"
        cd_path = f"{data_root}\\wing_{w_idx}_AOA_CD.curve"
        out.files[cl_path] = _make_curve_ex(cl_pts)
        out.files[cd_path] = _make_curve_ex(cd_pts)
        w.lutAOA_CL = cl_path
        w.lutAOA_CD = cd_path
        w.damage_CD.extend([0.005, 0.005, 0.005, 0.005])
        w.damage_CL.extend([0.0, 0.0, 0.0, 0.0])

        wpath = f"{data_root}\\{car_id}{w_idx}.wing"
        out.files[wpath] = w.SerializeToString()
        cd.aero.wings.add().CopyFrom(w)
        cd.aero.wings_path.append(wpath)
        w_idx += 1

    if w_idx == 0:
        # Default body drag wing so car has realistic top speed
        w = WingData()
        w.name = "BODY"
        w.chord = 1.0
        w.span = bw
        _set_v3(w.position, (0.0, 0.2, 0.0))
        w.cd_gain = 1.0; w.cl_gain = 1.0; w.angle = 0.0
        cl_path = f"{data_root}\\wing_body_AOA_CL.curve"
        cd_path = f"{data_root}\\wing_body_AOA_CD.curve"
        out.files[cl_path] = _make_curve_ex([(-5.0, 0.0), (0.0, 0.02), (10.0, 0.08)])
        out.files[cd_path] = _make_curve_ex([(-5.0, 0.34), (0.0, 0.32), (10.0, 0.38)])
        w.lutAOA_CL = cl_path
        w.lutAOA_CD = cd_path
        w.damage_CD.extend([0.005, 0.005, 0.01, 0.01])
        w.damage_CL.extend([0.0, 0.0, 0.0, 0.0])
        wpath = f"{data_root}\\{car_id}0.wing"
        out.files[wpath] = w.SerializeToString()
        cd.aero.wings.add().CopyFrom(w)
        cd.aero.wings_path.append(wpath)

    # 8b. DRS (AC1 drs.ini -> CarData.drs with ignore_zones=True so DRS works on all tracks & Free Roam)
    drs_ini = car.get_ini("drs.ini")
    if drs_ini:
        num_wings = len(cd.aero.wings)
        drs_count = 0
        for sec_name, dsec in drs_ini.items():
            su = sec_name.upper().strip()
            if not su.startswith("WING_"):
                continue
            try:
                wing_idx = int(su.split("_", 1)[1])
            except ValueError:
                continue
            if not (0 <= wing_idx < num_wings):
                continue
            wc = cd.drs.wing_connections.add()
            wc.connected_wing = wing_idx
            mode_str = (dsec.get("MODE") or "EFFECT").strip().upper()
            if mode_str == "ANGLE":
                ang = parse_float_str(dsec.get("ANGLE"), 0.0)
                if abs(ang) > 60.0:
                    ang = 0.0
                wc.mode = 1  # UseAngle
                wc.angle = ang
            else:
                eff = parse_float_str(dsec.get("EFFECT"), 0.25)
                # Guard against AC1 mod bugs like EFFECT=200 (multiplier > 1.0 would increase drag instead of reducing it)
                if not (0.0 <= eff <= 1.0):
                    eff = 0.25
                wc.mode = 0  # UseEffect
                wc.effect = eff
            drs_count += 1
        if drs_count > 0:
            cd.drs.ignore_zones = True
            out.has_drs = True

    # 8c. Hybrid ERS / KERS (AC1 ers.ini / kers.ini + ctrl_ers_*.ini -> CarData.ers & CarData.performance_modes)
    ers_ini = car.get_ini("ers.ini")
    kers_ini = car.get_ini("kers.ini") if not ers_ini else {}
    ers_def_ctrl_idx = 0
    ers_ctrl_names: List[str] = []

    if ers_ini or kers_ini:
        is_ers = bool(ers_ini)
        kin_sec = ers_ini.get("KINETIC", {}) if is_ers else kers_ini.get("KERS", {})
        heat_sec = ers_ini.get("HEAT", {}) if is_ers else {}
        front_sec = ers_ini.get("FRONT_MOTORS", {}) if is_ers else {}
        cockpit_sec = ers_ini.get("COCKPIT_CONTROLS", {}) if is_ers else {}

        tq_pts = parse_ac1_inline_or_file_lut(car, kin_sec.get("TORQUE_CURVE", ""))
        if not tq_pts:
            tq_pts = car.get_lut("ers_torque.lut") or car.get_lut("kers_torque.lut")
        if tq_pts:
            # Ensure positive torque magnitudes across RPM range
            tq_pts = [(max(0.0, r), max(0.0, v)) for r, v in tq_pts]
            peak_ers_kw = max((r * v / 9549.3 for r, v in tq_pts if r > 0 and v > 0), default=120.0)
            peak_ers_kw = max(30.0, min(600.0, peak_ers_kw))

            coast_pts = parse_ac1_inline_or_file_lut(car, kin_sec.get("COAST_CURVE", ""))
            if not coast_pts:
                coast_pts = car.get_lut("ers_coast_torque.lut") or car.get_lut("kers_torque_coast.lut")
            if not coast_pts:
                coast_pts = [(r, max(10.0, v * 0.65)) for r, v in tq_pts]
            else:
                coast_pts = [(max(0.0, r), abs(v)) for r, v in coast_pts]

            kers_dir = f"{data_root}\\kers"
            tq_path = f"{kers_dir}\\ers_torque.curve"
            coast_path = f"{kers_dir}\\ers_coast.curve"
            out.files[tq_path] = _make_curve_ex(tq_pts)
            out.files[coast_path] = _make_curve_ex(coast_pts)

            # Shared regen & reverse/neutral gear-gate curves (matches Kunos SF-25 so ERS never fights Reverse!)
            regen_gas_path = f"{kers_dir}\\regen_gas.curve"
            regen_brk_path = f"{kers_dir}\\regen_brake.curve"
            gear_gate_path = f"{kers_dir}\\ers_gear_gate.curve"
            out.files[regen_gas_path] = _make_curve_ex([(0.0, -0.2), (0.01, -0.2), (0.02, 0.0), (1.0, 0.0)])
            out.files[regen_brk_path] = _make_curve_ex([(0.0, 1.0), (0.15, 1.0), (0.4, 5.0)])
            out.files[gear_gate_path] = _make_curve_ex([(-1.0, 0.0), (0.0, 0.0), (1.0, 1.0), (8.0, 1.0)])

            def _convert_ctrl_ini(
                ctrl_ini: Dict[str, Dict[str, str]],
                tag: str,
                fallback_name: str,
                ensure_regen: bool = True,
            ):
                DynCtrl = get_message_class("DynamicControllerData")
                dc = DynCtrl()
                cname = (ctrl_ini.get("HEADER", {}).get("NAME") or fallback_name).strip()
                dc.name = cname[:24] or fallback_name
                has_neg_stage = False
                has_gear_stage = False
                si = 0
                while f"CONTROLLER_{si}" in ctrl_ini:
                    csec = ctrl_ini[f"CONTROLLER_{si}"]
                    in_str = (csec.get("INPUT") or "").strip().upper()
                    in_enum = _AC1_CTRL_INPUT_MAP.get(in_str, 0)
                    lut_pts = parse_ac1_inline_or_file_lut(car, csec.get("LUT", ""))
                    if in_enum > 0 and lut_pts:
                        st = dc.stages.add()
                        st.inputVar = in_enum
                        comb = (csec.get("COMBINATOR") or "ADD").strip().upper()
                        st.combinatorMode = 2 if comb == "MULT" else 1
                        st_path = f"{kers_dir}\\ctrl_{tag}_s{si}.curve"
                        out.files[st_path] = _make_curve_ex(lut_pts)
                        st.lut = st_path
                        st.filterGain = max(0.0, min(0.995, parse_float_str(csec.get("FILTER"), 0.96)))
                        up_lim = parse_float_str(csec.get("UP_LIMIT"), 1.0)
                        dn_lim = parse_float_str(csec.get("DOWN_LIMIT"), 0.0)
                        st.upLimit = max(up_lim, dn_lim)
                        st.downLimit = min(up_lim, dn_lim)
                        if st.downLimit < -0.05 or any(v < -0.05 for _, v in lut_pts):
                            has_neg_stage = True
                        if in_enum == 7:
                            has_gear_stage = True
                    si += 1

                if not dc.stages:
                    # Fallback gas-based deployment stage
                    st = dc.stages.add()
                    st.inputVar = 2  # Gas
                    st.combinatorMode = 1  # Add
                    st_path = f"{kers_dir}\\ctrl_{tag}_gas.curve"
                    out.files[st_path] = _make_curve_ex([(0.05, 0.0), (0.3, 0.3), (1.0, 1.0)])
                    st.lut = st_path
                    st.filterGain = 0.96
                    st.upLimit = 1.0
                    st.downLimit = -1.0

                added_regen = False
                if ensure_regen and not has_neg_stage:
                    # Append Kunos coast/brake harvesting stages so ERS battery recharges under braking
                    sg = dc.stages.add()
                    sg.inputVar = 2  # Gas
                    sg.combinatorMode = 1  # Add
                    sg.lut = regen_gas_path
                    sg.filterGain = 0.96
                    sg.upLimit = 1.0
                    sg.downLimit = -1.0

                    sb = dc.stages.add()
                    sb.inputVar = 1  # Brake
                    sb.combinatorMode = 2  # Mult
                    sb.lut = regen_brk_path
                    sb.filterGain = 0.0
                    sb.upLimit = 1.0
                    sb.downLimit = -1.0
                    added_regen = True

                if (not has_gear_stage) or added_regen:
                    # Gate ERS deployment & regen to 0 in Reverse (-1) and Neutral (0) so ERS never opposes Reverse!
                    sgear = dc.stages.add()
                    sgear.inputVar = 7  # Gear
                    sgear.combinatorMode = 2  # Mult
                    sgear.lut = gear_gate_path
                    sgear.filterGain = 0.0
                    sgear.upLimit = 1.0
                    sgear.downLimit = -1.0

                return dc

            # Load rear ERS/KERS controllers
            rear_ctrls = []
            if is_ers:
                ci = 0
                while True:
                    cini = car.get_ini(f"ctrl_ers_{ci}.ini")
                    if not cini:
                        break
                    rear_ctrls.append(_convert_ctrl_ini(cini, f"r{ci}", f"MODE {ci + 1}"))
                    ci += 1
            else:
                k_ctrl_name = (kin_sec.get("CONTROLLER") or "controller_kers.ini").strip()
                k_cini = car.get_ini(k_ctrl_name) if k_ctrl_name else {}
                if k_cini:
                    rear_ctrls.append(_convert_ctrl_ini(k_cini, "k0", "RACE"))

            if not rear_ctrls:
                # Synthesize PUSH + CHARGE modes for button-only KERS cars
                rear_ctrls.append(_convert_ctrl_ini({"HEADER": {"NAME": "PUSH"}}, "syn0", "PUSH"))
                chg_ini = {
                    "HEADER": {"NAME": "CHARGE"},
                    "CONTROLLER_0": {
                        "COMBINATOR": "ADD", "INPUT": "GAS",
                        "LUT": "(0=0|0.5=0.1|1=0.35)", "FILTER": "0.96",
                        "UP_LIMIT": "0.4", "DOWN_LIMIT": "0",
                    },
                }
                rear_ctrls.append(_convert_ctrl_ini(chg_ini, "syn1", "CHARGE"))

            for rc in rear_ctrls:
                cd.ers.powerControllersRear.add().CopyFrom(rc)
                ers_ctrl_names.append(rc.name)

            # Optional front electric motors (e.g. Porsche 919 Hybrid)
            if front_sec:
                ftq_pts = parse_ac1_inline_or_file_lut(car, front_sec.get("TORQUE_CURVE", "")) or tq_pts
                ftq_pts = [(max(0.0, r), max(0.0, v)) for r, v in ftq_pts]
                ftq_path = f"{kers_dir}\\ers_front_torque.curve"
                out.files[ftq_path] = _make_curve_ex(ftq_pts)
                cd.ers.hasFrontMotors = True
                cd.ers.frontMotors.torqueLut = ftq_path
                cd.ers.frontMotors.torqueVectoringBias = max(
                    0.0, min(1.0, parse_float_str(front_sec.get("FRONT_TORQUE_VECTORING_BIAS"), 0.5))
                )
                for fi in range(len(rear_ctrls)):
                    fcini = car.get_ini(f"ctrl_ers_front_{fi}.ini")
                    if fcini:
                        cd.ers.powerControllersFront.add().CopyFrom(
                            _convert_ctrl_ini(fcini, f"f{fi}", rear_ctrls[fi].name, ensure_regen=False)
                        )
                    else:
                        cd.ers.powerControllersFront.add().CopyFrom(rear_ctrls[fi])

            # Battery capacity, per-lap limits, heat MGU-H, cockpit controls & overtake button
            discharge_ms = max(10000.0, min(180000.0, parse_float_str(kin_sec.get("DISCHARGE_TIME"), 40000.0)))
            batt_kj = max(2500.0, min(30000.0, peak_ers_kw * (discharge_ms / 1000.0)))
            raw_max_lap = parse_float_str(kin_sec.get("MAX_KJ_PER_LAP"), 0.0)
            # Values >= 900,000 are AC1's "unlimited per lap" sentinel -> 0.0 in AC EVO (matching 296 GTB / Temerario)
            max_kj_lap = 0.0 if (raw_max_lap <= 0.0 or raw_max_lap >= 900000.0) else max(2000.0, min(20000.0, raw_max_lap))
            max_chg_lap = 0.0 if max_kj_lap == 0.0 else max(2000.0, max_kj_lap * 0.5)

            heat_chg_k = parse_float_str(heat_sec.get("CHARGE_K"), 0.0)
            heat_tq_perc = parse_float_str(heat_sec.get("TORQUE_PERC"), 0.0)
            has_heat = (heat_chg_k > 1e-6 or heat_tq_perc > 0.1)

            ers_def_ctrl_idx = max(0, min(len(rear_ctrls) - 1, parse_int_str(kin_sec.get("DEFAULT_CONTROLLER"), 0)))

            cd.ers.torqueLut = tq_path
            cd.ers.coastLut = coast_path
            cd.ers.batteryChargeKj = float(round(batt_kj, 1))
            # Always enable KERS/Overtake button & cockpit controls so hybrid boost works live on track!
            cd.ers.hasButtonOverride = True
            cd.ers.maxKjPerLap = float(round(max_kj_lap, 1))
            cd.ers.maxChargeKjPerLap = float(round(max_chg_lap, 1))
            cd.ers.maxPowerKw = 0.0  # 0.0 lets torqueLut govern full motor curve (verified on SF-25 & 296 GTB)
            cd.ers.heatChargePerc = 1.0 if has_heat else 0.0
            cd.ers.heatPowerKw = float(round(max(30.0, peak_ers_kw * max(0.25, heat_tq_perc / 100.0)), 1)) if has_heat else 0.0
            cd.ers.defaultPowerControllerIndex = ers_def_ctrl_idx
            cd.ers.brakeRearCorrection = max(0.0, min(100.0, parse_float_str(kin_sec.get("BRAKE_REAR_CORRECTION"), 10.0)))
            cd.ers.hasCockpitControls = True
            cd.ers.cockpitControls.deliveryProfile = True
            cd.ers.cockpitControls.recovery = True
            cd.ers.cockpitControls.mguHMode = bool(has_heat or parse_int_str(cockpit_sec.get("MGU_H_MODE"), 0) != 0)

            # Populate CarData.performance_modes (required by AC EVO for live ERS deployment mode switching!)
            for pm_idx, pm_name in enumerate(ers_ctrl_names):
                pm = cd.performance_modes.add()
                pm.performance_mode_name = (pm_name.strip().upper()[:12] or f"ERS {pm_idx + 1}")
                pm.electronics_settings.ers_deployment_map = float(pm_idx)
                pm.electronics_settings.ers_recharge_lv = 100.0
                pm.electronics_settings.ers_heat_charging = 1.0 if has_heat else 0.0
                pm.electronics_settings.abs = 1.0

            out.has_ers = True

    # 9. Stock Setup & Setup Limits (complete 4-corner arrays required by AC EVO suspension solver)
    setup = CarSetupData()
    setup.mechanical_balance.arbs.extend([arb_f, arb_r])
    setup.mechanical_balance.steer_ratio = cd.controls.steerRatio
    setup.mechanical_balance.brakes.front_bias = brk.frontBias
    setup.mechanical_balance.brakes.torque_multiplier = 100.0
    setup.mechanical_balance.differential.power = drv.differential_data.power
    setup.mechanical_balance.differential.coast = drv.differential_data.coast
    setup.mechanical_balance.differential.preload = drv.differential_data.preload
    for is_f in (True, True, False, False):
        coil = coil_f if is_f else coil_r
        sgeo = susp_f if is_f else susp_r
        ss = setup.suspensions.add()
        ss.wheel_rate = coil.springRate
        ss.bump_stop_up.range = coil.bumpStopUp.Range
        ss.bump_stop_up.rate = coil.bumpStopUp.Force
        ss.bump_stop_down.range = coil.bumpStopDown.Range
        ss.bump_stop_down.rate = coil.bumpStopDown.Force

        dm = setup.dampers.add()
        dm.slow_bump = coil.damper.slow.bump
        dm.fast_bump = coil.damper.fast.bump
        dm.slow_rebound = coil.damper.slow.rebound
        dm.fast_rebound = coil.damper.fast.rebound

        al = setup.alignments.add()
        al.pressure = 27.0
        al.camber = sgeo.basic_data.staticCamber
        al.static_camber = sgeo.basic_data.staticCamber
        al.toe = 0.05 if is_f else 0.12
        al.toe_out_linear = sgeo.basic_data.toeOutLinear
        al.caster = -0.02 if is_f else 0.0

        setup.aero.collar_positions_mm.append(coil.collar_position * 1000.0)

    setup.aero.front_target_height = 140.0
    setup.aero.rear_target_height = 150.0
    setup.electronics.abs = 1.0
    if out.has_ers:
        setup.electronics.ers_deployment_map = float(ers_def_ctrl_idx)
        setup.electronics.ers_recharge_lv = 100.0
        setup.electronics.ers_heat_charging = 1.0 if cd.ers.heatPowerKw > 0.0 else 0.0
    setup.fuel_strategy.fuel = fuel_init
    final_state_rel = f"content\\cars\\{car_id}\\presets\\{car_id}_preset_mech_1_preset_visual_1.carfinalstate"
    if "final_state_path" in setup.DESCRIPTOR.fields_by_name:
        setup.final_state_path = final_state_rel
        setup.version = 2
    elif "final_state_name" in setup.DESCRIPTOR.fields_by_name:
        setup.final_state_name = f"{car_id}_preset_mech_1_preset_visual_1"

    setup_path = f"{data_root}\\setup\\{car_id}.carsetup"
    out.files[setup_path] = setup.SerializeToString()
    cd.stock_setup = setup_path
    cd.ai_setup = setup_path
    cd.wet_setup = setup_path

    limits = CarSetupDataLimits()
    for val in (arb_f, arb_r):
        l = limits.mechanical_balance.arbs.add()
        l.step = 1000.0; l.min = max(0.0, val * 0.5); l.max = max(val * 1.5, 5000.0)
    limits.mechanical_balance.steer_ratio.step = 0.5
    limits.mechanical_balance.steer_ratio.min = cd.controls.steerRatio
    limits.mechanical_balance.steer_ratio.max = cd.controls.steerRatio
    limits.mechanical_balance.brakes.front_bias.step = 0.5
    limits.mechanical_balance.brakes.front_bias.min = 50.0
    limits.mechanical_balance.brakes.front_bias.max = 85.0
    limits.mechanical_balance.brakes.front_bias.is_modifiable = True
    limits.mechanical_balance.brakes.torque_multiplier.step = 1.0
    limits.mechanical_balance.brakes.torque_multiplier.min = 80.0
    limits.mechanical_balance.brakes.torque_multiplier.max = 100.0
    limits.mechanical_balance.brakes.torque_multiplier.is_modifiable = True
    limits.mechanical_balance.differential.power.step = 0.05
    limits.mechanical_balance.differential.power.min = drv.differential_data.power
    limits.mechanical_balance.differential.power.max = drv.differential_data.power
    limits.mechanical_balance.differential.coast.step = 0.05
    limits.mechanical_balance.differential.coast.min = drv.differential_data.coast
    limits.mechanical_balance.differential.coast.max = drv.differential_data.coast
    limits.mechanical_balance.differential.preload.step = 5.0
    limits.mechanical_balance.differential.preload.min = drv.differential_data.preload
    limits.mechanical_balance.differential.preload.max = drv.differential_data.preload

    for is_f in (True, True, False, False):
        coil = coil_f if is_f else coil_r
        sgeo = susp_f if is_f else susp_r
        sl = limits.suspensions.add()
        sl.wheel_rate.step = 2000.0; sl.wheel_rate.min = max(10000.0, coil.springRate * 0.6); sl.wheel_rate.max = coil.springRate * 1.5
        sl.bump_stop_up.range.step = 0.01; sl.bump_stop_up.range.min = -0.10; sl.bump_stop_up.range.max = 0.15
        sl.bump_stop_up.rate.step = 50.0; sl.bump_stop_up.rate.min = 200.0; sl.bump_stop_up.rate.max = 3000.0
        sl.bump_stop_down.range.step = 0.01; sl.bump_stop_down.range.min = -0.10; sl.bump_stop_down.range.max = 0.15
        sl.bump_stop_down.rate.step = 50.0; sl.bump_stop_down.rate.min = 200.0; sl.bump_stop_down.rate.max = 3000.0

        dl = limits.dampers.add()
        dl.slow_bump.step = 100.0; dl.slow_bump.min = 500.0; dl.slow_bump.max = 25000.0
        dl.fast_bump.step = 100.0; dl.fast_bump.min = 500.0; dl.fast_bump.max = 20000.0
        dl.slow_rebound.step = 100.0; dl.slow_rebound.min = 500.0; dl.slow_rebound.max = 30000.0
        dl.fast_rebound.step = 100.0; dl.fast_rebound.min = 500.0; dl.fast_rebound.max = 25000.0

        allim = limits.alignments.add()
        allim.pressure.step = 0.5; allim.pressure.min = 20.0; allim.pressure.max = 35.0; allim.pressure.is_modifiable = True
        allim.camber.step = 0.1; allim.camber.min = -4.0; allim.camber.max = 0.0; allim.camber.is_modifiable = True
        allim.toe.step = 0.05; allim.toe.min = -0.3; allim.toe.max = 0.3; allim.toe.is_modifiable = True
        allim.caster.step = 0.001; allim.caster.min = -0.05; allim.caster.max = 0.0
        allim.static_camber.step = 0.1; allim.static_camber.min = sgeo.basic_data.staticCamber; allim.static_camber.max = sgeo.basic_data.staticCamber
        allim.toe_out_linear.step = 1e-5; allim.toe_out_linear.min = sgeo.basic_data.toeOutLinear; allim.toe_out_linear.max = sgeo.basic_data.toeOutLinear
        allim.compound.step = 1.0; allim.compound.min = 0.0; allim.compound.max = 1.0; allim.compound.is_modifiable = True

        collar_lim_field = (
            limits.aero.collar_positions_mm
            if "collar_positions_mm" in limits.aero.DESCRIPTOR.fields_by_name
            else limits.aero.collar_positions
        )
        cl_lim = collar_lim_field.add()
        cl_lim.step = 1.0; cl_lim.min = 10.0; cl_lim.max = 200.0

    limits.aero.front_target_height.step = 5.0; limits.aero.front_target_height.min = 100.0; limits.aero.front_target_height.max = 180.0; limits.aero.front_target_height.is_modifiable = True
    limits.aero.rear_target_height.step = 5.0; limits.aero.rear_target_height.min = 100.0; limits.aero.rear_target_height.max = 190.0; limits.aero.rear_target_height.is_modifiable = True
    limits.electronics.abs.step = 1.0; limits.electronics.abs.min = 0.0; limits.electronics.abs.max = 1.0; limits.electronics.abs.is_modifiable = True
    if out.has_ers:
        n_modes = max(1, len(ers_ctrl_names))
        limits.electronics.ers_deployment_map.step = 1.0
        limits.electronics.ers_deployment_map.min = 0.0
        limits.electronics.ers_deployment_map.max = float(n_modes - 1)
        limits.electronics.ers_deployment_map.is_modifiable = (n_modes > 1)
        limits.electronics.ers_recharge_lv.step = 10.0
        limits.electronics.ers_recharge_lv.min = 0.0
        limits.electronics.ers_recharge_lv.max = 100.0
        limits.electronics.ers_recharge_lv.is_modifiable = True
        limits.electronics.ers_heat_charging.step = 1.0
        limits.electronics.ers_heat_charging.min = 0.0
        limits.electronics.ers_heat_charging.max = 1.0
        limits.electronics.ers_heat_charging.is_modifiable = (cd.ers.heatPowerKw > 0.0)
    limits.fuel_strategy.fuel.step = 1.0; limits.fuel_strategy.fuel.min = 1.0; limits.fuel_strategy.fuel.max = fuel_max; limits.fuel_strategy.fuel.is_modifiable = True
    limits.use_single_compound = True

    limits_path = f"{data_root}\\setup\\{car_id}.carsetuplimits"
    out.files[limits_path] = limits.SerializeToString()
    cd.setupLimits = limits_path

    # 10. AI Car Data
    ai = AiCarData()
    ai.gears.upshift_rpm = int(rpm_lim * 0.94)
    ai.gears.downshift_rpm = int(rpm_lim * 0.56)
    ai.gears.redline_rpm = int(rpm_lim * 0.97)
    p2w = max_hp / max(mass_kg, 400.0)  # hp/kg
    est_top_kmh = min(380.0, max(160.0, 145.0 + 185.0 * (p2w ** 0.38)))
    ai.physics_hints.aero_hint = 1.0
    ai.physics_hints.lateral_G_lowspeed_plateau_start.acceleration_g_ = 1.05
    ai.physics_hints.lateral_G_lowspeed_plateau_start.tyre_slip_max = 1.5
    ai.physics_hints.lateral_G_lowspeed_plateau_end.acceleration_g_ = 1.10
    ai.physics_hints.lateral_G_lowspeed_plateau_end.tyre_slip_max = 2.0
    ai.physics_hints.lateral_G_highspeed_plateau_start.acceleration_g_ = 1.00
    ai.physics_hints.lateral_G_highspeed_plateau_start.tyre_slip_max = 1.3
    ai.physics_hints.lateral_G_highspeed_plateau_end.acceleration_g_ = 1.05
    ai.physics_hints.lateral_G_highspeed_plateau_end.tyre_slip_max = 1.7
    ai.physics_hints.topspeed_kmh = est_top_kmh
    ai.physics_hints.topspeed_drivetrain_hp = max_hp
    ai.physics_hints.acceleration_G_forward = min(1.2, max(0.2, p2w * 1.6))
    ai.physics_hints.acceleration_G_braking = 1.15
    ai_path = f"{data_root}\\{car_id}.aicardata"
    out.files[ai_path] = ai.SerializeToString()
    cd.ai_car_data = ai_path

    # Collider mesh path
    cd.colliderMesh = f"content\\cars\\{car_id}\\collider\\{car_id}_collider.mesh"

    # Estimate performance index (roughly 5..25 scale in AC EVO)
    out.performance_index = round(max(4.0, min(30.0, 5.0 + p2w * 24.0)), 3)

    # Save CarData.car (note capitalization matches Kunos CarData.car)
    out.files[f"{data_root}\\CarData.car"] = cd.SerializeToString()
    return out
