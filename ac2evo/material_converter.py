"""AC1 KN5 material -> AC EVO official MaterialData (.material) PBR converter."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .ac1_reader import Ac1Material
from .proto_loader import get_message_class
from .texture_converter import (
    ConvertedTexture,
    bake_ac1_detail_albedo,
    convert_raw_texture,
    extract_alpha_mask_texture,
    is_flat_normal_map,
    make_solid_texture,
    split_ac1_txmaps,
)

# MaterialBlendMode enum (Renderer.proto)
BLEND_OPAQUE = 0
BLEND_ALPHA_TO_COVERAGE = 1
BLEND_ALPHA_BLEND = 2
BLEND_ALPHA_TEST = 4

# MaterialCullMode enum (Renderer.proto)
CULL_FRONT = 0   # Note: in AC EVO official mats, standard exterior culling is 0 (default)
CULL_BACK = 1
CULL_NONE = 2


def sanitize_name(name: str, max_len: int = 56) -> str:
    s = re.sub(r"[^a-zA-Z0-9_]+", "_", name).strip("_").lower() or "mat"
    if len(s) > max_len:
        h = hashlib.sha1(name.encode("utf-8", errors="replace")).hexdigest()[:8]
        s = f"{s[: max_len - 9]}_{h}"
    return s


@dataclass
class ConvertedMaterialSet:
    # pkg_rel_path -> serialized bytes
    material_files: Dict[str, bytes] = field(default_factory=dict)
    texture_files: Dict[str, bytes] = field(default_factory=dict)      # .texture
    texturemips_files: Dict[str, bytes] = field(default_factory=dict)  # .texturemips
    # AC1 material_id -> (evo_batch_name, evo_material_pkg_path, category)
    mat_map: Dict[int, Tuple[str, str, str]] = field(default_factory=dict)
    primary_skin_mat_path: Optional[str] = None
    primary_rim_mat_path: Optional[str] = None
    primary_disc_mat_path: Optional[str] = None
    primary_display_mat_path: Optional[str] = None
    mirror_mat_paths: Dict[str, str] = field(default_factory=dict)
    light_batch_names: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def _set_var_float(mat_msg, key: str, val: float) -> None:
    mat_msg.variables[key].asFloat = float(val)


def _set_var_vec2(mat_msg, key: str, x: float, y: float) -> None:
    v = mat_msg.variables[key].asVector2
    v.x = float(x)
    v.y = float(y)


def _set_var_vec3(mat_msg, key: str, x: float, y: float, z: float) -> None:
    v = mat_msg.variables[key].asVector3
    v.x = float(x)
    v.y = float(y)
    v.z = float(z)


def _set_var_vec4(mat_msg, key: str, x: float, y: float, z: float, w: float = 1.0) -> None:
    v = mat_msg.variables[key].asVector4
    v.x = float(x)
    v.y = float(y)
    v.z = float(z)
    v.w = float(w)


def _set_res(mat_msg, key: str, tex_path: str, slot: int = 0) -> None:
    r = mat_msg.resources[key]
    r.slot = slot
    r.texture = tex_path


def classify_ac1_material(mat: Ac1Material) -> str:
    """Classify an AC1 material into a semantic EVO role."""
    sh = mat.shader.lower()
    nm = mat.name.lower()
    if "mirro" in nm or "mirror" in sh:
        return "mirror"
    # Opaque black glass frit/ceramic trim (e.g. BlackGlass, EXT_Glass_Black with blend_mode==0)
    # must stay opaque glossy black rather than becoming transparent glass!
    is_black_glass_frit = (
        mat.blend_mode == 0
        and not mat.alpha_tested
        and "windscreen" not in sh
        and any(k in nm for k in ("blackglass", "glass_black", "black_glass", "darkglass"))
    )
    if is_black_glass_frit:
        return "gloss_black"
    if (
        "windscreen" in sh
        or "brokenglass" in sh
        or "glass" in nm
        or "window" in nm
        or "windshield" in nm
        or (mat.blend_mode == 1 and any(k in nm for k in ("glass", "lens", "vis", "clear", "tint")))
    ):
        is_int_glass = (
            "windscreen" in sh
            or any(k in nm for k in ("int_", "interior", "gauge", "cluster", "windscreen_in"))
        )
        return "glass_int" if is_int_glass else "glass_ext"
    if any(k in sh for k in ("tyre", "tire")) or any(k in nm for k in ("tyre", "tire", "sidewall", "tread")):
        return "tyre"
    if "brakedisc" in sh or "brake_disc" in nm or "disc" in nm or "rotor" in nm:
        return "disc"
    if any(k in nm for k in ("caliper", "brembo")):
        return "caliper"
    if any(k in nm for k in ("int_", "interior", "cockpit", "dash", "seat", "leather", "alcantara", "carpet", "steer", "stwheel", "gauge", "needle")):
        return "interior"
    if any(k in nm for k in ("rim", "wheel", "alloy", "spoke")) and not any(
        ex in nm for ex in ("steer", "stwheel", "badge", "logo", "cap", "bolt", "lug", "nut", "well")
    ):
        return "rim"
    if any(k in nm for k in ("light", "lamp", "tail", "headlight", "brake_light", "blinker", "emissive", "led", "glow")) or (
        sum(mat.get_vec3("ksEmissive")) > 0.05
    ):
        return "light"
    # Pitch-black body trim (e.g. body_black with ksAmbient=0, ksDiffuse=0) is trim, not primary car paint
    if mat.get_float("ksDiffuse", 0.5) <= 0.01 and mat.get_float("ksAmbient", 0.5) <= 0.02 and "black" in nm:
        return "generic"
    if (
        "damage_dirt" in sh
        or "carpaint" in nm
        or "ext_skin" in nm
        or "body" in nm
        or "paint" in nm
        or "chassis_ext" in nm
        or (sh == "ksperpixelmultimap" and any(k in nm for k in ("car", "ext", "skin", "livery", "fender", "hood", "door")))
    ):
        return "paint"
    return "generic"


def _build_official_mirror_material(MatMsg, slot_idx: int) -> bytes:
    """Build mirror_0/1/2 material inheriting Kunos common_assets mirror base (pure chrome mirror, not matte gray)."""
    mm = MatMsg()
    mm.materialType = "UberVehicleMaterial"
    mm.baseMaterialPath = f"content\\cars\\common_assets\\materials\\mirror_{slot_idx}.material"
    mm.blendMode = BLEND_OPAQUE
    mm.depthMode = 0
    mm.cullMode = CULL_FRONT
    _set_var_float(mm, "AmbientOcclusion", 1.0)
    _set_var_float(mm, "Base_AmbientOcclusion", 1.0)
    _set_var_vec4(mm, "Base_Basecolor", 1.0, 0.99999, 0.99999, 0.0)
    _set_var_float(mm, "Base_HasAmbientOcclusionMap", 0.0)
    _set_var_float(mm, "Base_HasBaseColorMap", 0.0)
    _set_var_float(mm, "Base_HasNormalMap", 0.0)
    _set_var_float(mm, "Base_HasRoughnessMap", 0.0)
    _set_var_float(mm, "Base_Metalness", 1.0)
    _set_var_float(mm, "Base_Roughness", 0.0)
    _set_var_float(mm, "Base_Reflectance", 0.5)
    _set_var_float(mm, "Base_MicroShadows", 0.225)
    _set_var_float(mm, "Base_NormalScale", 1.0)
    _set_var_float(mm, "Base_Triplanar", 0.0)
    _set_var_vec3(mm, "Base_TriplanarScale", 1.0, 1.0, 1.0)
    _set_var_float(mm, "Base_TriplanarSharpness", 5.0)
    _set_var_vec2(mm, "Base_UVscale", 1.0, 1.0)
    _set_var_float(mm, "Global_AmbientOcclusionLevel", 0.0)
    _set_var_float(mm, "Reflectance", 0.5)
    _set_var_float(mm, "Roughness", 0.0)
    _set_var_vec2(mm, "UVscale", 1.0, 1.0)
    _set_res(mm, "Base_BaseColorMap", r"editor\textures\default_material\albedo2.texture")
    _set_res(mm, "Base_NormalMap", r"editor\textures\default_material\normal.texture")
    _set_res(mm, "Base_RoughnessMap", r"editor\textures\default_material\roughness.texture")
    _set_res(mm, "RoughnessMap", r"editor\textures\default_material\roughness2.texture")
    _set_res(mm, "txDiffuse", r"editor\textures\default_material\albedo2.texture")
    _set_res(mm, "txRoughness", r"editor\textures\default_material\roughness2.texture")
    return mm.SerializeToString()


def _build_official_display_material(MatMsg) -> bytes:
    """Build cockpit display material inheriting Kunos INT_DISPLAY.material for Coherent UI HTML rendering."""
    dm = MatMsg()
    dm.materialType = "UberVehicleInteriorMaterial"
    dm.baseMaterialPath = r"content\cars\common_assets\materials\INT_DISPLAY.material"
    dm.blendMode = BLEND_OPAQUE
    dm.depthMode = 0
    dm.cullMode = CULL_FRONT
    _set_var_float(dm, "AmbientOcclusion", 1.0)
    _set_var_float(dm, "Base_AmbientOcclusion", 0.30)
    _set_var_vec4(dm, "Base_Basecolor", 0.011, 0.014, 0.016, 0.0)
    _set_var_float(dm, "Base_ClearCoat", 0.20)
    _set_var_float(dm, "Base_ClearCoatRoughness", 0.20)
    _set_var_float(dm, "Base_HasAmbientOcclusionMap", 0.0)
    _set_var_float(dm, "Base_HasBaseColorMap", 0.0)
    _set_var_float(dm, "Base_HasEmissiveMap", 0.0)
    _set_var_float(dm, "Base_HasNormalMap", 0.0)
    _set_var_float(dm, "Base_HasRoughnessMap", 0.0)
    _set_var_float(dm, "Base_MicroShadows", 0.225)
    _set_var_float(dm, "Base_NormalScale", 1.0)
    _set_var_float(dm, "Base_Reflectance", 0.30)
    _set_var_float(dm, "Base_Roughness", 0.25)
    _set_var_float(dm, "Base_Triplanar", 0.0)
    _set_var_vec3(dm, "Base_TriplanarScale", 1.0, 1.0, 1.0)
    _set_var_float(dm, "Base_TriplanarSharpness", 5.0)
    _set_var_vec2(dm, "Base_UVscale", 1.0, 1.0)
    _set_var_float(dm, "Global_AmbientOcclusionLevel", 1.0)
    _set_var_float(dm, "Reflectance", 0.5)
    _set_var_float(dm, "Roughness", 0.8)
    _set_var_vec2(dm, "UVscale", 1.0, 1.0)
    _set_res(dm, "RoughnessMap", r"editor\textures\default_material\roughness2.texture")
    _set_res(dm, "txDiffuse", r"editor\textures\default_material\albedo2.texture")
    _set_res(dm, "txRoughness", r"editor\textures\default_material\roughness2.texture")
    return dm.SerializeToString()


def convert_materials_and_textures(
    car_id: str,
    ac1_materials: List[Ac1Material],
    kn5_textures: Dict[str, bytes],
    skin_textures: Dict[str, bytes],
    max_tex_dim: int = 1024,
    emit_display_material: bool = False,
) -> ConvertedMaterialSet:
    """Convert all AC1 KN5 materials & referenced textures into AC EVO protobuf assets."""
    MatMsg = get_message_class("MaterialData")
    out = ConvertedMaterialSet()
    car_root = f"content\\cars\\{car_id}"

    # Build case-insensitive texture lookup (skin overrides KN5 embedded textures!)
    tex_pool: Dict[str, bytes] = {}
    for k, v in kn5_textures.items():
        tex_pool[k.lower()] = v
    for k, v in skin_textures.items():
        tex_pool[k.lower()] = v

    # Cache converted textures by (lower_name, is_srgb, scale_bucket) -> pkg_path
    converted_tex_cache: Dict[Tuple[str, bool, int], str] = {}
    split_maps_cache: Dict[str, Tuple[str, str]] = {}
    baked_detail_cache: Dict[Tuple[str, str, bool, int], str] = {}
    alpha_mask_cache: Dict[str, str] = {}

    def lookup_raw(ac1_tex_name: str) -> Optional[bytes]:
        if not ac1_tex_name:
            return None
        key_low = ac1_tex_name.lower()
        raw = tex_pool.get(key_low)
        if raw is None:
            base = key_low.replace("/", "\\").split("\\")[-1]
            raw = tex_pool.get(base)
        return raw

    def _register_converted_tex(stem: str, ct: ConvertedTexture) -> str:
        safe_stem = sanitize_name(stem, max_len=56)
        tex_pkg = f"{car_root}\\textures\\{safe_stem}.texture"
        mips_pkg = tex_pkg + "mips"
        idx = 1
        while tex_pkg in out.texture_files:
            tex_pkg = f"{car_root}\\textures\\{safe_stem}_{idx}.texture"
            mips_pkg = tex_pkg + "mips"
            idx += 1
        out.texture_files[tex_pkg] = ct.texture_meta_bytes
        out.texturemips_files[mips_pkg] = ct.texture_mips_bytes
        return tex_pkg

    def ensure_texture(ac1_tex_name: str, is_srgb: bool, suffix: str = "", rgb_scale: float = 1.0) -> Optional[str]:
        raw = lookup_raw(ac1_tex_name)
        if raw is None:
            return None
        key_low = ac1_tex_name.lower()
        sb = int(round(max(0.05, min(1.0, rgb_scale)) * 20))
        cache_key = (key_low + suffix, is_srgb, sb)
        if cache_key in converted_tex_cache:
            return converted_tex_cache[cache_key]

        scale_tag = f"_d{sb}" if sb < 20 else ""
        stem = sanitize_name(ac1_tex_name.rsplit(".", 1)[0]) + suffix + scale_tag
        ct: ConvertedTexture = convert_raw_texture(
            raw, is_srgb=is_srgb, max_dim=max_tex_dim, source_name=ac1_tex_name, rgb_scale=(sb / 20.0)
        )
        tex_pkg = _register_converted_tex(stem, ct)
        converted_tex_cache[cache_key] = tex_pkg
        return tex_pkg

    def ensure_baked_detail(diff_name: str, detail_name: str, is_paint: bool, rgb_scale: float = 1.0) -> Optional[str]:
        diff_raw = lookup_raw(diff_name)
        detail_raw = lookup_raw(detail_name)
        if diff_raw is None or detail_raw is None:
            return None
        sb = int(round(max(0.05, min(1.0, rgb_scale)) * 20))
        ck = (diff_name.lower(), detail_name.lower(), is_paint, sb)
        if ck in baked_detail_cache:
            return baked_detail_cache[ck]
        scale_tag = f"_d{sb}" if sb < 20 else ""
        stem = sanitize_name(diff_name.rsplit(".", 1)[0]) + "_" + sanitize_name(detail_name.rsplit(".", 1)[0]) + scale_tag
        ct = bake_ac1_detail_albedo(
            diff_raw,
            detail_raw,
            max_dim=max_tex_dim,
            is_paint=is_paint,
            source_name=f"{diff_name}+{detail_name}",
            rgb_scale=(sb / 20.0),
        )
        tex_pkg = _register_converted_tex(stem, ct)
        baked_detail_cache[ck] = tex_pkg
        return tex_pkg

    def ensure_alpha_mask(ac1_tex_name: str) -> Optional[str]:
        raw = lookup_raw(ac1_tex_name)
        if raw is None:
            return None
        kl = ac1_tex_name.lower()
        if kl in alpha_mask_cache:
            return alpha_mask_cache[kl]
        stem = sanitize_name(ac1_tex_name.rsplit(".", 1)[0]) + "_mask"
        ct = extract_alpha_mask_texture(raw, rgb_fill=(14, 14, 14), max_dim=min(max_tex_dim, 512), source_name=ac1_tex_name)
        tex_pkg = _register_converted_tex(stem, ct)
        alpha_mask_cache[kl] = tex_pkg
        return tex_pkg

    def ensure_split_txmaps(ac1_maps_name: str) -> Optional[Tuple[str, str]]:
        if not ac1_maps_name:
            return None
        key_low = ac1_maps_name.lower()
        if key_low in split_maps_cache:
            return split_maps_cache[key_low]
        raw = tex_pool.get(key_low) or tex_pool.get(key_low.replace("/", "\\").split("\\")[-1])
        if raw is None:
            return None
        rough_ct, metal_ct = split_ac1_txmaps(raw, max_dim=min(max_tex_dim, 512))
        stem = sanitize_name(ac1_maps_name.rsplit(".", 1)[0], max_len=52)
        r_pkg = f"{car_root}\\textures\\{stem}_r.texture"
        m_pkg = f"{car_root}\\textures\\{stem}_m.texture"
        out.texture_files[r_pkg] = rough_ct.texture_meta_bytes
        out.texturemips_files[r_pkg + "mips"] = rough_ct.texture_mips_bytes
        out.texture_files[m_pkg] = metal_ct.texture_meta_bytes
        out.texturemips_files[m_pkg + "mips"] = metal_ct.texture_mips_bytes
        split_maps_cache[key_low] = (r_pkg, m_pkg)
        return (r_pkg, m_pkg)

    used_mat_names: Dict[str, int] = {}

    def _ensure_mirror_materials() -> str:
        if "MIRROR_0" not in out.mirror_mat_paths:
            for slot_idx in (0, 1, 2):
                mp = f"{car_root}\\materials\\mirror_{slot_idx}.material"
                out.material_files[mp] = _build_official_mirror_material(MatMsg, slot_idx)
                out.mirror_mat_paths[f"MIRROR_{slot_idx}"] = mp
        return out.mirror_mat_paths["MIRROR_0"]

    for mat_idx, amat in enumerate(ac1_materials):
        cat = classify_ac1_material(amat)

        # Official Kunos mirror_0/1/2 materials (mesh_converter routes center/left/right meshes to MIRROR_0/1/2)
        if cat == "mirror":
            mirror_mat_pkg = _ensure_mirror_materials()
            out.mat_map[mat_idx] = ("MIRROR_0", mirror_mat_pkg, "mirror")
            continue

        base_name = sanitize_name(amat.name)
        count = used_mat_names.get(base_name, 0)
        used_mat_names[base_name] = count + 1
        unique_name = f"{base_name}_{count}" if count > 0 else base_name

        # Canonical batch names required by AC EVO CarRenderer (EXT_SKIN, EXT_RIM, EXT_DISC)
        if cat == "paint" and out.primary_skin_mat_path is None:
            batch_name = "EXT_SKIN"
            mat_filename = "ext_skin.material"
        elif cat == "rim" and out.primary_rim_mat_path is None:
            batch_name = "EXT_RIM"
            mat_filename = "ext_rim.material"
        elif cat == "disc" and out.primary_disc_mat_path is None:
            batch_name = "EXT_DISC"
            mat_filename = "ext_disc.material"
        else:
            batch_name = unique_name.upper()
            mat_filename = f"{unique_name}.material"

        mat_pkg = f"{car_root}\\materials\\{mat_filename}"
        msg = MatMsg()

        # Resolve AC1 texture slots
        tx_diff_slot = amat.textures.get("txDiffuse") or ""
        tx_detail_slot = amat.textures.get("txDetail") or ""
        tx_diff = tx_diff_slot or tx_detail_slot
        tx_norm = amat.textures.get("txNormal") or amat.textures.get("txNormalDetail") or ""
        tx_maps = amat.textures.get("txMaps") or ""

        ks_ambient = amat.get_float("ksAmbient", 0.4)
        ks_diffuse = amat.get_float("ksDiffuse", 0.6)
        ks_spec = amat.get_float("ksSpecular", 0.3)
        ks_spec_exp = amat.get_float("ksSpecularEXP", 40.0)
        ks_emissive = amat.get_vec3("ksEmissive", (0.0, 0.0, 0.0))
        ks_alpha_ref = amat.get_float("ksAlphaRef", 0.5)
        fresnel_max = amat.get_float("fresnelMaxLevel", 0.3)
        use_detail = amat.get_float("useDetail", 0.0) >= 0.5

        if cat in ("glass_ext", "glass_int"):
            # Official Kunos VehicleGlass / VehicleWindow inheriting common_assets EXT_WINDOWS / INT_WINDOWS.
            # Critical PBR invariant verified in content.kspkg: Reflectance=0.0, Metalness=1.0, Roughness=0.0,
            # SecondSpecularLobe_Intensity=0.0, Refraction_Transmission=0.0 (fixing inverted/muddy reflections!).
            is_int_glass = (cat == "glass_int")
            is_gauge_glass = any(k in amat.name.lower() for k in ("gauge", "cluster", "dial"))
            if is_int_glass:
                opacity = 0.04 if is_gauge_glass else 0.10
                msg.materialType = "VehicleWindow"
                msg.baseMaterialPath = r"content\cars\common_assets\materials\INT_WINDOWS.material"
                msg.blendMode = BLEND_ALPHA_BLEND
                msg.depthMode = 0
                msg.cullMode = CULL_FRONT
                _set_var_float(msg, "blendMode", 1.0)
                _set_var_float(msg, "cullMode", 0.0)
                _set_var_float(msg, "AmbientOcclusion", 0.6)
                _set_var_float(msg, "Anisotropy", 0.0)
                _set_var_float(msg, "Gloss", 1.0)
                _set_var_float(msg, "EdgeThickness", 0.12 if is_gauge_glass else 0.25)
                _set_var_float(msg, "R_1", 1.0)
                _set_var_float(msg, "NormalScale", 1.0)
                _set_var_float(msg, "Rain_Intensity", 0.0)
                _set_var_vec4(msg, "Basecolor", 0.123, 0.208, 0.223, 0.235)
                _set_var_vec4(msg, "ksBaseColor", 0.031, 0.031, 0.031, 0.992)
                _set_var_float(msg, "OpacityOverride", opacity)
                _set_var_float(msg, "UseOpacityOverride", 1.0)
                _set_var_float(msg, "ksTransparancy", 0.94 if is_gauge_glass else 0.88)
                _set_var_float(msg, "ksRoughness", 1.0)
                _set_var_float(msg, "ksMetalness", 0.0)
                _set_var_float(msg, "ksNormalScale", 1.0)
                _set_var_float(msg, "Refraction_HasOpacityMap", 0.0)
                _set_var_float(msg, "Refraction_Transmission", 0.0)
                _set_var_float(msg, "Refraction_Opacity", 0.0)
                _set_var_float(msg, "Reflectance", 0.0)
                _set_var_float(msg, "Roughness", 0.0)
                _set_var_float(msg, "Metalness", 1.0)
                _set_var_vec2(msg, "UVscale", 1.0, 1.0)
            else:
                opacity = 0.25
                msg.materialType = "VehicleGlass"
                msg.baseMaterialPath = r"content\cars\common_assets\materials\EXT_WINDOWS.material"
                msg.blendMode = BLEND_ALPHA_BLEND
                msg.depthMode = 0
                msg.cullMode = CULL_FRONT
                _set_var_float(msg, "blendMode", 1.0)
                _set_var_float(msg, "cullMode", 0.0)
                _set_var_float(msg, "AmbientOcclusion", 0.8)
                _set_var_float(msg, "Anisotropy", 0.0)
                _set_var_float(msg, "Gloss", 1.0)
                _set_var_float(msg, "EdgeThickness", 1.1)
                _set_var_float(msg, "Iridescence_Mask", 0.1)
                _set_var_float(msg, "Iridescence_Thickness", 1.0)
                _set_var_float(msg, "R_1", 1.0)
                _set_var_float(msg, "SecondSpecularLobe_Reflectance", 0.5)
                _set_var_float(msg, "SecondSpecularLobe_Intensity", 0.0)
                _set_var_vec4(msg, "Basecolor", 0.241, 0.295, 0.305, 0.235)
                _set_var_vec4(msg, "ksBaseColor", 0.031, 0.031, 0.031, 0.992)
                _set_var_float(msg, "OpacityOverride", opacity)
                _set_var_float(msg, "UseOpacityOverride", 1.0)
                _set_var_float(msg, "ksTransparancy", 0.80)
                _set_var_float(msg, "ksRoughness", 1.0)
                _set_var_float(msg, "ksMetalness", 0.0)
                _set_var_float(msg, "ksNormalScale", 1.0)
                _set_var_float(msg, "Refraction_HasOpacityMap", 0.0)
                _set_var_float(msg, "Refraction_Transmission", 0.0)
                _set_var_float(msg, "Refraction_Opacity", 0.0)
                _set_var_float(msg, "Refraction_Roughness", 0.0)
                _set_var_float(msg, "Reflectance", 0.0)
                _set_var_float(msg, "Roughness", 0.0)
                _set_var_float(msg, "Metalness", 1.0)
                _set_var_vec2(msg, "UVscale", 1.0, 1.0)
        else:
            # UberVehicleMaterial / UberVehicleInteriorMaterial (verified standard AC EVO vehicle shader)
            msg.materialType = "UberVehicleInteriorMaterial" if cat == "interior" else "UberVehicleMaterial"
            is_pitch_black = (cat == "gloss_black") or (
                ks_diffuse <= 0.01 and ks_ambient <= 0.02 and cat not in ("light", "glass_ext", "glass_int")
            )
            is_null_diff = tx_diff_slot.lower().replace("/", "\\").split("\\")[-1] in ("", "null.dds", "null.png")
            same_diff_norm = bool(tx_diff_slot and tx_norm and tx_diff_slot.lower() == tx_norm.lower())
            # Cutout decals/grilles/stitches whose opacity alpha lives inside txNormal while diffuse is NULL or identical
            uses_norm_cutout = bool(
                tx_norm and (amat.blend_mode == 1 or amat.alpha_tested) and (same_diff_norm or (is_null_diff and is_pitch_black))
            )

            if amat.alpha_tested:
                msg.blendMode = BLEND_ALPHA_TO_COVERAGE
                msg.alphaToCoverageCutoff = max(0.1, min(0.9, ks_alpha_ref))
                msg.alphaTestCutoff = max(0.1, min(0.9, ks_alpha_ref))
            elif uses_norm_cutout:
                msg.blendMode = BLEND_ALPHA_TO_COVERAGE
                msg.alphaToCoverageCutoff = 0.45
                msg.alphaTestCutoff = 0.45
            elif amat.blend_mode == 1:
                msg.blendMode = BLEND_ALPHA_BLEND
            elif amat.blend_mode == 2:
                msg.blendMode = BLEND_ALPHA_TO_COVERAGE
            else:
                msg.blendMode = BLEND_OPAQUE
            msg.depthMode = 0
            msg.cullMode = CULL_FRONT

            # Default editor fallback resources expected by UberVehicleMaterial
            _set_res(msg, "txDiffuse", r"editor\textures\default_material\albedo2.texture")
            _set_res(msg, "txRoughness", r"editor\textures\default_material\roughness2.texture")
            _set_res(msg, "RoughnessMap", r"editor\textures\default_material\roughness2.texture")

            # Estimate scalar PBR roughness / metalness / clearcoat from AC1 parameters
            # AC1 ksSpecularEXP ranges ~5 (matte) .. 250+ (mirror glossy)
            est_rough = max(0.16, min(0.92, 1.0 - (min(ks_spec_exp, 200.0) / 200.0) ** 0.45 * 0.80))
            est_metal = 0.0
            est_cc = 0.0
            est_cc_rough = 0.07

            if cat == "paint":
                est_rough = 0.26
                est_metal = max(0.15, min(0.45, fresnel_max * 0.45))
                est_cc = 0.92
                est_cc_rough = 0.07
            elif cat == "gloss_black":
                est_rough = 0.08
                est_metal = 0.05
                est_cc = 0.90
                est_cc_rough = 0.05
            elif cat in ("rim", "disc"):
                est_rough = min(est_rough, 0.30)
                est_metal = 0.85
            elif cat == "caliper":
                est_rough = 0.25
                est_metal = 0.35
                est_cc = 0.6
            elif cat == "tyre":
                est_rough = 0.78
                est_metal = 0.0
            elif cat == "interior":
                est_rough = max(0.48, est_rough)
                est_metal = 0.04 if ks_spec < 0.5 else 0.35
            elif cat == "light":
                est_rough = 0.14
                est_metal = 0.2
                est_cc = 0.8
            elif "chrome" in amat.name.lower() or (
                "reflection" in amat.shader.lower() and fresnel_max >= 0.75 and ks_spec >= 0.6
            ):
                est_rough = min(est_rough, 0.16)
                est_metal = max(0.75, min(0.95, fresnel_max))

            # Compute AC1 diffuse darkening factor (baked directly into texture RGB since UberVehicleMaterial
            # uses Base_BaseColorMap directly without multiplying by Base_Basecolor!)
            rgb_scale = 1.0
            if not is_pitch_black and cat not in ("paint", "light", "glass_ext", "glass_int", "rim", "gloss_black") and max(ks_diffuse, ks_ambient) < 0.22:
                rgb_scale = max(0.15, min(1.0, (max(ks_diffuse, ks_ambient) / 0.22) ** 1.15))

            # Resolve diffuse/albedo with AC1 detail-texture & cutout-mask handling
            diff_pkg: Optional[str] = None
            used_alpha_mask = False
            if uses_norm_cutout:
                diff_pkg = ensure_alpha_mask(tx_norm)
                used_alpha_mask = diff_pkg is not None
            elif is_pitch_black:
                # Pitch-black solid AC1 material (e.g. underside, body_black, stwheel_plastic_shiny):
                # leave Base_HasBaseColorMap=0 so UberVehicleMaterial renders true dark Base_Basecolor!
                diff_pkg = None
            elif use_detail and tx_diff_slot and tx_detail_slot and not is_null_diff:
                diff_pkg = ensure_baked_detail(tx_diff_slot, tx_detail_slot, is_paint=(cat == "paint"), rgb_scale=rgb_scale)
            elif not is_null_diff:
                diff_pkg = ensure_texture(tx_diff, is_srgb=True, rgb_scale=rgb_scale)

            # Skip dummy uniform normal maps (e.g. FLAT_NM.dds) which cause micro-sparkling artifacts
            norm_raw = lookup_raw(tx_norm)
            if norm_raw is not None and is_flat_normal_map(norm_raw):
                norm_pkg = None
            else:
                norm_pkg = ensure_texture(tx_norm, is_srgb=False)

            # For car paint, smooth scalar PBR + clearcoat avoids GGX fireflies from raw AC1 txMaps
            maps_pair = ensure_split_txmaps(tx_maps) if (tx_maps and cat != "paint" and not is_pitch_black) else None

            if diff_pkg:
                _set_res(msg, "Base_BaseColorMap", diff_pkg)
                _set_res(msg, "txDiffuse", diff_pkg)
                _set_var_float(msg, "Base_HasBaseColorMap", 1.0)
                _set_var_float(msg, "HasBaseColorMap", 1.0)
                _set_var_float(msg, "ksHasBaseColorMap", 1.0)
                _set_var_vec4(msg, "Base_Basecolor", 1.0, 1.0, 1.0, 1.0)
                _set_var_vec4(msg, "ksBaseColor", 1.0, 1.0, 1.0, 1.0)
            else:
                # Neutral visible shade derived from ksDiffuse (or dark black when AC1 specifies 0)
                if is_pitch_black:
                    c = 0.018
                else:
                    c = max(0.08, min(0.9, ks_diffuse if ks_diffuse > 0.05 else max(0.06, ks_ambient)))
                _set_var_float(msg, "Base_HasBaseColorMap", 0.0)
                _set_var_float(msg, "HasBaseColorMap", 0.0)
                _set_var_float(msg, "ksHasBaseColorMap", 0.0)
                _set_var_vec4(msg, "Base_Basecolor", c, c, c, 1.0)
                _set_var_vec4(msg, "ksBaseColor", c, c, c, 1.0)

            if norm_pkg:
                _set_res(msg, "Base_NormalMap", norm_pkg)
                _set_var_float(msg, "Base_HasNormalMap", 1.0)
                _set_var_float(msg, "HasNormalMap", 1.0)
                _set_var_float(msg, "ksHasNormalMap", 1.0)
                _set_var_float(msg, "Base_NormalScale", 1.0)
                _set_var_float(msg, "ksNormalScale", 1.0)
            else:
                _set_var_float(msg, "Base_HasNormalMap", 0.0)
                _set_var_float(msg, "Base_NormalScale", 0.0)

            if maps_pair is not None:
                r_pkg, m_pkg = maps_pair
                _set_res(msg, "Base_RoughnessMap", r_pkg)
                _set_res(msg, "Base_MetalnessMap", m_pkg)
                _set_var_float(msg, "Base_HasRoughnessMap", 1.0)
                _set_var_float(msg, "Base_HasMetalnessMap", 1.0)
                _set_var_float(msg, "Base_Roughness", 1.0)
                _set_var_float(msg, "Base_Metalness", 1.0)
            else:
                _set_var_float(msg, "Base_HasRoughnessMap", 0.0)
                _set_var_float(msg, "Base_HasMetalnessMap", 0.0)
                _set_var_float(msg, "Base_Roughness", est_rough)
                _set_var_float(msg, "Base_Metalness", est_metal)

            # Opacity map for alpha-tested / alpha-blended decals using diffuse alpha
            if (amat.alpha_tested or amat.blend_mode in (1, 2)) and diff_pkg:
                _set_res(msg, "Base_OpacityMap", diff_pkg)
                _set_var_float(msg, "Base_HasOpacityMap", 1.0)
            else:
                _set_var_float(msg, "Base_HasOpacityMap", 0.0)

            _set_var_float(msg, "Base_HasAmbientOcclusionMap", 0.0)
            _set_var_float(msg, "Base_AmbientOcclusion", 1.0)
            _set_var_float(msg, "Base_Reflectance", 0.5)
            _set_var_float(msg, "Reflectance", 0.5)
            _set_var_float(msg, "Roughness", est_rough)
            _set_var_float(msg, "ksRoughness", est_rough)
            _set_var_float(msg, "ksMetalness", est_metal)
            _set_var_float(msg, "ksF0Percentage", 1.0)
            _set_var_float(msg, "ksTransparancy", 1.0)
            _set_var_float(msg, "Base_ClearCoat", est_cc)
            _set_var_float(msg, "Base_ClearCoatRoughness", est_cc_rough)
            _set_var_float(msg, "Base_MicroShadows", 0.2)
            _set_var_float(msg, "Base_Triplanar", 0.0)
            _set_var_vec3(msg, "Base_TriplanarScale", 1.0, 1.0, 1.0)
            _set_var_float(msg, "Base_TriplanarSharpness", 5.0)
            _set_var_vec2(msg, "Base_UVscale", 1.0, 1.0)
            _set_var_vec2(msg, "Base_UVoffset", 0.0, 0.0)

            em_sum = sum(ks_emissive)
            if em_sum > 0.02:
                em_max = max(ks_emissive)
                _set_var_vec4(
                    msg,
                    "Base_EmissiveColor",
                    ks_emissive[0] / max(em_max, 1e-4),
                    ks_emissive[1] / max(em_max, 1e-4),
                    ks_emissive[2] / max(em_max, 1e-4),
                    1.0,
                )
                _set_var_float(msg, "Base_EmissiveIntensity", min(15.0, em_max))
            else:
                _set_var_vec4(msg, "Base_EmissiveColor", 0.0, 0.0, 0.0, 0.0)
                _set_var_float(msg, "Base_EmissiveIntensity", 0.0)

        out.material_files[mat_pkg] = msg.SerializeToString()
        out.mat_map[mat_idx] = (batch_name, mat_pkg, cat)

        if cat == "paint" and out.primary_skin_mat_path is None:
            out.primary_skin_mat_path = mat_pkg
        elif cat == "rim" and out.primary_rim_mat_path is None:
            out.primary_rim_mat_path = mat_pkg
        elif cat == "disc" and out.primary_disc_mat_path is None:
            out.primary_disc_mat_path = mat_pkg
        elif cat == "light":
            out.light_batch_names.append(batch_name)

    # Always guarantee dedicated mirror_0/1/2 materials exist so mesh_converter can route any mirror mesh cleanly
    _ensure_mirror_materials()

    # Dedicated Coherent UI digital display material inheriting Kunos INT_DISPLAY.material
    if emit_display_material:
        disp_mat_pkg = f"{car_root}\\materials\\int_display.material"
        out.material_files[disp_mat_pkg] = _build_official_display_material(MatMsg)
        out.primary_display_mat_path = disp_mat_pkg

    # Guarantee EXT_SKIN, EXT_RIM, and EXT_DISC exist even if heuristics didn't tag one
    if out.primary_skin_mat_path is None:
        fallback_skin = f"{car_root}\\materials\\ext_skin.material"
        m = MatMsg()
        m.materialType = "UberVehicleMaterial"
        _set_var_vec4(m, "Base_Basecolor", 0.75, 0.08, 0.08, 1.0)
        _set_var_float(m, "Base_Roughness", 0.24)
        _set_var_float(m, "Base_Metalness", 0.25)
        _set_var_float(m, "Base_ClearCoat", 0.9)
        _set_var_float(m, "Base_ClearCoatRoughness", 0.07)
        _set_var_float(m, "Base_AmbientOcclusion", 1.0)
        _set_var_float(m, "Base_Reflectance", 0.5)
        _set_var_vec2(m, "Base_UVscale", 1.0, 1.0)
        out.material_files[fallback_skin] = m.SerializeToString()
        out.primary_skin_mat_path = fallback_skin

    if out.primary_rim_mat_path is None:
        fallback_rim = f"{car_root}\\materials\\ext_rim.material"
        m = MatMsg()
        m.materialType = "UberVehicleMaterial"
        _set_var_vec4(m, "Base_Basecolor", 0.75, 0.76, 0.78, 1.0)
        _set_var_float(m, "Base_Roughness", 0.22)
        _set_var_float(m, "Base_Metalness", 0.85)
        _set_var_float(m, "Base_AmbientOcclusion", 1.0)
        _set_var_float(m, "Base_Reflectance", 0.5)
        _set_var_vec2(m, "Base_UVscale", 1.0, 1.0)
        out.material_files[fallback_rim] = m.SerializeToString()
        out.primary_rim_mat_path = fallback_rim

    if out.primary_disc_mat_path is None:
        fallback_disc = f"{car_root}\\materials\\ext_disc.material"
        m = MatMsg()
        m.materialType = "UberVehicleMaterial"
        _set_var_vec4(m, "Base_Basecolor", 0.55, 0.55, 0.56, 1.0)
        _set_var_float(m, "Base_Roughness", 0.35)
        _set_var_float(m, "Base_Metalness", 0.85)
        _set_var_float(m, "Base_AmbientOcclusion", 1.0)
        _set_var_float(m, "Base_Reflectance", 0.5)
        _set_var_vec2(m, "Base_UVscale", 1.0, 1.0)
        out.material_files[fallback_disc] = m.SerializeToString()
        out.primary_disc_mat_path = fallback_disc

    return out
