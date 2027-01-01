"""End-to-end AC1 -> AC EVO official mod car assembler, packager, and installer."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from google.protobuf import json_format

from .ac1_reader import Ac1CarPackage, load_ac1_car, parse_float_str
from .audio_converter import convert_ac1_native_audio_bank, find_ac1_car_bank
from .driver_anim import build_driver_animations
from .instruments_converter import (
    AnalogNeedleSpec,
    build_analogic_system,
    build_digital_display_bundle,
    discover_analog_needles,
    discover_display_meshes,
    discover_interior_light_overrides,
)
from .kspkg import KsPkgWriter
from .lights_converter import (
    ExteriorLightDiscovery,
    PopupLightsRig,
    build_car_lighting_system,
    build_popup_headlight_rig,
    discover_exterior_lights,
    populate_actor_physical_lights,
)
from .material_converter import ConvertedMaterialSet, convert_materials_and_textures
from .mesh_converter import ConvertedMeshes, _find_node_world_pos, convert_meshes, inspect_ac1_wheel_dimensions
from .physics_converter import ConvertedPhysics, convert_physics, match_car_tyres
from .proto_loader import get_message_class
from .sdk_bridge import AceEnvironment, AudioBankPreset, OfficialAssetCatalog, detect_environment
from .texture_converter import (
    convert_raw_texture,
    image_to_evo_texture,
    make_car_thumbnail_texture,
    make_solid_texture,
)


@dataclass
class ConvertOptions:
    skin_name: Optional[str] = None
    audio_mode: str = "native"           # "native" (port AC1 .bank w/ official fallback) | "official"
    audio_override_car_id: Optional[str] = None
    tyre_mesh_mode: str = "auto"         # "auto" | "evo" | "ac1"
    max_texture_size: int = 1024         # 512 | 1024 | 2048
    max_lods: int = 3
    install_to_mods: bool = True
    output_dir: Optional[Path] = None    # overrides Saved Games\ACE\mods when set
    export_sdk_workspace: bool = False   # also write unpacked official SDK workspace directory
    workspace_dir: Optional[Path] = None
    custom_car_id: Optional[str] = None


@dataclass
class ConversionResult:
    car_id: str
    display_name: str
    brand: str
    year: int
    kspkg_path: Path
    json_path: Path
    workspace_path: Optional[Path]
    report_path: Optional[Path]
    kspkg_size_mb: float
    total_files_packed: int
    exterior_verts: int
    exterior_tris: int
    interior_verts: int
    interior_tris: int
    materials_count: int
    textures_count: int
    front_tyre: str
    rear_tyre: str
    audio_bank: str
    traction_type: str
    power_hp: float
    mass_kg: float
    elapsed_sec: float
    warnings: List[str] = field(default_factory=list)


def _deterministic_pguid(car_id: str) -> Tuple[int, int, str]:
    digest = hashlib.sha256(f"ac2evo:{car_id}".encode("utf-8")).digest()
    a = int.from_bytes(digest[:8], "little")
    b = int.from_bytes(digest[8:16], "little")
    g = f"{digest[0:4].hex()}-{digest[4:6].hex()}-{digest[6:8].hex()}-{digest[8:10].hex()}-{digest[10:16].hex()}"
    return a, b, g


def _set_transform(t_msg, pos=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0), scale=(1.0, 1.0, 1.0)) -> None:
    t_msg.position.x, t_msg.position.y, t_msg.position.z = float(pos[0]), float(pos[1]), float(pos[2])
    t_msg.rotation.x, t_msg.rotation.y, t_msg.rotation.z = float(rot[0]), float(rot[1]), float(rot[2])
    t_msg.scale.x, t_msg.scale.y, t_msg.scale.z = float(scale[0]), float(scale[1]), float(scale[2])


def _infer_year(ui_info: Dict, display_name: str) -> int:
    y = ui_info.get("year")
    if y is not None:
        try:
            yi = int(str(y).strip()[:4])
            if 1920 <= yi <= 2030:
                return yi
        except ValueError:
            pass
    m = re.search(r"\b(19[5-9]\d|20[0-2]\d)\b", display_name)
    if m:
        return int(m.group(1))
    return 2000


def _build_modded_car_content(
    car_id: str,
    display_name: str,
    brand: str,
    year: int,
    phys: ConvertedPhysics,
    ui_info: Dict,
) -> Tuple[bytes, int, int, int]:
    ModCar = get_message_class("ModdedCarContentData")
    m = ModCar()
    m.brand = brand
    m.display_name = display_name
    m.year = year
    m.is_track_restricted = False
    m.is_ai_drivable = True

    tags_str = (str(ui_info.get("class", "")) + " " + " ".join(str(t) for t in ui_info.get("tags", []))).lower()
    # Property1: Road=0, Race=1, Track=2
    if any(k in tags_str for k in ("race", "gt3", "gt2", "gt4", "lmp", "f1", "formula", "cup", "dtm")):
        p1 = 1
    elif any(k in tags_str for k in ("track", "time attack", "drift")):
        p1 = 2
    else:
        p1 = 0
    # Property2: Modern=0, Vintage=1, YoungTimer=2
    if year < 1990:
        p2 = 1
    elif year < 2005:
        p2 = 2
    else:
        p2 = 0
    # Property3: ICE=0, EV=1, Hybrid=2
    if any(k in tags_str for k in ("electric", "ev ", "formula e")):
        p3 = 1
    elif phys.has_ers or any(k in tags_str for k in ("hybrid", "kers", "ers", "lmh")):
        p3 = 2
    else:
        p3 = 0

    m.property_1 = p1
    m.property_2 = p2
    m.property_3 = p3
    m.sub_tags.append("ac2evo")
    return m.SerializeToString(), p1, p2, p3


def _make_radial_shadow_texture(size: int = 64):
    """Create a soft elliptical ground shadow texture (works in both game & SDK Editor)."""
    import numpy as np
    from PIL import Image

    y, x = np.mgrid[-1.0:1.0:complex(0, size), -1.0:1.0:complex(0, size)]
    r = np.sqrt(x * x + y * y)
    alpha = np.clip(1.0 - r * r, 0.0, 1.0) ** 1.6
    # Shadow decal textures in AC EVO store darkness/occlusion in RGB/alpha
    val = np.clip((1.0 - alpha * 0.78) * 255.0, 0, 255).astype(np.uint8)
    a_u8 = np.clip(alpha * 220.0, 0, 255).astype(np.uint8)
    rgba = np.stack([val, val, val, a_u8], axis=-1)
    return image_to_evo_texture(Image.fromarray(rgba, mode="RGBA"), is_srgb=False, max_dim=size, generate_mips=True, source_name="procedural_shadow.png")


def _build_actor_and_scene(
    car_id: str,
    meshes: ConvertedMeshes,
    mats: ConvertedMaterialSet,
    phys: ConvertedPhysics,
    audio: AudioBankPreset,
    has_body_shadow: bool,
    has_tyre_shadow: bool = False,
    is_race_car: bool = False,
    display_size: Tuple[int, int] = (1024, 512),
    lights_info: Optional[ExteriorLightDiscovery] = None,
    popup_lights_anim_path: Optional[str] = None,
) -> Tuple[bytes, bytes]:
    ActorData = get_message_class("ActorData")
    SceneData = get_message_class("SceneData")
    car_root = f"content\\cars\\{car_id}"

    actor = ActorData()
    c = actor.car

    # 1. Showroom / exterior cameras
    bmin, bmax = meshes.bounds_min, meshes.bounds_max
    car_len = max(3.2, bmax[2] - bmin[2])
    car_h = max(1.0, bmax[1] - bmin[1])
    eye = phys.driver_eyes

    # Drivable cameras: Cockpit, Dash, Bonnet, Bumper, NearChase, FarChase
    # (CameraModeType: Cockpit=0, Dash=1, Bonnet=2, Fixed=3, External=4 — verify via enum or defaults)
    cam_defs = [
        ("Cockpit", (eye[0], eye[1], eye[2]), (-1.2, 180.0, 0.0), 55.0, 0),
        ("Dash", (eye[0], eye[1] - 0.04, eye[2] + 0.30), (0.0, 180.0, 0.0), 55.0, 1),
        ("Bonnet", (0.0, car_h * 0.85, car_len * 0.16), (-5.0, 180.0, 0.0), 55.0, 2),
        ("Bumper", (0.0, car_h * 0.45, bmax[2] + 0.05), (-1.0, 180.0, 0.0), 55.0, 3),
        ("NearChase", (0.0, car_h + 0.55, bmin[2] - 2.9), (-6.0, 180.0, 0.0), 55.0, 4),
        ("FarChase", (0.0, car_h + 1.15, bmin[2] - 4.3), (-7.0, 180.0, 0.0), 55.0, 4),
    ]
    # Look up exact enum numbers from ActorData descriptor so we never guess!
    cam_mode_enum = (
        c.DESCRIPTOR.fields_by_name["drivable_cameras"]
        .message_type.fields_by_name["data"]
        .message_type.fields_by_name["baseProperties"]
        .message_type.fields_by_name["mode_type"]
        .enum_type
    )
    mode_lookup = {v.name: v.number for v in cam_mode_enum.values}
    mode_map = {
        0: mode_lookup.get("CameraModeType_CameraCockpit", 0),
        1: mode_lookup.get("CameraModeType_CameraDash", 1),
        2: mode_lookup.get("CameraModeType_CameraBonnet", 2),
        3: mode_lookup.get("CameraModeType_CameraFixed", 3),
        4: mode_lookup.get("CameraModeType_CameraExternal", 4),
    }

    for cname, cpos, crot, cfov, mkey in cam_defs:
        dc = c.drivable_cameras.add()
        _set_transform(dc.transform, pos=cpos, rot=crot)
        dc.data.cameraReferenceName = cname
        dc.data.baseProperties.fov = cfov
        dc.data.baseProperties.mode_type = mode_map[mkey]

    # One default chase/preview camera
    sc = c.cameras.add()
    _set_transform(sc.transform, pos=(0.0, car_h + 0.4, bmin[2] - 2.5), rot=(-8.0, 0.0, 0.0))
    sc.data.baseProperties.fov = 58.0

    # 2. Headlights, tail/brake lights & rain light (real 3D physical emitters positioned from AC1 light meshes)
    populate_actor_physical_lights(c, lights_info, bmin, bmax)

    # 3. Audio Events (matched official engine bank + official shared wheel/gearbox/brake/wind/backfire banks!)
    aud_type_enum = c.DESCRIPTOR.fields_by_name["audio_events"].message_type.fields_by_name["type"].enum_type
    ae_map = {v.name: v.number for v in aud_type_enum.values}

    def add_audio(event_path: str, bank_path: str, type_name: Optional[str] = None) -> None:
        ev = c.audio_events.add()
        ev.event = event_path
        ev.bank = bank_path
        if type_name and type_name in ae_map:
            ev.type = ae_map[type_name]
        _set_transform(ev.transform)

    add_audio(audio.event_int, audio.bank_path, "EngineInt")
    add_audio(audio.event_ext, audio.bank_path, "EngineExt")
    add_audio("event:/wheel/wheel_int", r"content\sfx\wheel.bank", "WheelEventInt")
    add_audio("event:/wheel/wheel_ext", r"content\sfx\wheel.bank", "WheelEventExt")
    add_audio("event:/environment/wind", r"content\sfx\environment.bank", "WindEffect")
    add_audio("event:/parts/bodyworks/bodywork_street", r"content\sfx\bodywork.bank", "Bodywork")
    add_audio(
        "event:/parts/turbos/turbo_generic" if phys.has_turbo else "event:/parts/turbos/turbo_none",
        r"content\sfx\turbo.bank",
        "TurboEvent",
    )
    add_audio(
        "event:/parts/backfires/backfire_modern_turbo" if phys.has_turbo else "event:/parts/backfires/backfire_classic_na",
        r"content\sfx\backfire.bank",
        "Backfire",
    )
    add_audio("event:/parts/brakes/brakes_street", r"content\sfx\brakes.bank", "Brakes")
    add_audio("event:/parts/hubs/wheel_hub_generic", r"content\sfx\wheel_hub.bank", "WheelHub")
    add_audio(
        "event:/parts/gearboxes/gearbox_hpattern" if phys.is_h_shifter else "event:/parts/gearboxes/gearbox_sequential",
        r"content\sfx\gearbox.bank",
        "GearBox",
    )
    add_audio("event:/parts/transmissions/transmission_generic", r"content\sfx\transmission.bank", "Transmission")
    add_audio("event:/parts/horns/horn_generic", r"content\sfx\horn.bank", "Horn")
    add_audio("event:/parts/indicators/indicators_generic", r"content\sfx\indicators.bank", "Indicators")

    # 4. Base Meshes
    bm = c.base_meshes
    bm.body_mesh = f"{car_root}\\meshes\\{car_id}_exterior.mesh"
    if meshes.has_interior:
        bm.interior.mesh_path = f"{car_root}\\meshes\\{car_id}_interior.mesh"
        _set_transform(bm.interior.attachment_transform)

    # Tyre meshes: use official EVO tyre meshes when stripped, or invisible EXT_TYRE dummy when AC1 wheel stays welded
    if meshes.use_evo_tyre_mesh and phys.front_tyre and phys.rear_tyre:
        tyre_slots = (
            (bm.tyre_fl, "TYRE_LF", phys.front_tyre.mesh_path),
            (bm.tyre_fr, "TYRE_RF", phys.front_tyre.mesh_path),
            (bm.tyre_rl, "TYRE_LR", phys.rear_tyre.mesh_path),
            (bm.tyre_rr, "TYRE_RR", phys.rear_tyre.mesh_path),
        )
    elif meshes.dummy_tyre_mesh_path:
        tyre_slots = (
            (bm.tyre_fl, "TYRE_LF", meshes.dummy_tyre_mesh_path),
            (bm.tyre_fr, "TYRE_RF", meshes.dummy_tyre_mesh_path),
            (bm.tyre_rl, "TYRE_LR", meshes.dummy_tyre_mesh_path),
            (bm.tyre_rr, "TYRE_RR", meshes.dummy_tyre_mesh_path),
        )
    else:
        tyre_slots = ()
    for slot, bone, tmesh in tyre_slots:
        slot.mesh_path = tmesh
        slot.attachment_bone_override = bone
        _set_transform(slot.attachment_transform)

    if meshes.has_rim_lf and meshes.has_rim_rf:
        rim_lf_p = f"{car_root}\\meshes\\{car_id}_rim_lf.mesh"
        rim_rf_p = f"{car_root}\\meshes\\{car_id}_rim_rf.mesh"
        rim_lr_p = f"{car_root}\\meshes\\{car_id}_rim_lr.mesh" if meshes.has_rim_lr else rim_lf_p
        rim_rr_p = f"{car_root}\\meshes\\{car_id}_rim_rr.mesh" if meshes.has_rim_rr else rim_rf_p
        blur_lf_p = f"{car_root}\\meshes\\{car_id}_rim_blur_lf.mesh" if meshes.has_rim_blur_lf else rim_lf_p
        blur_rf_p = f"{car_root}\\meshes\\{car_id}_rim_blur_rf.mesh" if meshes.has_rim_blur_rf else rim_rf_p
        blur_lr_p = f"{car_root}\\meshes\\{car_id}_rim_blur_lr.mesh" if meshes.has_rim_blur_lr else blur_lf_p
        blur_rr_p = f"{car_root}\\meshes\\{car_id}_rim_blur_rr.mesh" if meshes.has_rim_blur_rr else blur_rf_p
        for slot, bone, rpath in (
            (bm.rim_fl, "WHEEL_LF", rim_lf_p),
            (bm.rim_fr, "WHEEL_RF", rim_rf_p),
            (bm.rim_rl, "WHEEL_LR", rim_lr_p),
            (bm.rim_rr, "WHEEL_RR", rim_rr_p),
            (bm.rim_fl_blur, "WHEEL_LF", blur_lf_p),
            (bm.rim_fr_blur, "WHEEL_RF", blur_rf_p),
            (bm.rim_rl_blur, "WHEEL_LR", blur_lr_p),
            (bm.rim_rr_blur, "WHEEL_RR", blur_rr_p),
        ):
            slot.mesh_path = rpath
            slot.attachment_bone_override = bone
            _set_transform(slot.attachment_transform)

    # 4b. Rear-view mirrors (Center / Left / Right)
    for m_type, m_name, m_fov, m_pitch in (
        (0, "MIRROR_0", 12.0, -1.0),
        (1, "MIRROR_1", 20.0, 0.0),
        (2, "MIRROR_2", 20.0, 0.0),
    ):
        mir = c.mirrors.add()
        mir.type = m_type
        mir.batchName = m_name
        mir.boneName = m_name
        mir.fov = m_fov
        mir.pitch = m_pitch

    # 5. Customization links (concise Kunos-style stems keep every package path well under 227-byte KsPkg limit)
    c.customization.compatible_rims.append(f"{car_root}\\skins\\rim_1.compatiblerim")
    c.customization.car_designs.append(f"{car_root}\\skins\\design_1.cardesign")
    c.customization.mechanical_car_presets.append(f"{car_root}\\presets\\preset_mech_1.mechanicalcarpreset")
    c.customization.visual_car_presets.append(f"{car_root}\\presets\\preset_visual_1.visualcarpreset")

    # 6. Reflection probes, tyre textures, shadow decal, particle emitters
    _set_transform(c.vehicle_probe_transform)
    _set_transform(c.cockpit_probe_transform, pos=(0.0, car_h * 0.8, 0.2), scale=(2.0, 1.0, 2.2))
    c.tyre_textures = r"content\cars\common_assets\parts\tyres\textures\eco_1\tyre_eco_1.tyretextures"
    c.shader_settings.tyre_global_ao = 0.7
    c.shader_settings.rim_velocity_gamma = 0.1
    c.shader_settings.rim_inverse_velocity_gamma = 5.0
    c.shader_settings.rim_velocity_gamma_blur = 1.0

    c.rear_camera.offset.y = car_h * 0.6
    c.rear_camera.offset.z = bmin[2] - 0.1
    c.rear_camera.fov = 60.0

    for lb in mats.light_batch_names[:32]:
        c.lights_batches.batch_names.append(lb)

    if has_body_shadow:
        c.body_shadow_decal.shadow_decal_scale_x_m = max(1.6, (bmax[0] - bmin[0]) * 1.18)
        c.body_shadow_decal.shadow_decal_scale_y_m = 1.2
        c.body_shadow_decal.shadow_decal_scale_z_m = max(3.6, (bmax[2] - bmin[2]) * 1.08)
        c.body_shadow_decal.shadow_decal_position_y_m = -0.01
        c.body_shadow_decal.shadow_decal_position_z_m = (bmin[2] + bmax[2]) * 0.5
        c.body_shadow_decal.shadow_decal_edge_factor = 1.0
        c.body_shadow_decal.shadow_decal_texture = f"{car_root}\\textures\\body_shadow.texture"

    if has_tyre_shadow:
        ft_r = phys.front_tyre.outer_radius_m if phys.front_tyre else 0.32
        rt_r = phys.rear_tyre.outer_radius_m if phys.rear_tyre else 0.33
        ft_w = (phys.front_tyre.width_mm / 1000.0) if phys.front_tyre else 0.25
        rt_w = (phys.rear_tyre.width_mm / 1000.0) if phys.rear_tyre else 0.28
        for sd, tw, tr in (
            (c.front_tyres_shadow_decal, ft_w, ft_r),
            (c.rear_tyres_shadow_decal, rt_w, rt_r),
        ):
            sd.shadow_decal_scale_x_m = max(0.24, tw * 1.18)
            sd.shadow_decal_scale_y_m = 0.12
            sd.shadow_decal_scale_z_m = max(0.50, tr * 1.85)
            sd.shadow_decal_position_y_m = -tr + 0.02
            sd.shadow_decal_edge_factor = 1.0
            sd.shadow_decal_texture = f"{car_root}\\textures\\tyre_shadow.texture"

    c.showroom_camera.min_distance = max(2.8, car_len * 0.72)

    # Coherent UI digital cockpit display (bound live to ModelCurrentCar when primary display mesh exists)
    if meshes.has_display_mesh and mats.primary_display_mat_path:
        disp = c.displays.add()
        disp.html = f"{car_root}\\displays\\display.html"
        disp.material = mats.primary_display_mat_path
        disp.width = int(display_size[0])
        disp.height = int(display_size[1])
        disp.display_enum = 1  # DisplayEnum_1
        c.dash_in_hud = 0
    else:
        c.dash_in_hud = -1

    # Driving side & driver model type (LHS=0, RHS=1, Centre=2)
    sx = float(meshes.steer_pivot[0])
    if sx > 0.10:
        c.driving_side = 0  # DrivingSide_LHS
    elif sx < -0.10:
        c.driving_side = 1  # DrivingSide_RHS
    else:
        c.driving_side = 2  # DrivingSide_Centre
    c.driver_model_type = 1 if is_race_car else 0

    # Wheel particle emitters
    pe_enum = c.DESCRIPTOR.fields_by_name["particle_emitters"].message_type.fields_by_name["particle_emitter_enum"].enum_type
    pe_map = {v.name: v.number for v in pe_enum.values}
    for suffix in ("LF", "RF", "LR", "RR"):
        pe = c.particle_emitters.add()
        pe.name = suffix
        pe.attachment_bone = f"WHEEL_{suffix}"
        _set_transform(pe.offset_transform, pos=(0.0, -0.35, 0.0), scale=(0.0, 0.0, 0.0))
        pe.particle_emitter_enum = pe_map.get("CarParticleEmitterEnum_Tyre", 0)

    c.light_script = f"{car_root}\\instruments\\{car_id}.carlightingsystem"
    c.led_script = f"{car_root}\\instruments\\{car_id}.carledsystem"
    c.analogic_script = f"{car_root}\\instruments\\{car_id}.caranalogicsystem"
    c.wiper_script = r"content\cars\common_assets\instruments\road_car.carwipersystem"
    c.exhaust_backfire_script = f"{car_root}\\instruments\\{car_id}.carexhaustbackfire"
    c.external_livery.batch_names.append("EXT_SKIN")

    # Analytical 2-bone IK seated driver pose + 201-frame steering animation synced to STEER_BASE
    drv_pose_path = f"{car_root}\\animations\\{car_id}_driver_position.animation"
    drv_steer_path = f"{car_root}\\animations\\{car_id}_driver_steer.animation"
    bp_item = c.driver_animations.base_pose.animations.add()
    bp_item.path = drv_pose_path
    c.driver_animations.base_pose.play_type = 1  # PulseAndReverse
    idle_item = c.driver_animations.idle.animations.add()
    idle_item.path = drv_pose_path
    st_item = c.driver_animations.steering_animation.animations.add()
    st_item.path = drv_steer_path
    c.driver_animations.steering_animation.play_type = 1  # PulseAndReverse

    # Standard Kunos driver head/neck/blend timings
    c.driver_animation_blendings.max_g = 3.0
    c.driver_animation_blendings.pitch_max_deg = 6.0
    c.driver_animation_blendings.roll_max_deg = 8.0
    c.driver_animation_blendings.yaw_max_deg = 8.0
    c.driver_animation_blendings.filter = 0.9
    c.driver_animation_blendings.head_look_left_deg = 25.0
    c.driver_animation_blendings.head_look_right_deg = 25.0
    c.driver_animation_blendings.neck_movement_percent = 0.5

    # Pop-up headlights exterior animation (matches official ks_ferrari_288_gto & ks_mazda_rx7_fd!)
    if popup_lights_anim_path:
        la = c.car_animations.lights.animations.add()
        la.path = popup_lights_anim_path
        c.car_animations.lights.speed_multiplier = 2.0
        pt_enum = c.car_animations.lights.DESCRIPTOR.fields_by_name["play_type"].enum_type
        pt_vals = {v.name: v.number for v in pt_enum.values}
        c.car_animations.lights.play_type = pt_vals.get("SequentialSimple", 0)

    # Scene file wrapping the actor
    scene = SceneData()
    scene.tags.append("Car")
    sa = scene.scene_actors.add()
    sa.name = "New car 1"
    sa.enabled = True
    sa.tags.append("Car")
    _set_transform(sa.transform)
    pguid_a, _, _ = _deterministic_pguid(car_id)
    sa.guid = pguid_a
    sa.bounds.active_distance = 250.0
    sa.ref_actor = f"{car_root}\\{car_id}.actor"

    return actor.SerializeToString(), scene.SerializeToString()


def _build_presets_and_skins(
    car_id: str,
    display_name: str,
    brand: str,
    meshes: ConvertedMeshes,
    mats: ConvertedMaterialSet,
    phys: ConvertedPhysics,
) -> Dict[str, bytes]:
    car_root = f"content\\cars\\{car_id}"
    files: Dict[str, bytes] = {}
    pguid_a, pguid_b, guid_str = _deterministic_pguid(car_id)

    MechPreset = get_message_class("MechanicalCarPresetData")
    VisPreset = get_message_class("VisualCarPresetData")
    FinalState = get_message_class("CarFinalStateData")
    CompatTyres = get_message_class("CompatibleTyresData")
    CompatRim = get_message_class("CompatibleRimData")
    RimMesh = get_message_class("RimMeshData")
    CarDesign = get_message_class("CarDesignData")
    Design = get_message_class("DesignData")

    mech_path = f"{car_root}\\presets\\preset_mech_1.mechanicalcarpreset"
    vis_path = f"{car_root}\\presets\\preset_visual_1.visualcarpreset"
    final_path = f"{car_root}\\presets\\{car_id}_preset_mech_1_preset_visual_1.carfinalstate"
    tyres_path = f"{car_root}\\presets\\tyres_1.compatibletyres"
    compat_rim_path = f"{car_root}\\skins\\rim_1.compatiblerim"
    rim_mesh_path = f"{car_root}\\skins\\rim_1.rimmesh"
    rim_design_path = f"{car_root}\\skins\\rimdesign_1.design"
    car_design_path = f"{car_root}\\skins\\design_1.cardesign"
    design_path = f"{car_root}\\skins\\design_1.design"

    # 1. Compatible tyres
    ct = CompatTyres()
    # Look up TyreCompound_Road_Michelin enum value safely
    tc_enum = ct.graphic_compounds._message_descriptor if hasattr(ct.graphic_compounds, "_message_descriptor") else None
    comp_enum = CompatTyres.DESCRIPTOR.fields_by_name["physic_compounds"].message_type.fields_by_name["tyre_compound"].enum_type
    tc_vals = {v.name: v.number for v in comp_enum.values}
    road_tc = tc_vals.get("TyreCompound_Road_Michelin", 1)
    pc = ct.physic_compounds.add()
    pc.tyre_compound = road_tc
    pc.front_tyre_data_path = phys.front_tyre.tyre_path
    pc.rear_tyre_data_paths = phys.rear_tyre.tyre_path
    gc = ct.graphic_compounds.add()
    gc.tyre_compound = road_tc
    files[tyres_path] = ct.SerializeToString()

    # 1b. Optional dummy TyreMeshData when keeping AC1's welded rim+tyre mesh (keeps 0.10.0 CarRenderer happy)
    dummy_tyremesh_path: Optional[str] = None
    if (not meshes.use_evo_tyre_mesh) and meshes.dummy_tyre_mesh_path:
        TyreMesh = get_message_class("TyreMeshData")
        dtm = TyreMesh()
        dtm.nominal_contact_width_mm = int(round(phys.front_tyre.width_mm)) if phys.front_tyre else 245
        dtm.nominal_sidewall_ratio = int(round(phys.front_tyre.aspect_ratio)) if phys.front_tyre else 40
        dtm.nominal_diameter_in = int(round(phys.front_tyre.rim_in)) if phys.front_tyre else 18
        dtm.mesh_path = meshes.dummy_tyre_mesh_path
        dtm.shadow_decal_texture_path = r"content\cars\common_assets\parts\tyres\textures\common\Tyre_Shadow.texture"
        ft_r = phys.front_tyre.outer_radius_m if phys.front_tyre else 0.33
        ft_w = (phys.front_tyre.width_mm / 1000.0) if phys.front_tyre else 0.28
        dtm.shadow_decal_scale_x_m = max(0.24, ft_w * 1.15)
        dtm.shadow_decal_position_y_m = -ft_r + 0.01
        dtm.shadow_decal_scale_z_m = max(0.50, ft_r * 1.85)
        dummy_tyremesh_path = f"{car_root}\\skins\\tyre_dummy.tyremesh"
        files[dummy_tyremesh_path] = dtm.SerializeToString()

    # 2. RimMesh (front + optional staggered rear) + CompatibleRim + RimDesign
    # Note: official Kunos cars (SF-25, 296 GT3) use nominal_offset_mm = 0.0 so rim stays centered on tyre!
    rm = RimMesh()
    rm.nominal_diameter_in = phys.front_tyre.rim_in if phys.front_tyre else 17.0
    front_w_in = (meshes.front_rim_width_m / 0.0254) if meshes.front_rim_width_m else 8.5
    rm.nominal_width_in = round(max(5.5, min(18.5, front_w_in)), 1)
    rm.nominal_offset_mm = 0.0
    if meshes.has_rim_lf:
        rm.left_mesh_path = f"{car_root}\\meshes\\{car_id}_rim_lf.mesh"
        rm.left_blur_mesh_path = f"{car_root}\\meshes\\{car_id}_rim_blur_lf.mesh" if meshes.has_rim_blur_lf else rm.left_mesh_path
    if meshes.has_rim_rf:
        rm.right_mesh_path = f"{car_root}\\meshes\\{car_id}_rim_rf.mesh"
        rm.right_blur_mesh_path = f"{car_root}\\meshes\\{car_id}_rim_blur_rf.mesh" if meshes.has_rim_blur_rf else rm.right_mesh_path
    if meshes.use_evo_tyre_mesh and phys.front_tyre:
        rm.compatible_tyre_meshes_paths.append(phys.front_tyre.tyremesh_path)
        if not (meshes.has_rim_lr and meshes.has_rim_rr) and phys.rear_tyre and phys.rear_tyre.tyremesh_path != phys.front_tyre.tyremesh_path:
            rm.compatible_tyre_meshes_paths.append(phys.rear_tyre.tyremesh_path)
    elif dummy_tyremesh_path:
        rm.compatible_tyre_meshes_paths.append(dummy_tyremesh_path)
    rm.design_paths.append(rim_design_path)
    rm.description = f"{display_name} Rim"
    rm.brand = brand
    files[rim_mesh_path] = rm.SerializeToString()

    rear_rim_mesh_path = rim_mesh_path
    if meshes.has_rim_lr and meshes.has_rim_rr:
        rear_rim_mesh_path = f"{car_root}\\skins\\rim_1_rear.rimmesh"
        rm_r = RimMesh()
        rm_r.nominal_diameter_in = phys.rear_tyre.rim_in if phys.rear_tyre else rm.nominal_diameter_in
        rear_w_in = (meshes.rear_rim_width_m / 0.0254) if meshes.rear_rim_width_m else 10.5
        rm_r.nominal_width_in = round(max(5.5, min(19.5, rear_w_in)), 1)
        rm_r.nominal_offset_mm = 0.0
        rm_r.left_mesh_path = f"{car_root}\\meshes\\{car_id}_rim_lr.mesh"
        rm_r.left_blur_mesh_path = f"{car_root}\\meshes\\{car_id}_rim_blur_lr.mesh" if meshes.has_rim_blur_lr else rm_r.left_mesh_path
        rm_r.right_mesh_path = f"{car_root}\\meshes\\{car_id}_rim_rr.mesh"
        rm_r.right_blur_mesh_path = f"{car_root}\\meshes\\{car_id}_rim_blur_rr.mesh" if meshes.has_rim_blur_rr else rm_r.right_mesh_path
        if meshes.use_evo_tyre_mesh and phys.rear_tyre:
            rm_r.compatible_tyre_meshes_paths.append(phys.rear_tyre.tyremesh_path)
        elif dummy_tyremesh_path:
            rm_r.compatible_tyre_meshes_paths.append(dummy_tyremesh_path)
        rm_r.design_paths.append(rim_design_path)
        rm_r.description = f"{display_name} Rear Rim"
        rm_r.brand = brand
        files[rear_rim_mesh_path] = rm_r.SerializeToString()

    cr = CompatRim()
    cr.front_rim_mesh_path = rim_mesh_path
    cr.rear_rim_mesh_path = rear_rim_mesh_path
    cr.front_offset_m = 0.0
    cr.rear_offset_m = 0.0
    if meshes.use_evo_tyre_mesh and phys.front_tyre and phys.rear_tyre:
        cr.front_tyre_mesh_paths.append(phys.front_tyre.tyremesh_path)
        cr.rear_tyre_mesh_paths.append(phys.rear_tyre.tyremesh_path)
    elif dummy_tyremesh_path:
        cr.front_tyre_mesh_paths.append(dummy_tyremesh_path)
        cr.rear_tyre_mesh_paths.append(dummy_tyremesh_path)
    cr.compatible_tyre_compounds = tyres_path
    files[compat_rim_path] = cr.SerializeToString()

    rdes = Design()
    rdes.description = "Stock Rim Design"
    rdes.brand = brand
    rcm = rdes.customizable_materials.add()
    rcm.slot = "EXT_RIM"
    rcm.description = "RIM"
    rcm.material_replacement_path = mats.primary_rim_mat_path
    files[rim_design_path] = rdes.SerializeToString()

    # 3. CarDesign + Design
    des = Design()
    des.description = "Design 1"
    des.brand = brand
    cm = des.customizable_materials.add()
    cm.slot = "EXT_SKIN"
    cm.description = "EXT SKIN"
    cm.material_replacement_path = mats.primary_skin_mat_path
    files[design_path] = des.SerializeToString()

    cdes = CarDesign()
    cdes.design_path = design_path
    cdes.compatible_rim_paths.append(compat_rim_path)
    files[car_design_path] = cdes.SerializeToString()

    # 4. MechanicalCarPreset
    mp = MechPreset()
    mp.brand = brand
    mp.description = f"{display_name} Standard"
    mp.note = "Standard"
    mp.is_oem = True
    mp.compatible_rim = compat_rim_path
    mp.tyre_compound = road_tc
    mp.visual_preset_paths.append(vis_path)

    # Populate UI specs (Power, Torque, Weight, Gears, Fuel)
    spec_item_desc = MechPreset.DESCRIPTOR.fields_by_name["car_specs"].message_type.fields_by_name["items"].message_type
    k_map = {v.name: v.number for v in spec_item_desc.fields_by_name["key"].enum_type.values}
    u_map = {v.name: v.number for v in spec_item_desc.fields_by_name["units"].enum_type.values}

    def add_spec(kname: str, uname: Optional[str], val: float) -> None:
        if kname not in k_map:
            return
        it = mp.car_specs.items.add()
        it.key = k_map[kname]
        if uname and uname in u_map:
            it.units = u_map[uname]
        it.value = float(val)

    add_spec("CarSpecs_KeyEnum_POWER", "CarSpecs_UnitsEnum_POWER_HORSEPOWER_US", round(phys.max_power_hp))
    add_spec("CarSpecs_KeyEnum_TORQUE", "CarSpecs_UnitsEnum_TORQUE_NEWTON_METER", round(phys.max_torque_nm))
    add_spec("CarSpecs_KeyEnum_WEIGHT", "CarSpecs_UnitsEnum_WEIGHT_KILOGRAMS", round(phys.mass_kg))
    add_spec("CarSpecs_KeyEnum_GEARS", None, float(phys.gear_count))
    add_spec("CarSpecs_KeyEnum_FUEL_TANK_CAPACITY", "CarSpecs_UnitsEnum_VOLUME_LITRES", round(phys.fuel_max_l))
    files[mech_path] = mp.SerializeToString()

    # 5. VisualCarPreset
    vp = VisPreset()
    vp.brand = brand
    vp.description = f"{display_name} Visual 1"
    vp.note = "Standard"
    vp.is_ingame_customizable = False
    vp.is_externally_customizable = True
    vp.car_design_path = car_design_path
    vp.rim_design_paths.append(rim_design_path)
    files[vis_path] = vp.SerializeToString()

    # 6. CarFinalStateData
    fs = FinalState()
    fs.car_data = f"{car_root}\\data\\CarData.car"
    fs.actor_data = f"{car_root}\\{car_id}.actor"
    fs.body.path = mech_path
    fs.body.design = vis_path
    fs.body.guid = guid_str
    fs.body.pguid.a = pguid_a
    fs.body.pguid.b = pguid_b

    fs.rims.path = compat_rim_path
    fs.rims.design = rim_design_path
    fs.rims.guid = guid_str
    fs.rims.pguid.a = pguid_a
    fs.rims.pguid.b = pguid_b

    fs.livery_linker.a = pguid_a
    fs.livery_linker.b = pguid_b
    fs.performance_index = phys.performance_index
    files[final_path] = fs.SerializeToString()

    return files


def _build_instruments_and_tests(
    car_id: str,
    phys: ConvertedPhysics,
    needle_specs: Dict[str, AnalogNeedleSpec],
    matched_needle_bones: Dict[str, str],
    lights_info: Optional[ExteriorLightDiscovery] = None,
    is_race_car: bool = False,
) -> Dict[str, bytes]:
    car_root = f"content\\cars\\{car_id}"
    files: Dict[str, bytes] = {}

    LedSys = get_message_class("CarLedSystemData")
    Backfire = get_message_class("CarExhaustBackFireData")
    try:
        TestData = get_message_class("CarTestData")
        test_bytes = TestData().SerializeToString()
    except KeyError:
        # Retail AssettoCorsaEVO.exe strips editor-only CarTestData; empty proto serializes to b""
        test_bytes = b""

    files[f"{car_root}\\instruments\\{car_id}.carlightingsystem"] = build_car_lighting_system(
        lights_info=lights_info,
        is_race_car=is_race_car,
    )
    analog_bytes, _ = build_analogic_system(
        specs=needle_specs,
        matched_bones=matched_needle_bones,
        redline_rpm=phys.redline_rpm,
        fuel_max_l=phys.fuel_max_l,
        max_boost_bar=max(2.0, phys.max_boost_bar),
    )
    files[f"{car_root}\\instruments\\{car_id}.caranalogicsystem"] = analog_bytes
    files[f"{car_root}\\instruments\\{car_id}.carledsystem"] = LedSys().SerializeToString()

    bf = Backfire()
    bf.high_rpms = float(int(phys.redline_rpm * 0.85))
    bf.low_rpms = float(int(phys.redline_rpm * 0.55))
    bf.min_rpms = float(int(phys.redline_rpm * 0.42))
    bf.high_rate = 800.0
    bf.blip_time = 0.3
    bf.delay = 0.1
    bf.variation = 0.1
    bf.time = 0.5
    bf.audio_backfire_type_1_probability = 70
    bf.audio_backfire_type_2_probability = 70
    files[f"{car_root}\\instruments\\{car_id}.carexhaustbackfire"] = bf.SerializeToString()

    files[f"{car_root}\\tests\\dynamictests.cartests"] = test_bytes
    return files


def convert_ac1_car_to_evo(
    source_path: Path | str,
    options: Optional[ConvertOptions] = None,
    env: Optional[AceEnvironment] = None,
    catalog: Optional[OfficialAssetCatalog] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> ConversionResult:
    """One-click end-to-end conversion of an AC1 car folder or .zip into an installed AC EVO .kspkg mod."""
    t0 = time.perf_counter()
    opts = options or ConvertOptions()
    env = env or detect_environment()

    def report(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(pct, msg)

    report(5, "Loading official AC EVO schemas & shared catalog...")
    # Ensure descriptor pool is initialized from installed SDK/game
    get_message_class("ModdedCarContentData", env.sdk_editor_exe or env.evo_game_exe)
    catalog = catalog or OfficialAssetCatalog(env)

    report(12, f"Reading AC1 car assets from {Path(source_path).name}...")
    car = load_ac1_car(source_path, skin_name=opts.skin_name, max_lods=opts.max_lods)

    try:
        raw_car_id = re.sub(r"[^a-z0-9_]", "_", (opts.custom_car_id or car.car_id).lower()).strip("_") or "converted_car"
        if len(raw_car_id) > 52:
            cid_hash = hashlib.sha1(raw_car_id.encode("utf-8")).hexdigest()[:8]
            car_id = f"{raw_car_id[:43]}_{cid_hash}"
        else:
            car_id = raw_car_id
        car.car_id = car_id
        car_root = f"content\\cars\\{car_id}"
        all_warnings = list(car.warnings)

        display_name = (
            str(car.ui_info.get("name") or "").strip()
            or car.get_ini("car.ini").get("INFO", {}).get("SCREEN_NAME")
            or car_id.replace("_", " ").title()
        )
        brand = str(car.ui_info.get("brand") or "").strip() or display_name.split()[0]
        year = _infer_year(car.ui_info, display_name)

        report(24, "Discovering gauges, digital displays, exterior lights & blurred wheel nodes...")
        lod0_kn5 = car.kn5_lods[0][1]
        needle_specs = discover_analog_needles(car)
        early_steer_pivot = _find_node_world_pos(lod0_kn5, ("STEER_HR", "STEERING_WHEEL", "STEER_BASE", "STEER_LR"))
        disp_info = discover_display_meshes(car, lod0_kn5, steer_pivot=early_steer_pivot)
        raw_int_lights = discover_interior_light_overrides(car, lod0_kn5)
        interior_light_meshes: Dict[str, Tuple[int, Tuple[float, float, float]]] = {}
        if raw_int_lights:
            for km in lod0_kn5.meshes:
                toks = [t.upper() for t in km.node_path.split("/") if t]
                for tok in reversed(toks):
                    if tok in raw_int_lights:
                        interior_light_meshes.setdefault(tok, (km.material_id, raw_int_lights[tok]))
                        break

        ext_lights = discover_exterior_lights(car, lod0_kn5)
        exterior_light_meshes = {
            k: (s.material_id, s.f1_rgb, s.f2_rgb, s.color_rgb, s.role_tag)
            for k, s in ext_lights.mesh_specs.items()
        }
        popup_rig: Optional[PopupLightsRig] = build_popup_headlight_rig(lod0_kn5, car.popup_lights_anim)

        # Collect ALL high-speed blurred wheel node names from AC1 blurred_objects.ini (prevents ghosting!)
        blur_node_names = set()
        blur_ini = car.get_ini("blurred_objects.ini")
        for bsec_k, bsec in blur_ini.items():
            if bsec_k.upper().startswith("OBJECT_"):
                bname = (bsec.get("NAME") or "").strip()
                if bname and parse_float_str(bsec.get("MIN_SPEED"), 0.0) > 0.0:
                    blur_node_names.add(bname.upper())

        report(28, f"Converting {len(lod0_kn5.materials)} materials, VehicleLights & textures to AC EVO PBR...")
        kn5_tex_bytes = {k: v.data for k, v in lod0_kn5.textures.items()}
        has_display_candidate = bool(disp_info.primary_mesh_paths or disp_info.synthetic_quad_center)
        mat_set = convert_materials_and_textures(
            car_id=car_id,
            ac1_materials=lod0_kn5.materials,
            kn5_textures=kn5_tex_bytes,
            skin_textures=car.skin_textures,
            max_tex_dim=opts.max_texture_size,
            emit_display_material=has_display_candidate,
            interior_light_meshes=interior_light_meshes or None,
            exterior_light_meshes=exterior_light_meshes or None,
        )
        all_warnings.extend(mat_set.warnings)

        report(52, "Converting 3D meshes, coaxial wheel hubs, interior, steering, needles & mirrors...")
        # Inspect AC1 3D rim vs tyre dimensions before finalizing wheel meshes so 'auto' mode NEVER detaches rim & tyre!
        wheel_dims = inspect_ac1_wheel_dimensions(lod0_kn5, mat_set, blur_node_names=blur_node_names)
        effective_tyre_mode = opts.tyre_mesh_mode
        if effective_tyre_mode == "auto" and wheel_dims.get("has_separable_tyres"):
            pre_ft, pre_rt = match_car_tyres(
                car=car,
                catalog=catalog,
                front_rim_diam_m=wheel_dims.get("front_rim_d"),
                rear_rim_diam_m=wheel_dims.get("rear_rim_d"),
            )

            def _evo_tyre_wraps_ac1_rim(tyre_entry, rim_sym_w, rim_d, ac1_tyre_w) -> bool:
                if tyre_entry is None:
                    return False
                evo_w = tyre_entry.mesh_width_m if tyre_entry.mesh_width_m > 0.05 else (tyre_entry.width_mm * 0.001)
                evo_rim_d = tyre_entry.rim_in * 0.0254
                # Rim (including any lateral offset / wheel cover) must sit inside the EVO tyre width
                if rim_sym_w is not None and evo_w < rim_sym_w - 0.014:
                    return False
                # EVO tyre width should stay close to AC1 tyre width so stance & arches match
                if ac1_tyre_w is not None and abs(evo_w - ac1_tyre_w) > 0.050:
                    return False
                # EVO tyre bead diameter must match AC1 rim bead seat (~rim_d - 18mm flange)
                if rim_d is not None and abs(evo_rim_d - (rim_d - 0.018)) > 0.045:
                    return False
                return True

            front_ok = _evo_tyre_wraps_ac1_rim(
                pre_ft, wheel_dims.get("front_rim_sym_w"), wheel_dims.get("front_rim_d"), wheel_dims.get("front_tyre_w")
            )
            rear_ok = True
            if wheel_dims.get("rear_rim_w") is not None:
                rear_ok = _evo_tyre_wraps_ac1_rim(
                    pre_rt, wheel_dims.get("rear_rim_sym_w"), wheel_dims.get("rear_rim_d"), wheel_dims.get("rear_tyre_w")
                )
            if not (front_ok and rear_ok):
                effective_tyre_mode = "ac1"

        synth_quad = (
            (
                disp_info.synthetic_quad_center,
                disp_info.synthetic_quad_right,
                disp_info.synthetic_quad_up,
                disp_info.synthetic_quad_size,
                disp_info.synthetic_quad_bone,
            )
            if (
                disp_info.synthetic_quad_center
                and disp_info.synthetic_quad_right
                and disp_info.synthetic_quad_up
                and disp_info.synthetic_quad_size
            )
            else None
        )
        meshes = convert_meshes(
            car_id=car_id,
            kn5_lods=car.kn5_lods,
            collider_kn5=car.collider_kn5,
            mat_set=mat_set,
            tyre_mesh_mode=effective_tyre_mode,
            analog_needle_nodes=set(needle_specs.keys()),
            display_mesh_paths=disp_info.primary_mesh_paths,
            skip_mesh_paths=disp_info.overlay_skip_paths,
            blur_node_names=blur_node_names,
            popup_rig=popup_rig,
            susp_ini=car.get_ini("suspensions.ini"),
            synthetic_display_quad=synth_quad,
        )
        all_warnings.extend(meshes.warnings)

        report(68, "Converting vehicle physics, drivetrain, suspension, aero & matching tyres...")
        phys = convert_physics(
            car=car,
            catalog=catalog,
            body_bounds_min=meshes.bounds_min,
            body_bounds_max=meshes.bounds_max,
            wheel_positions=meshes.wheel_positions,
            front_rim_diam_m=meshes.front_rim_diam_m or wheel_dims.get("front_rim_d"),
            rear_rim_diam_m=meshes.rear_rim_diam_m or wheel_dims.get("rear_rim_d"),
        )
        all_warnings.extend(phys.warnings)

        report(74, "Porting native AC1 FMOD engine audio (or matching official ACE sound bank)...")
        extra_files: Dict[str, bytes] = {}
        audio = catalog.match_audio(
            turbo=phys.has_turbo,
            redline=phys.redline_rpm,
            car_name_hint=f"{brand} {display_name} {car_id}",
            override_car_id=opts.audio_override_car_id,
        )
        audio_label_out = audio.bank_path
        if opts.audio_mode == "native" and not opts.audio_override_car_id:
            ac1_bank_path = find_ac1_car_bank(car.root_dir, car.car_id)
            if ac1_bank_path is not None:
                native_aud = convert_ac1_native_audio_bank(
                    car_id=car_id,
                    ac1_bank_path=ac1_bank_path,
                    redline_rpm=phys.redline_rpm,
                    env=env,
                    prefer_high_rev=(phys.redline_rpm >= 9600.0),
                )
                if native_aud is not None:
                    extra_files[native_aud.bank_pkg_path] = native_aud.bank_bytes
                    audio = AudioBankPreset(
                        car_id=f"native:{car_id}",
                        bank_path=native_aud.bank_pkg_path,
                        event_int=native_aud.event_int,
                        event_ext=native_aud.event_ext,
                        cylinders=audio.cylinders,
                        turbo=phys.has_turbo,
                        redline=int(round(phys.redline_rpm)),
                        label=f"Native AC1 ({native_aud.ac1_bank_name}, {native_aud.ac1_samples_used}/{native_aud.total_slots} slots)",
                    )

        report(78, "Assembling official .moddedcarcontent, .actor, .scene, lighting, presets & skins...")
        # Body & tyre shadow textures (standalone so both retail game & SDK Editor load with zero warnings)
        has_body_shadow = False
        if car.body_shadow_png:
            bs_ct = convert_raw_texture(car.body_shadow_png, is_srgb=False, max_dim=512, source_name="body_shadow.png")
        else:
            bs_ct = _make_radial_shadow_texture(64)
        extra_files[f"{car_root}\\textures\\body_shadow.texture"] = bs_ct.texture_meta_bytes
        extra_files[f"{car_root}\\textures\\body_shadow.texturemips"] = bs_ct.texture_mips_bytes
        has_body_shadow = True

        ts_ct = _make_radial_shadow_texture(64)
        extra_files[f"{car_root}\\textures\\tyre_shadow.texture"] = ts_ct.texture_meta_bytes
        extra_files[f"{car_root}\\textures\\tyre_shadow.texturemips"] = ts_ct.texture_mips_bytes
        has_tyre_shadow = True

        base_pose_bytes, steer_anim_bytes = build_driver_animations(
            driver_eyes=phys.driver_eyes,
            steer_matrix=meshes.steer_matrix,
            steer_radius_m=meshes.steer_radius_m,
            steer_lock_deg=phys.steer_lock_deg,
            steer_rim_center=meshes.steer_rim_center,
        )
        extra_files[f"{car_root}\\animations\\{car_id}_driver_position.animation"] = base_pose_bytes
        extra_files[f"{car_root}\\animations\\{car_id}_driver_steer.animation"] = steer_anim_bytes

        popup_anim_pkg_path: Optional[str] = None
        if popup_rig and popup_rig.animation_bytes:
            popup_anim_pkg_path = f"{car_root}\\animations\\{car_id}_ext_lights.animation"
            extra_files[popup_anim_pkg_path] = popup_rig.animation_bytes

        # Coherent UI digital cockpit display files (HTML/CSS/JS bound to ModelCurrentCar)
        display_size = (512, 512) if disp_info.screen_aspect < 1.35 else (1024, 512)
        if meshes.has_display_mesh and mat_set.primary_display_mat_path:
            extra_files.update(
                build_digital_display_bundle(
                    car_id=car_id,
                    display_name=display_name,
                    redline_rpm=phys.redline_rpm,
                    has_turbo=phys.has_turbo,
                    has_ers=phys.has_ers,
                    has_drs=phys.has_drs,
                    width=display_size[0],
                    height=display_size[1],
                )
            )

        # Car selector thumbnail from AC1 skin preview.jpg/png (aspect-preserving 1024x1024 matching official EVO UI)
        if car.preview_image:
            thumb_ct = make_car_thumbnail_texture(car.preview_image, size=1024, source_name="preview.jpg")
            thumb_stem = f"{car_id}-preset_mech_1-preset_visual_1"
            extra_files[f"{car_root}\\generated\\thumbnails\\{thumb_stem}.texture"] = thumb_ct.texture_meta_bytes
            extra_files[f"{car_root}\\generated\\thumbnails\\{thumb_stem}.texturemips"] = thumb_ct.texture_mips_bytes

        mod_content_bytes, p1, p2, p3 = _build_modded_car_content(car_id, display_name, brand, year, phys, car.ui_info)
        actor_bytes, scene_bytes = _build_actor_and_scene(
            car_id,
            meshes,
            mat_set,
            phys,
            audio,
            has_body_shadow,
            has_tyre_shadow=has_tyre_shadow,
            is_race_car=(p1 == 1),
            display_size=display_size,
            lights_info=ext_lights,
            popup_lights_anim_path=popup_anim_pkg_path,
        )
        preset_files = _build_presets_and_skins(car_id, display_name, brand, meshes, mat_set, phys)
        inst_files = _build_instruments_and_tests(
            car_id,
            phys,
            needle_specs,
            meshes.matched_needle_bones,
            lights_info=ext_lights,
            is_race_car=(p1 == 1),
        )

        # Combine every official file into one map
        pkg_files: Dict[str, bytes] = {}
        pkg_files[f"{car_root}\\{car_id}.moddedcarcontent"] = mod_content_bytes
        pkg_files[f"{car_root}\\{car_id}.actor"] = actor_bytes
        pkg_files[f"{car_root}\\{car_id}.scene"] = scene_bytes
        pkg_files.update(mat_set.material_files)
        pkg_files.update(mat_set.texture_files)
        pkg_files.update(mat_set.texturemips_files)
        pkg_files.update(extra_files)
        pkg_files.update(meshes.files)
        pkg_files.update(phys.files)
        pkg_files.update(preset_files)
        pkg_files.update(inst_files)

        # Optional unpacked official SDK workspace
        workspace_path: Optional[Path] = None
        app_base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path.cwd()
        if opts.export_sdk_workspace:
            report(82, "Writing unpacked official SDK workspace...")
            ws_base = opts.workspace_dir or (app_base / "evo_sdk_workspaces" / car_id)
            workspace_path = ws_base
            for rel_p, raw in pkg_files.items():
                dest = ws_base / Path(rel_p)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw)

        # Build companion <car_id>.json (official ListCarsResponse JSON; works even without SDK installed!)
        try:
            ListCarsResponse = get_message_class("ListCarsResponse")
            lcr = ListCarsResponse()
            ci = lcr.cars.add()
            ci.name = f"{car_id}_preset_mech_1_preset_visual_1"
            ci.display_name = display_name
            ci.performance_indicator = phys.performance_index
            ci.property_1 = p1
            ci.property_2 = p2
            ci.property_3 = p3
            car_item_json = json_format.MessageToJson(lcr, always_print_fields_with_no_presence=True)
        except KeyError:
            car_item_json = json.dumps(
                {
                    "cars": [
                        {
                            "name": f"{car_id}_preset_mech_1_preset_visual_1",
                            "displayName": display_name,
                            "performanceIndicator": round(float(phys.performance_index), 3),
                            "property1": int(p1),
                            "property2": int(p2),
                            "property3": int(p3),
                        }
                    ]
                },
                indent=2,
                ensure_ascii=False,
            )

        # Determine destination directory
        if opts.output_dir is not None:
            out_dir = Path(opts.output_dir)
        elif opts.install_to_mods:
            out_dir = env.mods_dir
        else:
            out_dir = app_base / "exported_packages"
        out_dir.mkdir(parents=True, exist_ok=True)

        kspkg_path = out_dir / f"{car_id}.kspkg"
        json_path = out_dir / f"{car_id}.json"

        report(88, f"Packing official {kspkg_path.name} ({len(pkg_files)} assets)...")
        writer = KsPkgWriter()
        for rel_p, raw in pkg_files.items():
            writer.add_bytes(rel_p, raw)
        total_entries, total_bytes = writer.write(kspkg_path)
        json_path.write_text(car_item_json, encoding="utf-8")

        elapsed = time.perf_counter() - t0
        res = ConversionResult(
            car_id=car_id,
            display_name=display_name,
            brand=brand,
            year=year,
            kspkg_path=kspkg_path,
            json_path=json_path,
            workspace_path=workspace_path,
            report_path=None,
            kspkg_size_mb=round(total_bytes / (1024 * 1024), 2),
            total_files_packed=total_entries,
            exterior_verts=meshes.total_exterior_verts,
            exterior_tris=meshes.total_exterior_tris,
            interior_verts=meshes.total_interior_verts,
            interior_tris=meshes.total_interior_tris,
            materials_count=len(mat_set.material_files),
            textures_count=len(mat_set.texture_files) + (1 if has_body_shadow else 0),
            front_tyre=Path(phys.front_tyre.tyre_path).stem if phys.front_tyre else "default",
            rear_tyre=Path(phys.rear_tyre.tyre_path).stem if phys.rear_tyre else "default",
            audio_bank=audio.label,
            traction_type=phys.traction_type,
            power_hp=round(phys.max_power_hp, 1),
            mass_kg=round(phys.mass_kg, 1),
            elapsed_sec=round(elapsed, 2),
            warnings=all_warnings,
        )

        # Save detailed conversion report if workspace requested
        if workspace_path is not None:
            rep_p = workspace_path / "conversion_report.json"
            rep_p.write_text(
                json.dumps(
                    {
                        "car_id": res.car_id,
                        "display_name": res.display_name,
                        "brand": res.brand,
                        "year": res.year,
                        "kspkg_path": str(res.kspkg_path),
                        "kspkg_size_mb": res.kspkg_size_mb,
                        "total_files_packed": res.total_files_packed,
                        "exterior_verts": res.exterior_verts,
                        "exterior_tris": res.exterior_tris,
                        "interior_verts": res.interior_verts,
                        "interior_tris": res.interior_tris,
                        "materials_count": res.materials_count,
                        "textures_count": res.textures_count,
                        "front_tyre": res.front_tyre,
                        "rear_tyre": res.rear_tyre,
                        "audio_bank": res.audio_bank,
                        "traction_type": res.traction_type,
                        "power_hp": res.power_hp,
                        "mass_kg": res.mass_kg,
                        "elapsed_sec": res.elapsed_sec,
                        "warnings": res.warnings,
                    },
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            res.report_path = rep_p

        report(100, f"Done! Installed {kspkg_path.name} ({res.kspkg_size_mb} MB) in {res.elapsed_sec}s.")
        return res
    finally:
        car.cleanup()
