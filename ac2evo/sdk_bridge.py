"""Detects Steam AC1 / AC EVO / AC EVO SDK installations and catalogs official shared assets."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .kspkg import KsPkgReader


ACE_STEAM_APP_ID = 3058630


def resolve_saved_games_dir() -> Path:
    """Resolve Windows FOLDERID_SavedGames accurately (handles relocated / OneDrive Saved Games)."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", wintypes.DWORD),
                    ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8),
                ]

            # FOLDERID_SavedGames = {4C5C32FF-BB9D-43B0-B5B4-2D72E54EAAA4}
            guid = _GUID(
                0x4C5C32FF,
                0xBB9D,
                0x43B0,
                (ctypes.c_ubyte * 8)(0xB5, 0xB4, 0x2D, 0x72, 0xE5, 0x4E, 0xAA, 0xA4),
            )
            p_path = ctypes.c_wchar_p()
            hr = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(p_path))
            if hr == 0 and p_path.value:
                res = Path(p_path.value)
                ctypes.windll.ole32.CoTaskMemFree(p_path)
                return res
        except Exception:
            pass
    return Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Saved Games"


@dataclass
class AceEnvironment:
    steam_libraries: List[Path] = field(default_factory=list)
    ac1_dir: Optional[Path] = None
    evo_dir: Optional[Path] = None
    sdk_dir: Optional[Path] = None
    mods_dir: Path = field(default_factory=lambda: resolve_saved_games_dir() / "ACE" / "mods")

    @property
    def ac1_cars_dir(self) -> Optional[Path]:
        if self.ac1_dir and (self.ac1_dir / "content" / "cars").is_dir():
            return self.ac1_dir / "content" / "cars"
        return None

    @property
    def evo_game_exe(self) -> Optional[Path]:
        if self.evo_dir and (self.evo_dir / "AssettoCorsaEVO.exe").is_file():
            return self.evo_dir / "AssettoCorsaEVO.exe"
        return None

    @property
    def evo_content_kspkg(self) -> Optional[Path]:
        if self.evo_dir and (self.evo_dir / "content.kspkg").is_file():
            return self.evo_dir / "content.kspkg"
        return None

    @property
    def sdk_editor_exe(self) -> Optional[Path]:
        if self.sdk_dir and (self.sdk_dir / "AssettoCorsaEVOEditor.exe").is_file():
            return self.sdk_dir / "AssettoCorsaEVOEditor.exe"
        return None

    @property
    def sdk_kspkg(self) -> Optional[Path]:
        if self.sdk_dir and (self.sdk_dir / "sdk.kspkg").is_file():
            return self.sdk_dir / "sdk.kspkg"
        return None


def _discover_steam_libraries() -> List[Path]:
    libs: List[Path] = []
    steam_candidates: List[Path] = []
    try:
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for sub in (r"Software\Valve\Steam", r"Software\WOW6432Node\Valve\Steam"):
                try:
                    with winreg.OpenKey(hive, sub) as k:
                        for valname in ("SteamPath", "InstallPath"):
                            try:
                                v, _ = winreg.QueryValueEx(k, valname)
                                if v:
                                    steam_candidates.append(Path(v))
                            except OSError:
                                pass
                except OSError:
                    pass
    except ImportError:
        pass

    for fallback in (Path(r"C:\Program Files (x86)\Steam"), Path(r"C:\Program Files\Steam")):
        if fallback.is_dir():
            steam_candidates.append(fallback)

    seen = set()
    for sp in steam_candidates:
        vdf = sp / "steamapps" / "libraryfolders.vdf"
        if vdf.is_file():
            txt = vdf.read_text(encoding="utf-8", errors="ignore")
            for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
                p = Path(m.group(1).replace("\\\\", "\\"))
                key = str(p).lower()
                if key not in seen and p.is_dir():
                    seen.add(key)
                    libs.append(p)
        key = str(sp).lower()
        if key not in seen and sp.is_dir():
            seen.add(key)
            libs.append(sp)
    return libs


def detect_environment() -> AceEnvironment:
    """Auto-detect Steam installations of AC1, AC EVO, AC EVO SDK, and ACE mods folder."""
    libs = _discover_steam_libraries()
    env = AceEnvironment(steam_libraries=libs)

    for lib in libs:
        common = lib / "steamapps" / "common"
        if not common.is_dir():
            continue
        if env.ac1_dir is None and (common / "assettocorsa").is_dir():
            env.ac1_dir = common / "assettocorsa"
        if env.evo_dir is None and (common / "Assetto Corsa EVO").is_dir():
            env.evo_dir = common / "Assetto Corsa EVO"
        if env.sdk_dir is None and (common / "Assetto Corsa EVO SDK").is_dir():
            env.sdk_dir = common / "Assetto Corsa EVO SDK"

    return env


@dataclass
class TyreCatalogEntry:
    category: str          # road, eco, supercar, racing_slicks, f1_2025, f1_2026, f1_2004, hypercar, vintage...
    width_mm: float
    aspect_ratio: float    # e.g. 45 for 225/45 R16 (computed for racing/F1 sizes)
    rim_in: float
    outer_radius_m: float
    tyre_path: str         # content\cars\common_phsx\tyres\...\.tyre
    tyremesh_path: str     # content\cars\common_assets\parts\tyres\meshes\...\.tyremesh
    mesh_path: str         # content\cars\common_assets\parts\tyres\meshes\...\.mesh
    mesh_width_m: float = 0.0
    mesh_outer_r_m: float = 0.0
    is_wet: bool = False


@dataclass
class AudioBankPreset:
    car_id: str
    bank_path: str
    event_int: str
    event_ext: str
    cylinders: int
    turbo: bool
    redline: int
    label: str


# Official AC EVO stock cars present in content.kspkg with verified event paths
DEFAULT_AUDIO_PRESETS: List[AudioBankPreset] = [
    AudioBankPreset("ks_bmw_m3_e30_evo_iii", r"content\sfx\ks_bmw_m3_e30_evo_iii.bank",
                    "event:/evo_cars/ks_bmw_m3_e30_evo_iii/engine_int",
                    "event:/evo_cars/ks_bmw_m3_e30_evo_iii/engine_ext", 4, False, 7500, "I4 NA Classic (M3 E30)"),
    AudioBankPreset("ks_honda_s2000_ap1", r"content\sfx\ks_honda_s2000_ap1.bank",
                    "event:/evo_cars/ks_honda_s2000_ap1/engine_int",
                    "event:/evo_cars/ks_honda_s2000_ap1/engine_ext", 4, False, 9000, "I4 High-Rev NA (S2000)"),
    AudioBankPreset("ks_abarth_695_biposto", r"content\sfx\ks_abarth_695_biposto.bank",
                    "event:/evo_cars/ks_abarth_695_biposto/engine_int",
                    "event:/evo_cars/ks_abarth_695_biposto/engine_ext", 4, True, 6800, "I4 Turbo Hatch (Abarth 695)"),
    AudioBankPreset("ks_alfa_romeo_75_turbo_evo", r"content\sfx\ks_alfa_romeo_75_turbo_evo.bank",
                    "event:/evo_cars/ks_alfa_romeo_75_turbo_evo/engine_int",
                    "event:/evo_cars/ks_alfa_romeo_75_turbo_evo/engine_ext", 4, True, 6500, "I4 Turbo Classic (Alfa 75)"),
    AudioBankPreset("ks_audi_rs_3_sportback", r"content\sfx\ks_audi_rs_3_sportback.bank",
                    "event:/evo_cars/ks_audi_rs_3_sportback/engine_int",
                    "event:/evo_cars/ks_audi_rs_3_sportback/engine_ext", 5, True, 7200, "I5 Turbo (Audi RS3)"),
    AudioBankPreset("ks_bmw_m3_e46_csl", r"content\sfx\ks_bmw_m3_e46_csl.bank",
                    "event:/evo_cars/ks_bmw_m3_e46_csl/engine_int",
                    "event:/evo_cars/ks_bmw_m3_e46_csl/engine_ext", 6, False, 8000, "I6 NA (BMW M3 E46 CSL)"),
    AudioBankPreset("ks_alfa_romeo_giulia_gtam", r"content\sfx\ks_alfa_romeo_giulia_gtam.bank",
                    "event:/evo_cars/ks_alfa_romeo_giulia_gtam/engine_int",
                    "event:/evo_cars/ks_alfa_romeo_giulia_gtam/engine_ext", 6, True, 7400, "V6 Twin-Turbo (Giulia GTAm)"),
    AudioBankPreset("ks_bmw_m4_csl", r"content\sfx\ks_bmw_m4_csl.bank",
                    "event:/evo_cars/ks_bmw_m4_csl/engine_int",
                    "event:/evo_cars/ks_bmw_m4_csl/engine_ext", 6, True, 7200, "I6 Twin-Turbo (BMW M4 CSL)"),
    AudioBankPreset("ks_porsche_992_gt3_cup", r"content\sfx\ks_porsche_992_gt3_cup.bank",
                    "event:/evo_cars/ks_porsche_992_gt3_cup/engine_int",
                    "event:/evo_cars/ks_porsche_992_gt3_cup/engine_ext", 6, False, 8750, "Flat-6 High-Rev (911 GT3 Cup)"),
    AudioBankPreset("ks_ferrari_288_gto", r"content\sfx\ks_ferrari_288_gto.bank",
                    "event:/evo_cars/ks_ferrari_288_gto/engine_int",
                    "event:/evo_cars/ks_ferrari_288_gto/engine_ext", 8, True, 7800, "V8 Turbo Exotic (Ferrari 288 GTO)"),
    AudioBankPreset("ks_chevrolet_camaro_zl1", r"content\sfx\ks_chevrolet_camaro_zl1.bank",
                    "event:/evo_cars/ks_chevrolet_camaro_zl1/engine_int",
                    "event:/evo_cars/ks_chevrolet_camaro_zl1/engine_ext", 8, True, 6600, "V8 Supercharged (Camaro ZL1)"),
    AudioBankPreset("ks_ferrari_488_challenge_evo", r"content\sfx\ks_ferrari_488_challenge_evo.bank",
                    "event:/evo_cars/ks_ferrari_488_challenge_evo/engine_int",
                    "event:/evo_cars/ks_ferrari_488_challenge_evo/engine_ext", 8, True, 8000, "V8 Twin-Turbo Ferrari (488 Evo)"),
    AudioBankPreset("ks_audi_r8_v10_performance", r"content\sfx\ks_audi_r8_v10_performance.bank",
                    "event:/evo_cars/ks_audi_r8_v10_performance/engine_int",
                    "event:/evo_cars/ks_audi_r8_v10_performance/engine_ext", 10, False, 8700, "V10 NA Exotic (Audi R8 V10)"),
    AudioBankPreset("ks_ferrari_f40_lm", r"content\sfx\ks_ferrari_f40_lm.bank",
                    "event:/evo_cars/ks_ferrari_f40_lm/engine_int",
                    "event:/evo_cars/ks_ferrari_f40_lm/engine_ext", 8, True, 8000, "V8 Race Exotic (Ferrari F40 LM)"),
    AudioBankPreset("ks_lamborghini_huracan_st_evo2", r"content\sfx\ks_lamborghini_huracan_st_evo2.bank",
                    "event:/evo_cars/ks_lamborghini_huracan_st_evo2/engine_int",
                    "event:/evo_cars/ks_lamborghini_huracan_st_evo2/engine_ext", 10, False, 8500, "V10 Race (Huracan ST)"),
    AudioBankPreset("ks_ferrari_daytona_sp3", r"content\sfx\ks_ferrari_daytona_sp3.bank",
                    "event:/evo_cars/ks_ferrari_daytona_sp3/engine_int",
                    "event:/evo_cars/ks_ferrari_daytona_sp3/engine_ext", 12, False, 9500, "V12 NA Exotic (Ferrari Daytona SP3)"),
    AudioBankPreset("ks_lamborghini_countach", r"content\sfx\ks_lamborghini_countach.bank",
                    "event:/evo_cars/ks_lamborghini_countach/engine_int",
                    "event:/evo_cars/ks_lamborghini_countach/engine_ext", 12, False, 8000, "V12 Classic Exotic (Lamborghini Countach)"),
    # Added official 0.10.0 curated sound banks (all verified against content.kspkg .actor files)
    AudioBankPreset("ks_toyota_ae86_sprinter_trueno", r"content\sfx\ks_toyota_ae86_sprinter_trueno.bank",
                    "event:/evo_cars/ks_toyota_ae86_sprinter_trueno/engine_int",
                    "event:/evo_cars/ks_toyota_ae86_sprinter_trueno/engine_ext", 4, False, 7800, "I4 NA 4A-GE (Toyota AE86)"),
    AudioBankPreset("ks_mercedes_190e_evo_ii", r"content\sfx\ks_mercedes_190e_evo_ii.bank",
                    "event:/evo_cars/ks_mercedes_190e_evo_ii/engine_int",
                    "event:/evo_cars/ks_mercedes_190e_evo_ii/engine_ext", 4, False, 7800, "I4 DTM Classic (190E Evo II)"),
    AudioBankPreset("ks_mazda_rx7_fd", r"content\sfx\ks_mazda_rx7_fd.bank",
                    "event:/evo_cars/ks_mazda_rx7_fd/engine_int",
                    "event:/evo_cars/ks_mazda_rx7_fd/engine_ext", 4, True, 8200, "Rotary Twin-Turbo (Mazda RX-7 FD)"),
    AudioBankPreset("ks_toyota_supra_mkiv", r"content\sfx\ks_toyota_supra_mkiv.bank",
                    "event:/evo_cars/ks_toyota_supra_mkiv/engine_int",
                    "event:/evo_cars/ks_toyota_supra_mkiv/engine_ext", 6, True, 7200, "I6 Twin-Turbo 2JZ (Toyota Supra MKIV)"),
    AudioBankPreset("ks_honda_nsx_r", r"content\sfx\ks_honda_nsx_r.bank",
                    "event:/evo_cars/ks_honda_nsx_r/engine_int",
                    "event:/evo_cars/ks_honda_nsx_r/engine_ext", 6, False, 8200, "V6 NA High-Rev (Honda NSX-R)"),
    AudioBankPreset("ks_porsche_964_turbo_3_6", r"content\sfx\ks_porsche_964_turbo_3_6.bank",
                    "event:/evo_cars/ks_porsche_964_turbo_3_6/engine_int",
                    "event:/evo_cars/ks_porsche_964_turbo_3_6/engine_ext", 6, True, 6800, "Flat-6 Turbo (Porsche 964 Turbo)"),
    AudioBankPreset("ks_bmw_m4_gt3", r"content\sfx\ks_bmw_m4_gt3.bank",
                    "event:/evo_cars/ks_bmw_m4_gt3/engine_int",
                    "event:/evo_cars/ks_bmw_m4_gt3/engine_ext", 6, True, 7400, "I6 Twin-Turbo GT3 (BMW M4 GT3)"),
    AudioBankPreset("ks_ferrari_296_gt3", r"content\sfx\ks_ferrari_296_gt3.bank",
                    "event:/evo_cars/ks_ferrari_296_gt3/engine_int",
                    "event:/evo_cars/ks_ferrari_296_gt3/engine_ext", 6, True, 8000, "V6 Twin-Turbo GT3 (Ferrari 296 GT3)"),
    AudioBankPreset("ks_ford_mustang_gt3", r"content\sfx\ks_ford_mustang_gt3.bank",
                    "event:/evo_cars/ks_ford_mustang_gt3/engine_int",
                    "event:/evo_cars/ks_ford_mustang_gt3/engine_ext", 8, False, 8200, "V8 NA GT3 (Ford Mustang GT3)"),
    AudioBankPreset("ks_audi_r8_lms_gt3_evo_2", r"content\sfx\ks_audi_r8_lms_gt3_evo_2.bank",
                    "event:/evo_cars/ks_audi_r8_lms_gt3_evo_2/engine_int",
                    "event:/evo_cars/ks_audi_r8_lms_gt3_evo_2/engine_ext", 10, False, 8700, "V10 NA GT3 (Audi R8 LMS GT3 Evo 2)"),
    AudioBankPreset("ks_ferrari_f2004", r"content\sfx\ks_ferrari_f2004.bank",
                    "event:/evo_cars/ks_ferrari_f2004/engine_int",
                    "event:/evo_cars/ks_ferrari_f2004/engine_ext", 10, False, 19000, "V10 Formula 1 (Ferrari F2004)"),
    AudioBankPreset("ks_ferrari_sf_25", r"content\sfx\ks_ferrari_sf_25.bank",
                    "event:/evo_cars/ks_ferrari_sf_25/engine_int",
                    "event:/evo_cars/ks_ferrari_sf_25/engine_ext", 6, True, 13000, "V6 Turbo Hybrid F1 (Ferrari SF-25)"),
]


def _parse_tyre_size_from_stem(stem: str) -> Optional[Tuple[str, float, float, float, float]]:
    """Parse (size_token, width_mm, aspect_ratio, rim_in, outer_radius_m) from an AC EVO .tyre or .tyremesh stem.

    Supports all official AC EVO 0.10.0 naming conventions:
      - Standard metric:   road_225_45_16_li89, tyre_335_30_20
      - Racing metric OD:  f12025_med_305_720_18, f12025_med_405_720_18, slick_325_705_18, f12004_soft_355_660_13
      - Racing cm OD:      slick_30_65_18, slick_31_71_18, tyre_30_68_18
      - Imperial racing:   slick_26_15_13, slick_25_10_13, slick_20_9_2_13, slick_25_5_9_5_13, slick_26_16_2_13
    """
    s = stem.lower()
    # Strip trailing load-index (_li89) or mesh variant (_2, _3, _4) suffixes
    s = re.sub(r"(?:_li\d+|_[1-9])$", "", s)
    # Strip leading category/compound prefix up to the first digit group
    m_digits = re.search(r"(?:^|_)(\d+(?:_\d+){2,4})$", s)
    if not m_digits:
        return None
    token = m_digits.group(1)
    parts = [int(p) for p in token.split("_")]

    if len(parts) == 3:
        a, b, rim = parts
        if rim < 10 or rim > 24:
            return None
        # Case 1: Standard metric W_ASP_RIM (e.g. 225_45_16, 335_30_20)
        if 100 <= a <= 500 and 15 <= b <= 95:
            w_mm = float(a)
            asp = float(b)
            outer_r = (rim * 0.0254) * 0.5 + (w_mm * 0.001) * (asp / 100.0)
            return token, w_mm, asp, float(rim), outer_r
        # Case 2: Racing metric W_ODmm_RIM (e.g. 305_720_18, 405_720_18, 355_660_13)
        if 150 <= a <= 500 and 450 <= b <= 950:
            w_mm = float(a)
            outer_r = float(b) * 0.0005
            sidewall_m = max(0.02, outer_r - (rim * 0.0254) * 0.5)
            asp = round((sidewall_m / (w_mm * 0.001)) * 100.0, 1)
            return token, w_mm, asp, float(rim), outer_r
        # Case 3: Racing cm Wcm_ODcm_RIM (e.g. 30_65_18, 31_71_18)
        if 18 <= a <= 48 and 50 <= b <= 90:
            w_mm = float(a) * 10.0
            outer_r = float(b) * 0.005
            sidewall_m = max(0.02, outer_r - (rim * 0.0254) * 0.5)
            asp = round((sidewall_m / (w_mm * 0.001)) * 100.0, 1)
            return token, w_mm, asp, float(rim), outer_r
        # Case 4: Imperial ODin_Win_RIM (e.g. 26_15_13, 25_10_13)
        if 18 <= a <= 32 and 6 <= b <= 18:
            outer_r = float(a) * 0.0254 * 0.5
            w_mm = float(b) * 25.4
            sidewall_m = max(0.02, outer_r - (rim * 0.0254) * 0.5)
            asp = round((sidewall_m / (w_mm * 0.001)) * 100.0, 1)
            return token, w_mm, asp, float(rim), outer_r
        return None

    if len(parts) == 4:
        # Imperial with decimal width: OD_W_Wdec_RIM (e.g. 20_9_2_13 -> 20" x 9.2" R13, 26_16_2_13 -> 26" x 16.2" R13)
        od_in, w_int, w_dec, rim = parts
        if 18 <= od_in <= 32 and 6 <= w_int <= 18 and 0 <= w_dec <= 9 and 10 <= rim <= 24:
            outer_r = float(od_in) * 0.0254 * 0.5
            w_mm = (float(w_int) + float(w_dec) * 0.1) * 25.4
            sidewall_m = max(0.02, outer_r - (rim * 0.0254) * 0.5)
            asp = round((sidewall_m / (w_mm * 0.001)) * 100.0, 1)
            return token, round(w_mm, 1), asp, float(rim), outer_r
        return None

    if len(parts) == 5:
        # Imperial with decimal OD & width: OD_ODdec_W_Wdec_RIM (e.g. 25_5_9_5_13 -> 25.5" x 9.5" R13)
        od_int, od_dec, w_int, w_dec, rim = parts
        if 18 <= od_int <= 32 and 0 <= od_dec <= 9 and 6 <= w_int <= 18 and 0 <= w_dec <= 9 and 10 <= rim <= 24:
            outer_r = (float(od_int) + float(od_dec) * 0.1) * 0.0254 * 0.5
            w_mm = (float(w_int) + float(w_dec) * 0.1) * 25.4
            sidewall_m = max(0.02, outer_r - (rim * 0.0254) * 0.5)
            asp = round((sidewall_m / (w_mm * 0.001)) * 100.0, 1)
            return token, round(w_mm, 1), asp, float(rim), outer_r
        return None

    return None


class OfficialAssetCatalog:
    """Caches official shared tyres, tyre meshes, and audio banks from AC EVO content.kspkg."""

    def __init__(self, env: AceEnvironment):
        self.env = env
        if getattr(sys, "frozen", False):
            cache_root = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ac2evo" / "cache"
            self.cache_file = cache_root / "official_catalog.json"
        else:
            self.cache_file = Path(__file__).resolve().parent / ".cache" / "official_catalog.json"
        self.tyres: List[TyreCatalogEntry] = []
        self.available_banks: List[str] = []
        self.audio_presets: List[AudioBankPreset] = []
        self._load_or_build()

    def _load_or_build(self) -> None:
        pkg = self.env.evo_content_kspkg or self.env.sdk_kspkg
        if pkg is None or not pkg.is_file():
            self.audio_presets = list(DEFAULT_AUDIO_PRESETS)
            return

        stat = pkg.stat()
        sig = {"pkg": str(pkg), "size": stat.st_size, "mtime": int(stat.st_mtime), "catalog_version": 3}
        if self.cache_file.is_file():
            try:
                cached = json.loads(self.cache_file.read_text(encoding="utf-8"))
                if cached.get("sig") == sig:
                    self.tyres = [TyreCatalogEntry(**t) for t in cached["tyres"]]
                    self.available_banks = cached["banks"]
                    self._filter_audio_presets()
                    return
            except Exception:
                pass

        reader = KsPkgReader(pkg)
        tyre_entries = reader.find_by_prefix(r"content\cars\common_phsx\tyres", ".tyre")
        tyremesh_entries = reader.find_by_prefix(r"content\cars\common_assets\parts\tyres\meshes", ".tyremesh")
        tyre3d_entries = reader.find_by_prefix(r"content\cars\common_assets\parts\tyres\meshes", ".mesh")
        bank_entries = reader.find_by_prefix(r"content\sfx\ks_", ".bank")

        # Read actual 3D width & outer radius of every official tyre .mesh (fast protobuf bounds read)
        mesh_bounds: Dict[str, Tuple[float, float]] = {}
        try:
            from .proto_loader import get_message_class

            MeshData = get_message_class("MeshData", self.env.sdk_editor_exe or self.env.evo_game_exe)
            for me in tyre3d_entries:
                try:
                    md = MeshData()
                    md.ParseFromString(reader.read_bytes(me.path))
                    mw = abs(float(md.boundsMax.x) - float(md.boundsMin.x))
                    mr = max(
                        abs(float(md.boundsMax.y) - float(md.boundsMin.y)),
                        abs(float(md.boundsMax.z) - float(md.boundsMin.z)),
                    ) * 0.5
                    if 0.08 <= mw <= 0.70 and 0.18 <= mr <= 0.55:
                        mesh_bounds[me.path.lower()] = (round(mw, 4), round(mr, 4))
                except Exception:
                    pass
        except Exception:
            pass

        # Index tyremeshes by size token AND parsed metrics; prefer base filenames before _2/_3 variants
        tm_by_token: Dict[str, Tuple[str, str, float, float, float, float, float, float]] = {}
        mesh_set = {e.path.lower(): e.path for e in tyre3d_entries}
        for e in sorted(tyremesh_entries, key=lambda x: len(x.path)):
            stem = Path(e.path).stem
            parsed = _parse_tyre_size_from_stem(stem)
            if not parsed:
                continue
            token, w_mm, asp, rim_in, outer_r = parsed
            mpath = e.path[:-len(".tyremesh")] + ".mesh"
            if mpath.lower() not in mesh_set:
                continue
            real_mpath = mesh_set[mpath.lower()]
            mw, mr = mesh_bounds.get(real_mpath.lower(), (round(w_mm * 0.001, 4), round(outer_r, 4)))
            tm_by_token.setdefault(token, (e.path, real_mpath, w_mm, asp, rim_in, outer_r, mw, mr))

        fallback_tm = (
            r"content\cars\common_assets\parts\tyres\meshes\road\r16\225_45_r16\tyre_225_45_16.tyremesh",
            r"content\cars\common_assets\parts\tyres\meshes\road\r16\225_45_r16\tyre_225_45_16.mesh",
            225.0, 45.0, 16.0, 0.304, 0.225, 0.304,
        )
        if "225_45_16" in tm_by_token:
            fallback_tm = tm_by_token["225_45_16"]
        elif tm_by_token:
            fallback_tm = next(iter(tm_by_token.values()))

        parsed_tyres: List[TyreCatalogEntry] = []
        for e in tyre_entries:
            parts_p = e.path.split("\\")
            if len(parts_p) < 6:
                continue
            cat = parts_p[4].lower()
            stem = Path(e.path).stem
            parsed = _parse_tyre_size_from_stem(stem)
            if not parsed:
                continue
            token, w_mm, asp, rim_in, outer_r = parsed
            if token in tm_by_token:
                tm_p, m_p, _, _, _, _, mw, mr = tm_by_token[token]
            elif tm_by_token:
                best = min(
                    tm_by_token.values(),
                    key=lambda v: abs(v[4] - rim_in) * 50.0 + abs(v[5] - outer_r) * 350.0 + abs(v[2] - w_mm) * 0.5,
                )
                tm_p, m_p, _, _, _, _, mw, mr = best
            else:
                tm_p, m_p, _, _, _, _, mw, mr = fallback_tm
            stem_low = stem.lower()
            is_wet = (cat == "racing_wet") or ("_wet_" in stem_low) or ("_inter_" in stem_low) or stem_low.startswith("wet_")
            parsed_tyres.append(
                TyreCatalogEntry(
                    category=cat,
                    width_mm=round(w_mm, 1),
                    aspect_ratio=round(asp, 1),
                    rim_in=rim_in,
                    outer_radius_m=round(outer_r, 4),
                    tyre_path=e.path,
                    tyremesh_path=tm_p,
                    mesh_path=m_p,
                    mesh_width_m=round(mw, 4),
                    mesh_outer_r_m=round(mr, 4),
                    is_wet=is_wet,
                )
            )

        self.tyres = parsed_tyres
        self.available_banks = [e.path for e in bank_entries]
        self._filter_audio_presets()

        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.cache_file.write_text(
            json.dumps(
                {
                    "sig": sig,
                    "tyres": [t.__dict__ for t in self.tyres],
                    "banks": self.available_banks,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    def _filter_audio_presets(self) -> None:
        avail = {b.lower() for b in self.available_banks}
        if not avail:
            self.audio_presets = list(DEFAULT_AUDIO_PRESETS)
            return
        matched = [p for p in DEFAULT_AUDIO_PRESETS if p.bank_path.lower() in avail]
        # Also include any additional ks_*.bank not in the curated list
        curated_lower = {p.bank_path.lower() for p in matched}
        for bp in self.available_banks:
            if bp.lower() not in curated_lower:
                cid = Path(bp).stem
                matched.append(
                    AudioBankPreset(
                        car_id=cid,
                        bank_path=bp,
                        event_int=f"event:/evo_cars/{cid}/engine_int",
                        event_ext=f"event:/evo_cars/{cid}/engine_ext",
                        cylinders=6,
                        turbo=False,
                        redline=7500,
                        label=cid.replace("ks_", "").replace("_", " ").title(),
                    )
                )
        self.audio_presets = matched

    def match_tyre(
        self,
        width_m: float,
        outer_radius_m: float,
        rim_radius_m: float,
        preferred_category: str = "road",
    ) -> TyreCatalogEntry:
        """Match AC1 tyre physical dimensions to the closest official AC EVO tyre + tyre mesh."""
        if not self.tyres:
            return TyreCatalogEntry(
                category="road",
                width_mm=225,
                aspect_ratio=45,
                rim_in=16,
                outer_radius_m=0.304,
                tyre_path=r"content\cars\common_phsx\tyres\road\road_225_45_16_li89.tyre",
                tyremesh_path=r"content\cars\common_assets\parts\tyres\meshes\road\r16\225_45_r16\tyre_225_45_16.tyremesh",
                mesh_path=r"content\cars\common_assets\parts\tyres\meshes\road\r16\225_45_r16\tyre_225_45_16.mesh",
                mesh_width_m=0.225,
                mesh_outer_r_m=0.304,
                is_wet=False,
            )
        target_w = max(145.0, min(500.0, width_m * 1000.0))
        target_rim_in = max(12.0, min(23.0, (rim_radius_m * 2.0) / 0.0254))
        target_r = max(0.24, min(0.42, outer_radius_m))

        dry_pool = [t for t in self.tyres if not t.is_wet]
        pool = dry_pool if dry_pool else self.tyres

        def _cat_penalty(t: TyreCatalogEntry) -> float:
            if preferred_category == "f1":
                if t.category == "f1_2025":
                    # Slightly prefer medium compound over hard/soft for balanced grip
                    return 0.0 if "_med_" in t.tyre_path.lower() else 1.5
                if t.category in ("f1_2026", "f1_2004"):
                    return 6.0 if "_med_" in t.tyre_path.lower() or "_soft_" in t.tyre_path.lower() else 8.0
                if t.category == "racing_slicks":
                    return 22.0
                return 80.0
            if preferred_category == "racing_slicks":
                if t.category == "racing_slicks":
                    return 0.0
                if t.category in ("f1_2025", "f1_2026", "f1_2004"):
                    return 18.0
                if t.category in ("hypercar", "supercar"):
                    return 28.0
                return 55.0
            if t.category == preferred_category:
                return 0.0
            if t.category in ("road", "supercar", "hypercar"):
                return 8.0
            if t.category == "eco":
                return 16.0
            return 45.0

        def score(t: TyreCatalogEntry) -> float:
            eff_w_mm = max(t.width_mm, t.mesh_width_m * 1000.0) if t.mesh_width_m > 0.05 else t.width_mm
            eff_r = t.mesh_outer_r_m if t.mesh_outer_r_m > 0.15 else t.outer_radius_m
            # For F1 / slicks, prioritise outer radius & actual section width heavily over AC1 rim_radius quirks
            rim_weight = 30.0 if preferred_category == "f1" else 65.0
            w_weight = 0.65 if preferred_category in ("f1", "racing_slicks") else 0.45
            return (
                abs(t.rim_in - target_rim_in) * rim_weight
                + abs(eff_r - target_r) * 380.0
                + abs(eff_w_mm - target_w) * w_weight
                + _cat_penalty(t)
            )

        return min(pool, key=score)

    def match_audio(
        self,
        cylinders: int = 6,
        turbo: bool = False,
        redline: int = 7500,
        car_name_hint: str = "",
        override_car_id: Optional[str] = None,
    ) -> AudioBankPreset:
        """Pick the best-matching official AC EVO engine sound bank."""
        if override_car_id:
            for p in self.audio_presets:
                if p.car_id.lower() == override_car_id.lower():
                    return p
        hint = car_name_hint.lower()
        # Infer cylinders from car name if not explicitly known
        if any(k in hint for k in ("v12", "flat-12", "flat12", "512", "testarossa", "countach", "diablo", "murcielago", "aventador", "enzo", "f12", "812", "daytona", "f50", "zonda", "huayra")):
            cylinders = 12
        elif any(k in hint for k in ("v10", "huracan", "gallardo", "r8", "viper", "carrera gt", "lfa")):
            cylinders = 10
        elif any(k in hint for k in ("v8", "gt3", "mustang", "corvette", "camaro", "amg", "f40", "458", "488", "288", "m3 e92")):
            cylinders = 8
        elif any(k in hint for k in ("gtr", "gt-r", "skyline", "supra", "nsx", "911", "porsche", "350z", "370z", "m3 e46", "m4")):
            cylinders = 6
        elif any(k in hint for k in ("civic", "ek9", "dc2", "s2000", "miata", "mx5", "mx-5", "rx7", "evo", "impreza", "wrx", "golf", "abarth", "clio", "megane", "86", "brz", "s15", "s14", "s13")):
            cylinders = 4

        curated = [p for p in self.audio_presets if p.car_id in {d.car_id for d in DEFAULT_AUDIO_PRESETS}]
        pool = curated or self.audio_presets

        def score(p: AudioBankPreset) -> float:
            s = abs(p.cylinders - cylinders) * 30.0
            s += 0.0 if (p.turbo == turbo) else 12.0
            s += abs(p.redline - redline) / 250.0
            if "ferrari" in hint and "ferrari" in p.car_id:
                s -= 10.0
            if "bmw" in hint and "bmw" in p.car_id:
                s -= 10.0
            if "porsche" in hint and "porsche" in p.car_id:
                s -= 10.0
            if "audi" in hint and "audi" in p.car_id:
                s -= 10.0
            if "honda" in hint and "honda" in p.car_id:
                s -= 10.0
            if "supra" in hint and "supra" in p.car_id:
                s -= 35.0
            if ("rx7" in hint or "rx-7" in hint or "rotary" in hint) and "rx7" in p.car_id:
                s -= 40.0
            if "ae86" in hint and "ae86" in p.car_id:
                s -= 35.0
            if "mustang" in hint and "mustang" in p.car_id:
                s -= 30.0
            if "190" in hint and "190e" in p.car_id:
                s -= 30.0
            if "nsx" in hint and "nsx" in p.car_id:
                s -= 30.0
            if ("f1" in hint or "formula 1" in hint or "formula_1" in hint) and ("f2004" in p.car_id or "sf_25" in p.car_id):
                s -= 35.0
            if "gt3" in hint and "gt3" in p.car_id:
                s -= 14.0
            return s

        return min(pool, key=score)


def launch_ace_game(env: AceEnvironment) -> Tuple[bool, str]:
    """Launch Assetto Corsa EVO via Steam protocol (prevents 'User has not permission to run this product')."""
    if os.name == "nt":
        try:
            os.startfile(f"steam://rungameid/{ACE_STEAM_APP_ID}")
            return True, "steam"
        except OSError:
            pass
    exe = env.evo_game_exe
    if exe is not None and exe.is_file():
        subprocess.Popen([str(exe)], cwd=str(exe.parent))
        return True, "direct"
    return False, "not_found"


def launch_sdk_editor(env: AceEnvironment) -> bool:
    """Launch the official Assetto Corsa EVO SDK Editor."""
    exe = env.sdk_editor_exe
    if exe is None or not exe.is_file():
        return False
    subprocess.Popen([str(exe)], cwd=str(exe.parent))
    return True
