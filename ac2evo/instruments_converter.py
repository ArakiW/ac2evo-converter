"""AC1 analog gauges & digital cockpit display converter for AC EVO.

Handles:
  1. Analog gauge needles (`data/analog_instruments.ini`) -> `CarAnalogicSystemData`
     - Parses RPM, Speed, Turbo Boost, Fuel, Water Temp, Oil Temp, Oil Pressure,
       Fuel Pressure, Battery Voltage, and Clock needles.
     - Supports both external `.lut` files, inline `(k=v|k=v|...)` LUTs, and linear
       `ZERO`/`STEP`/`MIN_VALUE` calibration.
     - Supplies exact KN5 node names to `mesh_converter.py` so needle bones are preserved
       and skinned in `<car>_interior.mesh`.
  2. Digital cockpit displays (`data/digital_instruments.ini` + cockpit display meshes)
     -> Coherent UI HTML/CSS/JS bound live to `ModelCurrentCar` (`ActorData.car.displays`).
     - Selects the primary cockpit display screen mesh and skips redundant AC1 4-vert text
       overlay quads so our live Coherent HTML screen renders crisp and unobstructed.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

import numpy as np

from .ac1_reader import Ac1CarPackage, Ac1Kn5, Ac1Mesh, parse_float_str
from .proto_loader import get_message_class


# AC1 [SECTION] -> (CarAnalogicSystemData field name, default AC1 bone name, default (min_val, max_val))
_ANALOG_SECTION_MAP: Dict[str, Tuple[str, str, Tuple[float, float]]] = {
    "RPM_INDICATOR": ("rpm", "ARROW_RPM", (0.0, 9000.0)),
    "SPEED_INDICATOR": ("speed_kmh", "ARROW_SPEED", (0.0, 340.0)),
    "TURBO_INDICATOR": ("turbo_pressure_bar", "ARROW_TURBO", (0.0, 2.5)),
    "BOOST_INDICATOR": ("turbo_pressure_bar", "ARROW_TURBO", (0.0, 2.5)),
    "FUEL_INDICATOR": ("fuel_liters", "ARROW_FUEL", (0.0, 80.0)),
    "WATER_TEMP": ("water_temperature_c", "ARROW_TEMP", (40.0, 130.0)),
    "WATER_TEMP_INDICATOR": ("water_temperature_c", "ARROW_TEMP", (40.0, 130.0)),
    "OIL_TEMP": ("oil_temperature_c", "ARROW_OIL_TEMP", (40.0, 150.0)),
    "OIL_TEMP_INDICATOR": ("oil_temperature_c", "ARROW_OIL_TEMP", (40.0, 150.0)),
    "OIL_PRESSURE": ("oil_pressure_bar", "ARROW_OIL", (0.0, 10.0)),
    "OIL_PRESSURE_INDICATOR": ("oil_pressure_bar", "ARROW_OIL", (0.0, 10.0)),
    "FUEL_PRESSURE": ("fuel_pressure_bar", "ARROW_FUEL_PRESSURE", (0.0, 10.0)),
    "BATTERY_VOLTAGE": ("battery_voltage", "ARROW_VOLT", (8.0, 16.0)),
    "VOLT_INDICATOR": ("battery_voltage", "ARROW_VOLT", (8.0, 16.0)),
    "CLOCK_HOURS": ("hours", "ARROW_HOURS", (0.0, 12.0)),
    "CLOCK_MINUTES": ("minutes", "ARROW_MINUTES", (0.0, 60.0)),
    "CLOCK_SECONDS": ("seconds", "ARROW_SECONDS", (0.0, 60.0)),
}


@dataclass
class AnalogNeedleSpec:
    evo_field: str            # CarAnalogicSystemData repeated field name (e.g. "rpm", "turbo_pressure_bar")
    ac1_node_name: str        # Target KN5 node/bone name (e.g. "ARROW_RPM", "INT_Needle")
    zero_deg: float = 0.0
    step_deg: float = 0.0
    min_value: float = 0.0
    lut_points: List[Tuple[float, float]] = field(default_factory=list)
    default_range: Tuple[float, float] = (0.0, 100.0)


@dataclass
class DisplayDiscoveryResult:
    primary_mesh_paths: Set[str] = field(default_factory=set)
    overlay_skip_paths: Set[str] = field(default_factory=set)
    screen_aspect: float = 2.0  # width / height of primary screen


def parse_ac1_inline_or_file_lut(car: Ac1CarPackage, raw_val: str) -> List[Tuple[float, float]]:
    """Parse either an AC1 inline LUT `(0=10|1000=50|...)` or an external `.lut` filename."""
    s = (raw_val or "").strip()
    if not s:
        return []
    # Strip trailing inline comments if not already removed
    if ";" in s:
        s = s.split(";", 1)[0].strip()
    if not s:
        return []
    if s.startswith("(") or ("=" in s and "|" in s):
        inner = s.strip("() \t")
        pts: List[Tuple[float, float]] = []
        for token in inner.split("|"):
            tok = token.strip()
            if not tok or "=" not in tok:
                continue
            lhs, rhs = tok.split("=", 1)
            try:
                k = float(lhs.strip())
                v = float(rhs.strip())
                if math.isfinite(k) and math.isfinite(v):
                    pts.append((k, v))
            except ValueError:
                continue
        if pts:
            pts.sort(key=lambda p: p[0])
            return pts
    return car.get_lut(s)


def discover_analog_needles(car: Ac1CarPackage) -> Dict[str, AnalogNeedleSpec]:
    """Parse `analog_instruments.ini` and return `{NODE_NAME_UPPER: AnalogNeedleSpec}`."""
    ini = car.get_ini("analog_instruments.ini")
    if not ini:
        return {}

    specs: Dict[str, AnalogNeedleSpec] = {}
    for sec_name, sec in ini.items():
        sec_up = sec_name.upper().strip()
        # Handle numbered variants like RPM_INDICATOR_1, TURBO_INDICATOR_0
        base_sec = sec_up
        if base_sec not in _ANALOG_SECTION_MAP:
            for prefix in _ANALOG_SECTION_MAP:
                if sec_up.startswith(prefix):
                    base_sec = prefix
                    break
        if base_sec not in _ANALOG_SECTION_MAP:
            continue

        evo_field, default_node, def_range = _ANALOG_SECTION_MAP[base_sec]
        obj_name = (sec.get("OBJECT_NAME") or "").strip()
        node_name = obj_name if obj_name else default_node
        zero = parse_float_str(sec.get("ZERO"), 0.0)
        step = parse_float_str(sec.get("STEP"), 0.0)
        min_val = parse_float_str(sec.get("MIN_VALUE"), 0.0)
        lut_raw = (sec.get("LUT") or "").strip()
        lut_pts = parse_ac1_inline_or_file_lut(car, lut_raw) if lut_raw else []

        # Also check AC1 convention files like analog_speed_curve.lut / analog_turbo_curve.lut
        if not lut_pts and abs(step) < 1e-7:
            if evo_field == "speed_kmh":
                lut_pts = car.get_lut("analog_speed_curve.lut")
            elif evo_field == "turbo_pressure_bar":
                lut_pts = car.get_lut("analog_turbo_curve.lut")
            elif evo_field == "rpm":
                lut_pts = car.get_lut("analog_rpm_curve.lut")

        # Skip genuinely uncalibrated dummy entries
        if not lut_pts and abs(step) < 1e-7:
            continue

        specs[node_name.upper()] = AnalogNeedleSpec(
            evo_field=evo_field,
            ac1_node_name=node_name,
            zero_deg=zero,
            step_deg=step,
            min_value=min_val,
            lut_points=lut_pts,
            default_range=def_range,
        )

    return specs


def build_analogic_system(
    specs: Dict[str, AnalogNeedleSpec],
    matched_bones: Dict[str, str],
    redline_rpm: int = 8000,
    fuel_max_l: float = 65.0,
    max_boost_bar: float = 2.0,
) -> Tuple[bytes, int]:
    """Serialize `CarAnalogicSystemData` for every analog needle bone found in the interior mesh.

    Returns `(serialized_bytes, bound_gauge_count)`.
    """
    AnalogSys = get_message_class("CarAnalogicSystemData")
    msg = AnalogSys()
    bound_count = 0

    for node_up, spec in specs.items():
        bone_name = matched_bones.get(node_up)
        if not bone_name:
            continue
        if spec.evo_field not in msg.DESCRIPTOR.fields_by_name:
            continue

        # Determine calibration LUT points (target_value -> result_degree)
        pts: List[Tuple[float, float]] = []
        if spec.lut_points:
            # Sort & deduplicate
            for tv, deg in sorted(spec.lut_points, key=lambda p: p[0]):
                if pts and abs(tv - pts[-1][0]) < 1e-6:
                    pts[-1] = (tv, deg)
                else:
                    pts.append((tv, deg))
        else:
            lo = spec.min_value
            hi = spec.default_range[1]
            if spec.evo_field == "rpm":
                hi = max(float(redline_rpm) * 1.15, 6000.0)
            elif spec.evo_field == "fuel_liters":
                hi = max(float(fuel_max_l), 40.0)
            elif spec.evo_field == "turbo_pressure_bar":
                hi = max(float(max_boost_bar) * 1.25, 2.0)
                if lo > hi - 0.5:
                    hi = lo + 2.0
            elif spec.evo_field == "water_temperature_c":
                lo = max(lo, 30.0)
                hi = max(lo + 90.0, 130.0)
            elif spec.evo_field == "oil_temperature_c":
                lo = max(lo, 30.0)
                hi = max(lo + 110.0, 150.0)

            # Build linear sweep (clamping extreme AC1 typos to +/-340 deg)
            n_steps = 8
            for i in range(n_steps + 1):
                val = lo + (hi - lo) * (i / n_steps)
                deg = spec.zero_deg + max(0.0, val - spec.min_value) * spec.step_deg
                deg = max(-340.0, min(340.0, deg))
                pts.append((val, deg))

        if len(pts) < 2:
            continue

        inst_list = getattr(msg, spec.evo_field)
        inst = inst_list.add()
        inst.bone_name = bone_name
        inst.axis_origin = 2  # CarAnalogicSystemData_Axis_Z
        inst.stop_at_min = True
        inst.stop_at_max = True
        inst.upward_filter = 12.0
        inst.downward_filter = 12.0
        for tv, deg in pts:
            lv = inst.values.add()
            lv.target_value = float(tv)
            lv.result_degree = float(deg)
        bound_count += 1

    return msg.SerializeToString(), bound_count


def _mesh_world_bbox(km: Ac1Mesh) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray]]:
    if len(km.positions) < 3 or not np.all(np.isfinite(km.world_matrix)):
        return None
    pos = km.positions @ km.world_matrix[:3, :3] + km.world_matrix[3, :3]
    if not np.all(np.isfinite(pos)):
        return None
    bmin = pos.min(axis=0)
    bmax = pos.max(axis=0)
    return bmin, bmax, pos.mean(axis=0)


def discover_display_meshes(
    car: Ac1CarPackage,
    kn5: Ac1Kn5,
    steer_pivot: Optional[Tuple[float, float, float]] = None,
) -> DisplayDiscoveryResult:
    """Locate the primary cockpit digital display screen mesh (if car has digital instruments).

    Also marks tiny AC1 4-vertex floating text-overlay quads (`DISPLAY_TRANSPARENTE`,
    `LCD_LF`, `TXLAPTIME`, `CHAR_*`, `ENER_*`, etc.) for skipping so they don't occlude
    the live Coherent HTML cockpit screen.
    """
    res = DisplayDiscoveryResult()
    di = car.get_ini("digital_instruments.ini")
    if not di:
        return res

    # Gather PARENT node names referenced by digital_instruments.ini
    di_parents: Set[str] = set()
    for sec in di.values():
        if isinstance(sec, dict):
            par = (sec.get("PARENT") or "").strip().upper()
            if par:
                di_parents.add(par)

    sx = float(steer_pivot[0]) if steer_pivot is not None else 0.0
    candidates: List[Tuple[float, str, float]] = []

    overlay_keywords = (
        "display_transparente", "transparente", "txlaptime", "txdelta", "txfuel",
        "laptime2", "delta2", "fuel2", "lcd_lf", "lcd_rf", "lcd_lr", "lcd_rr",
    )
    skip_name_prefixes = ("CHAR_", "ENER_", "TAG_WATER", "TAG_OIL", "DRS_TAG", "IPAS_TAG")

    for km in kn5.meshes:
        if not km.visible or not km.renderable or len(km.positions) < 4 or len(km.indices) < 6:
            continue
        tokens = [t.upper() for t in km.node_path.split("/") if t]
        leaf = tokens[-1] if tokens else ""
        mat = kn5.materials[km.material_id] if 0 <= km.material_id < len(kn5.materials) else None
        mname = (mat.name if mat else "").lower()
        mshader = (mat.shader if mat else "").lower()
        path_low = km.node_path.lower()

        # Skip exterior, glass, mirrors, needles, tyres
        if any(bad in path_low for bad in ("driver:", "wheel_", "rim_", "tyre_", "disc_", "hub_", "collider", "cockpit_lr")):
            continue
        if "windscreen" in mshader or "glass" in mname or "window" in mname or "mirro" in mname:
            continue

        # Track AC1 floating 4-vertex overlay quads (e.g. 499P DISPLAY_TRANSPARENTE / LCD_LF..LR)
        if any(ok in path_low or ok in mname for ok in overlay_keywords) and len(km.positions) <= 8:
            res.overlay_skip_paths.add(km.node_path)
            continue

        # Never treat individual indicator LED quads (4 verts) as the main display unless nothing better exists
        is_led_or_tag = (
            any(leaf.startswith(p) for p in skip_name_prefixes)
            or ("LED" in leaf and "LCD" not in leaf)
            or ("SHIFT" in leaf and "LIGHT" in leaf)
            or ("ARROW_" in path_low)
        )
        if is_led_or_tag:
            continue

        bb = _mesh_world_bbox(km)
        if bb is None:
            continue
        bmin, bmax, center = bb
        span_x = float(bmax[0] - bmin[0])
        span_y = float(bmax[1] - bmin[1])
        span_z = float(bmax[2] - bmin[2])
        screen_w = span_x
        screen_h = max(span_y, span_z * 0.7)

        # Must be a realistic cockpit screen size (4.5 cm .. 62 cm wide, 2.2 cm .. 32 cm tall)
        if not (0.045 <= screen_w <= 0.62 and 0.022 <= screen_h <= 0.34):
            continue
        # Must sit inside cockpit height & longitudinal range
        if center[1] < 0.30 or center[1] > 1.55 or abs(center[2]) > 1.8:
            continue

        # Score how strongly this mesh is the primary cockpit digital screen
        score = 0.0
        in_steer = any(t in ("STEER_HR", "STEERING_WHEEL", "STEER_BASE") or t.startswith("STEER_HR") for t in tokens)
        in_cockpit = in_steer or any(t in ("COCKPIT_HR", "INT_BASE", "INTERIOR") or "COCKPIT" in t for t in tokens)

        if in_steer:
            score += 35.0
        elif in_cockpit:
            score += 15.0

        # Exact screen node/material indicators
        exact_screen_tokens = ("DISPLAY", "DISPLAY1", "GEO_DISPLAY1", "LCDSCREEN", "G_LCD", "MOTEC", "SCREEN", "INT_LCD")
        if any(t in exact_screen_tokens for t in tokens):
            score += 55.0
        elif any(k in leaf for k in ("DISPLAY", "LCD", "MOTEC", "SCREEN")) and "DISPLAY2" not in leaf:
            score += 40.0

        if mname in ("display", "int_display", "int_lcd", "motec", "fiesta17_lcd", "lcd", "screen"):
            score += 45.0
        elif any(k in mname for k in ("display", "lcd", "motec", "screen")) and "alfa" not in mname and "trasp" not in mname:
            score += 22.0

        # Referenced directly as PARENT in digital_instruments.ini (e.g. S2000 INT_Orange, Fiesta display)
        if any(t in di_parents for t in tokens):
            score += 38.0

        # Penalize secondary passenger/telemetry screens far from driver steering column X
        if steer_pivot is not None:
            dx_driver = abs(float(center[0]) - sx)
            if dx_driver < 0.18:
                score += 18.0
            elif dx_driver > 0.32:
                score -= 25.0

        # Penalize overly complex meshes (whole dashboards with >250 verts) and alpha-blended sheets
        if len(km.positions) > 250:
            score -= 40.0
        if mat and (mat.blend_mode == 1 or mat.alpha_tested):
            score -= 20.0
        if "display2" in path_low or "display2" in mname:
            score -= 30.0

        if score >= 50.0:
            aspect = max(1.1, min(3.2, screen_w / max(screen_h, 0.02)))
            candidates.append((score, km.node_path, aspect))

    if candidates:
        candidates.sort(key=lambda item: item[0], reverse=True)
        _, best_path, best_aspect = candidates[0]
        res.primary_mesh_paths.add(best_path)
        res.screen_aspect = best_aspect

    return res


def build_digital_display_bundle(
    car_id: str,
    display_name: str,
    redline_rpm: int = 8000,
    has_turbo: bool = False,
    has_ers: bool = False,
    has_drs: bool = False,
) -> Dict[str, bytes]:
    """Generate official Coherent UI HTML/CSS/JS cockpit telemetry display files.

    Uses Kunos's verified `../../common_assets/displays/js/cohtml.js` and `displays.js`
    and binds live to `ModelCurrentCar` (UICurrentCarState).
    """
    disp_root = f"content\\cars\\{car_id}\\displays"
    safe_title = (display_name or car_id).replace("<", "").replace(">", "")[:28].upper()
    turbo_flag = "true" if has_turbo else "false"
    ers_flag = "true" if has_ers else "false"
    drs_flag = "true" if has_drs else "false"

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8" />
    <script src='../../common_assets/displays/js/cohtml.js'></script>
    <script src='../../common_assets/displays/js/displays.js'></script>
    <link rel='stylesheet' type='text/css' href='../../common_assets/displays/css/common.css'>
    <link rel='stylesheet' type='text/css' href='display.css'>
    <script src='display.js'></script>
</head>
<body class="cardisplay"
      data-mode="race1"
      data-page="race1"
      data-bind-car="CarDisplay.process({{{{ModelCurrentCar}}}})">
    <div id="dash">
        <div id="rpm-strip">
            <div class="rpm-led" data-i="0"></div>
            <div class="rpm-led" data-i="1"></div>
            <div class="rpm-led" data-i="2"></div>
            <div class="rpm-led" data-i="3"></div>
            <div class="rpm-led" data-i="4"></div>
            <div class="rpm-led" data-i="5"></div>
            <div class="rpm-led" data-i="6"></div>
            <div class="rpm-led" data-i="7"></div>
            <div class="rpm-led" data-i="8"></div>
            <div class="rpm-led" data-i="9"></div>
            <div class="rpm-led" data-i="10"></div>
            <div class="rpm-led" data-i="11"></div>
            <div class="rpm-led" data-i="12"></div>
            <div class="rpm-led" data-i="13"></div>
            <div class="rpm-led" data-i="14"></div>
        </div>

        <div id="rpm-bar-track"><div id="rpm-bar-fill"></div></div>

        <div id="main-grid">
            <div class="col col-left">
                <div class="card-title">TYRES PSI / &deg;C</div>
                <div class="tyre-grid">
                    <div class="tyre-box" id="tyre-lf"><span class="t-psi" id="psi-lf">27.0</span><span class="t-tmp" id="tmp-lf">75&deg;</span></div>
                    <div class="tyre-box" id="tyre-rf"><span class="t-psi" id="psi-rf">27.0</span><span class="t-tmp" id="tmp-rf">75&deg;</span></div>
                    <div class="tyre-box" id="tyre-lr"><span class="t-psi" id="psi-lr">27.0</span><span class="t-tmp" id="tmp-lr">75&deg;</span></div>
                    <div class="tyre-box" id="tyre-rr"><span class="t-psi" id="psi-rr">27.0</span><span class="t-tmp" id="tmp-rr">75&deg;</span></div>
                </div>
                <div class="kv-row"><span class="k">FUEL</span><span class="v" id="val-fuel">30.0 L</span></div>
                <div class="kv-row"><span class="k">WATER</span><span class="v" id="val-water">85&deg;C</span></div>
                <div class="kv-row"><span class="k">OIL</span><span class="v" id="val-oil">92&deg;C</span></div>
            </div>

            <div class="col col-center">
                <div id="car-badge">{safe_title}</div>
                <div id="gear-box" data-bind-value="{{{{ModelCurrentCar.gear}}}}">N</div>
                <div id="speed-row"><span id="val-speed" data-bind-value="{{{{ModelCurrentCar.display_speed_kmh}}}}">0</span><span class="unit">KM/H</span></div>
                <div id="rpm-num"><span id="val-rpm" data-bind-value="{{{{ModelCurrentCar.rpm}}}}">0</span> <span class="unit-sm">RPM</span></div>
            </div>

            <div class="col col-right">
                <div class="kv-row"><span class="k">LAP</span><span class="v mono" id="val-lap">0:00.00</span></div>
                <div class="kv-row"><span class="k">DELTA</span><span class="v mono" id="val-delta">+0.00</span></div>
                <div class="elec-grid">
                    <div class="elec-pill"><span class="ek">TC</span><span class="ev" id="val-tc">0</span></div>
                    <div class="elec-pill"><span class="ek">ABS</span><span class="ev" id="val-abs">1</span></div>
                    <div class="elec-pill"><span class="ek">BB</span><span class="ev" id="val-bb">62%</span></div>
                </div>
                <div id="turbo-box" class="bar-block">
                    <div class="bar-hdr"><span>BOOST</span><span id="val-boost">0.00 BAR</span></div>
                    <div class="bar-bg"><div class="bar-fg boost-fg" id="bar-boost"></div></div>
                </div>
                <div id="ers-box" class="bar-block">
                    <div class="bar-hdr"><span id="lbl-ers">ERS</span><span id="val-ers">100%</span></div>
                    <div class="bar-bg"><div class="bar-fg ers-fg" id="bar-ers"></div></div>
                </div>
                <div id="status-badges">
                    <span class="badge" id="badge-drs">DRS</span>
                    <span class="badge" id="badge-mode">RACE</span>
                </div>
            </div>
        </div>
    </div>
</body>
</html>
"""

    css = """* {
    box-sizing: border-box;
    margin: 0;
    padding: 0;
}
html, body {
    width: 1024px;
    height: 512px;
    overflow: hidden;
    background: #070a0f;
    color: #f3f7ff;
    font-family: Arial, Helvetica, sans-serif;
}
#dash {
    width: 1024px;
    height: 512px;
    padding: 16px 22px 16px 22px;
    display: flex;
    flex-direction: column;
    background: #070a0f;
    border: 4px solid #1e293b;
}
#rpm-strip {
    display: flex;
    flex-direction: row;
    justify-content: space-between;
    align-items: center;
    height: 26px;
    margin-bottom: 10px;
}
.rpm-led {
    width: 56px;
    height: 20px;
    border-radius: 4px;
    background: #1b2230;
    border: 1px solid #2b364a;
}
.rpm-led.on-g { background: #22c55e; border-color: #86efac; }
.rpm-led.on-y { background: #facc15; border-color: #fef08a; }
.rpm-led.on-r { background: #ef4444; border-color: #fca5a5; }
.rpm-led.on-b { background: #38bdf8; border-color: #bae6fd; }

#rpm-bar-track {
    width: 100%;
    height: 16px;
    background: #141b26;
    border-radius: 3px;
    overflow: hidden;
    margin-bottom: 14px;
    border: 1px solid #263244;
}
#rpm-bar-fill {
    width: 0%;
    height: 100%;
    background: #22c55e;
}
#rpm-bar-fill.high { background: #f59e0b; }
#rpm-bar-fill.red { background: #ef4444; }

#main-grid {
    display: flex;
    flex-direction: row;
    flex: 1;
    justify-content: space-between;
}
.col {
    display: flex;
    flex-direction: column;
    background: #0d131d;
    border: 2px solid #1f2b3d;
    border-radius: 8px;
    padding: 12px 14px;
}
.col-left { width: 300px; justify-content: space-between; }
.col-center { width: 336px; align-items: center; justify-content: space-between; background: #0a1019; }
.col-right { width: 316px; justify-content: space-between; }

.card-title {
    font-size: 16px;
    font-weight: bold;
    color: #7dd3fc;
    letter-spacing: 1px;
    text-align: center;
}
.tyre-grid {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
}
.tyre-box {
    width: 128px;
    height: 62px;
    margin-bottom: 8px;
    border-radius: 6px;
    background: #14532d;
    border: 2px solid #22c55e;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
}
.tyre-box.cold { background: #1e3a5f; border-color: #38bdf8; }
.tyre-box.hot { background: #7f1d1d; border-color: #ef4444; }
.t-psi { font-size: 22px; font-weight: bold; color: #ffffff; }
.t-tmp { font-size: 16px; color: #d1fae5; }

.kv-row {
    display: flex;
    flex-direction: row;
    justify-content: space-between;
    align-items: center;
    background: #111927;
    border-radius: 5px;
    padding: 6px 10px;
}
.kv-row .k { font-size: 16px; color: #94a3b8; font-weight: bold; }
.kv-row .v { font-size: 22px; color: #f8fafc; font-weight: bold; }
.kv-row .v.pos { color: #ef4444; }
.kv-row .v.neg { color: #22c55e; }
.kv-row .v.warn { color: #f97316; }

#car-badge {
    font-size: 15px;
    font-weight: bold;
    color: #94a3b8;
    letter-spacing: 1.5px;
    text-align: center;
}
#gear-box {
    font-size: 176px;
    line-height: 166px;
    font-weight: bold;
    color: #facc15;
    text-align: center;
}
#gear-box.shift { color: #38bdf8; }
#gear-box.lim { color: #ef4444; }

#speed-row {
    display: flex;
    flex-direction: row;
    align-items: baseline;
    justify-content: center;
}
#val-speed {
    font-size: 76px;
    line-height: 76px;
    font-weight: bold;
    color: #ffffff;
}
.unit {
    font-size: 20px;
    color: #94a3b8;
    margin-left: 8px;
}
#rpm-num {
    font-size: 28px;
    font-weight: bold;
    color: #7dd3fc;
}
.unit-sm { font-size: 16px; color: #64748b; }

.elec-grid {
    display: flex;
    flex-direction: row;
    justify-content: space-between;
}
.elec-pill {
    width: 88px;
    background: #172133;
    border: 1px solid #334155;
    border-radius: 5px;
    padding: 5px 4px;
    display: flex;
    flex-direction: column;
    align-items: center;
}
.elec-pill .ek { font-size: 13px; color: #94a3b8; }
.elec-pill .ev { font-size: 22px; font-weight: bold; color: #38bdf8; }

.bar-block {
    display: flex;
    flex-direction: column;
    background: #111927;
    border-radius: 5px;
    padding: 6px 10px;
}
.bar-block.hidden { display: none; }
.bar-hdr {
    display: flex;
    flex-direction: row;
    justify-content: space-between;
    font-size: 16px;
    font-weight: bold;
    color: #cbd5e1;
    margin-bottom: 5px;
}
.bar-bg {
    width: 100%;
    height: 16px;
    background: #1e293b;
    border-radius: 4px;
    overflow: hidden;
}
.bar-fg {
    width: 0%;
    height: 100%;
}
.boost-fg { background: #38bdf8; }
.ers-fg { background: #22c55e; }
.ers-fg.chg { background: #38bdf8; }
.ers-fg.low { background: #f97316; }

#status-badges {
    display: flex;
    flex-direction: row;
    justify-content: space-between;
}
.badge {
    width: 134px;
    height: 36px;
    line-height: 34px;
    text-align: center;
    border-radius: 5px;
    font-size: 18px;
    font-weight: bold;
    background: #1e293b;
    color: #64748b;
    border: 2px solid #334155;
}
.badge.drs-ready { background: #713f12; color: #fde047; border-color: #facc15; }
.badge.drs-open { background: #14532d; color: #4ade80; border-color: #22c55e; }
.badge.mode-on { background: #1e3a8a; color: #e0f2fe; border-color: #38bdf8; }
.badge.ers-ovt { background: #7c2d12; color: #fed7aa; border-color: #f97316; }
"""

    js = f"""const CFG_HAS_TURBO = {turbo_flag};
const CFG_HAS_ERS = {ers_flag};
const CFG_HAS_DRS = {drs_flag};
const CFG_REDLINE = {int(redline_rpm)};

const _baseDisplay = (typeof window.getNewDisplay === "function")
    ? window.getNewDisplay("race1", 0)
    : {{}};

function _fmtLap(ms) {{
    if (!ms || ms <= 0 || !isFinite(ms)) return "--:--.--";
    const totalSec = ms / 1000.0;
    const mins = Math.floor(totalSec / 60);
    const secs = totalSec - mins * 60;
    const sStr = secs < 10 ? ("0" + secs.toFixed(2)) : secs.toFixed(2);
    return mins + ":" + sStr;
}}

function _setTyre(boxId, psiId, tmpId, t) {{
    if (!t) return;
    const psiEl = document.getElementById(psiId);
    const tmpEl = document.getElementById(tmpId);
    const boxEl = document.getElementById(boxId);
    if (psiEl && typeof t.tyre_pression === "number") {{
        psiEl.textContent = t.tyre_pression.toFixed(1);
    }}
    if (tmpEl && typeof t.tyre_temperature_c === "number") {{
        tmpEl.textContent = Math.round(t.tyre_temperature_c) + "\\u00B0";
    }}
    if (boxEl && typeof t.tyre_normalized_temperature_core === "number") {{
        const n = t.tyre_normalized_temperature_core;
        boxEl.classList.toggle("cold", n < 0.85);
        boxEl.classList.toggle("hot", n > 1.12);
    }}
}}

const CarDisplay = {{
    ..._baseDisplay,
    _leds: null,

    init: () => {{
        CarDisplay._leds = document.querySelectorAll("#rpm-strip .rpm-led");
        const tb = document.getElementById("turbo-box");
        const eb = document.getElementById("ers-box");
        if (tb && !CFG_HAS_TURBO) tb.classList.add("hidden");
        if (eb && !CFG_HAS_ERS) eb.classList.add("hidden");
    }},

    process: (c) => {{
        try {{
            if (typeof COMMON !== "undefined" && COMMON && typeof COMMON.process === "function") {{
                COMMON.process(c);
            }}
        }} catch (_e) {{}}
        if (!c) return;
        if (!CarDisplay._leds) CarDisplay.init();

        const rpm = Math.max(0, Math.round(c.rpm || 0));
        let rpmPct = typeof c.rpm_percent === "number" ? c.rpm_percent : (rpm / Math.max(1000, CFG_REDLINE));
        if (rpmPct > 1.5) rpmPct = rpmPct / 100.0;
        rpmPct = Math.max(0, Math.min(1, rpmPct));

        const gEl = document.getElementById("gear-box");
        if (gEl) {{
            if (c.gear !== undefined && c.gear !== null && c.gear !== "") gEl.textContent = String(c.gear);
            gEl.classList.toggle("shift", !!c.is_change_up_rpm);
            gEl.classList.toggle("lim", !!c.is_rpm_limiter_on);
        }}
        const spEl = document.getElementById("val-speed");
        if (spEl) spEl.textContent = String(Math.max(0, Math.round(c.display_speed_kmh || 0)));
        const rEl = document.getElementById("val-rpm");
        if (rEl) rEl.textContent = String(rpm);

        // RPM bar + 15 shift LEDs
        const barEl = document.getElementById("rpm-bar-fill");
        if (barEl) {{
            barEl.style.width = (rpmPct * 100).toFixed(1) + "%";
            barEl.classList.toggle("high", rpmPct >= 0.78 && rpmPct < 0.92);
            barEl.classList.toggle("red", rpmPct >= 0.92);
        }}
        if (CarDisplay._leds) {{
            const lit = Math.round(Math.max(0, (rpmPct - 0.45) / 0.52) * CarDisplay._leds.length);
            const flashLim = !!c.is_rpm_limiter_on;
            for (let i = 0; i < CarDisplay._leds.length; i++) {{
                const led = CarDisplay._leds[i];
                led.className = "rpm-led";
                if (flashLim) {{
                    led.classList.add("on-b");
                }} else if (i < lit) {{
                    if (i < 6) led.classList.add("on-g");
                    else if (i < 11) led.classList.add("on-y");
                    else led.classList.add("on-r");
                }}
            }}
        }}

        // Tyres & vitals
        _setTyre("tyre-lf", "psi-lf", "tmp-lf", c.tyre_lf);
        _setTyre("tyre-rf", "psi-rf", "tmp-rf", c.tyre_rf);
        _setTyre("tyre-lr", "psi-lr", "tmp-lr", c.tyre_lr);
        _setTyre("tyre-rr", "psi-rr", "tmp-rr", c.tyre_rr);

        const fuelEl = document.getElementById("val-fuel");
        if (fuelEl && typeof c.fuel_liter_current_quantity === "number") {{
            fuelEl.textContent = c.fuel_liter_current_quantity.toFixed(1) + " L";
            fuelEl.classList.toggle("warn", c.fuel_liter_current_quantity < 5.0);
        }}
        const wtEl = document.getElementById("val-water");
        if (wtEl && typeof c.water_temperature_c === "number") {{
            wtEl.textContent = Math.round(c.water_temperature_c) + "\\u00B0C";
        }}
        const otEl = document.getElementById("val-oil");
        if (otEl && typeof c.oil_temperature === "number") {{
            otEl.textContent = Math.round(c.oil_temperature) + "\\u00B0C";
        }}

        // Lap & Delta
        const lapEl = document.getElementById("val-lap");
        if (lapEl) lapEl.textContent = _fmtLap(c.current_lap_time_ms);
        const delEl = document.getElementById("val-delta");
        if (delEl && typeof c.delta_time_ms === "number") {{
            const ds = Math.max(-99.9, Math.min(99.9, c.delta_time_ms / 1000.0));
            delEl.textContent = (ds > 0 ? "+" : "") + ds.toFixed(2);
            delEl.classList.toggle("pos", ds > 0.01);
            delEl.classList.toggle("neg", ds < -0.01);
        }}

        // Electronics
        const lf = c.low_frequency || {{}};
        const el = lf.electronics || {{}};
        const tcEl = document.getElementById("val-tc");
        if (tcEl && el.tc_level !== undefined) tcEl.textContent = String(Math.round(el.tc_level));
        const absEl = document.getElementById("val-abs");
        if (absEl && el.abs_level !== undefined) absEl.textContent = String(Math.round(el.abs_level));
        const bbEl = document.getElementById("val-bb");
        if (bbEl && typeof el.brake_bias === "number") bbEl.textContent = el.brake_bias.toFixed(1) + "%";

        // Turbo Boost
        const boost = typeof c.turbo_boost === "number" ? c.turbo_boost : 0;
        const boostBox = document.getElementById("turbo-box");
        if (boostBox && (CFG_HAS_TURBO || boost > 0.02)) {{
            boostBox.classList.remove("hidden");
            const bVal = document.getElementById("val-boost");
            if (bVal) bVal.textContent = boost.toFixed(2) + " BAR";
            const bBar = document.getElementById("bar-boost");
            if (bBar) {{
                let bp = typeof c.turbo_boost_perc === "number" ? c.turbo_boost_perc : (boost / 2.0);
                if (bp > 1.5) bp = bp / 100.0;
                bBar.style.width = Math.max(0, Math.min(100, bp * 100)).toFixed(1) + "%";
            }}
        }}

        // ERS / KERS
        const ersBox = document.getElementById("ers-box");
        const hasLiveErs = CFG_HAS_ERS || !!lf.has_kers || (typeof c.kers_charge_perc === "number" && c.kers_charge_perc > 0.001);
        if (ersBox && hasLiveErs) {{
            ersBox.classList.remove("hidden");
            let ep = typeof c.kers_charge_perc === "number" ? c.kers_charge_perc : 0;
            if (ep <= 1.01) ep = ep * 100.0;
            ep = Math.max(0, Math.min(100, ep));
            const eVal = document.getElementById("val-ers");
            if (eVal) eVal.textContent = Math.round(ep) + "%";
            const eLbl = document.getElementById("lbl-ers");
            if (eLbl) eLbl.textContent = el.is_ers_overtake_mode_on ? "ERS OVT" : (c.kers_is_charging ? "ERS CHG" : "ERS");
            const eBar = document.getElementById("bar-ers");
            if (eBar) {{
                eBar.style.width = ep.toFixed(1) + "%";
                eBar.classList.toggle("chg", !!c.kers_is_charging);
                eBar.classList.toggle("low", ep < 20 && !c.kers_is_charging);
            }}
        }}

        // DRS & Mode badges
        const drsBadge = document.getElementById("badge-drs");
        if (drsBadge) {{
            const drsOpen = !!(c.is_low_drag_enabled || el.is_drs_open);
            const drsAvail = !!(c.is_drs_available || lf.is_low_drag_available || CFG_HAS_DRS);
            drsBadge.className = "badge";
            if (drsOpen) {{
                drsBadge.textContent = "DRS OPEN";
                drsBadge.classList.add("drs-open");
            }} else if (drsAvail) {{
                drsBadge.textContent = "DRS RDY";
                drsBadge.classList.add("drs-ready");
            }} else {{
                drsBadge.textContent = "DRS OFF";
            }}
        }}
        const modeBadge = document.getElementById("badge-mode");
        if (modeBadge) {{
            modeBadge.className = "badge mode-on";
            if (el.is_ers_overtake_mode_on) {{
                modeBadge.textContent = "OVERTAKE";
                modeBadge.classList.add("ers-ovt");
            }} else if (lf.performance_mode_name) {{
                modeBadge.textContent = String(lf.performance_mode_name).toUpperCase().slice(0, 10);
            }} else {{
                modeBadge.textContent = "RACE";
            }}
        }}
    }},
}};

if (typeof engine !== "undefined" && engine && engine.whenReady) {{
    engine.whenReady.then(() => {{
        document.body.classList.add("loaded");
        CarDisplay.init();
    }});
}}
"""

    return {
        f"{disp_root}\\display.html": html.encode("utf-8"),
        f"{disp_root}\\display.css": css.encode("utf-8"),
        f"{disp_root}\\display.js": js.encode("utf-8"),
    }
