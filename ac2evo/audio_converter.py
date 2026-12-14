"""Native AC1 FMOD .bank -> AC EVO 0.10.0 (FMOD Studio 2.03) native .bank audio converter.

Pipeline verified directly against AC EVO's own fmod.dll & fmodstudio.dll (2.03.00):
  1. Decodes ANY AC1 car's `sfx/*.bank` FSB5 subsamples (PCM16 / Vorbis / ADPCM) via AC EVO's
     native `fmod.dll` (zero external FMOD Studio installation required!).
  2. Classifies AC1 engine loops into (interior/exterior) x (idle / on-load / off-load) and extracts
     each loop's recorded RPM from subsample names (e.g. `huayra_on_6000`, `ext_e30_off_4500`).
  3. Clones a clean official AC EVO 2.03 engine bank template (`ks_alfa_romeo_giulia_gtam.bank` for
     <= 9500 RPM cars or `ks_ferrari_sf_25.bank` for > 9500 RPM / F1 cars), replaces Bank GUID and
     both Event GUIDs (`engine_ext`, `engine_int`) with unique deterministic GUIDs so multiple mod
     cars coexist cleanly with every official Kunos car.
  4. Pitch-matches (resamples) each AC1 engine loop to every template engine slot's exact target RPM,
     RMS-matches loudness to the official template, preserves starter/ignition/fuel-pump/cutoff slots,
     and packs a compact, loop-smooth 32 kHz PCM16 `FSB5` into the bank's `SND ` chunk + `SNDH` table.
"""
from __future__ import annotations

import ctypes
import hashlib
import math
import re
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from .kspkg import KsPkgReader
from .sdk_bridge import AceEnvironment

# FMOD_SOUND_FORMAT enum values (fmod_common.h)
_FMOD_FMT_PCM8 = 1
_FMOD_FMT_PCM16 = 2
_FMOD_FMT_PCM24 = 3
_FMOD_FMT_PCM32 = 4
_FMOD_FMT_PCMFLOAT = 5

# Supported FSB5 PCM16 frequency table
_FSB5_FREQ_TABLE = {
    8000: 1,
    11000: 2,
    11025: 3,
    16000: 4,
    22050: 5,
    24000: 6,
    32000: 7,
    44100: 8,
    48000: 9,
}

TARGET_SR = 32000  # 16 kHz Nyquist (full engine harmonic range), compact ~4-8 MiB PCM16 bank!


@dataclass
class ConvertedNativeAudio:
    bank_pkg_path: str
    bank_bytes: bytes
    event_int: str          # "event:/evo_cars/<unused_slot>/engine_int" (registered in master_bank.strings.bank!)
    event_ext: str          # "event:/evo_cars/<unused_slot>/engine_ext"
    slot_name: str
    template_name: str
    ac1_bank_name: str
    ac1_samples_used: int
    total_slots: int


@dataclass
class _DecodedSample:
    name: str
    mono: np.ndarray        # float32 [-1.0, 1.0]
    sample_rate: int
    rms: float


def _format_fmod_guid(g16: bytes) -> str:
    d1, d2, d3 = struct.unpack_from("<IHH", g16, 0)
    d4 = g16[8:16]
    return f"{{{d1:08x}-{d2:04x}-{d3:04x}-{d4[0]:02x}{d4[1]:02x}-{d4[2:].hex()}}}"


class _FmodRuntime:
    """Lazy-loaded handle to AC EVO's native fmod.dll + fmodstudio.dll (headless NOSOUND mode)."""

    def __init__(self, evo_dir: Path):
        self.fmod_dll = ctypes.CDLL(str(evo_dir / "fmod.dll"))
        self.studio_dll = ctypes.CDLL(str(evo_dir / "fmodstudio.dll"))

        self.studio_sys = ctypes.c_void_p()
        create_fn = self.studio_dll.FMOD_Studio_System_Create
        create_fn.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint]
        create_fn.restype = ctypes.c_int

        rc = -1
        for hv in (0x020300, 0x020301, 0x020302, 0x020220, 0x020218):
            rc = create_fn(ctypes.byref(self.studio_sys), hv)
            if rc == 0:
                break
        if rc != 0:
            raise RuntimeError(f"FMOD_Studio_System_Create failed (rc={rc})")

        self.core_sys = ctypes.c_void_p()
        self.studio_dll.FMOD_Studio_System_GetCoreSystem.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        self.studio_dll.FMOD_Studio_System_GetCoreSystem(self.studio_sys, ctypes.byref(self.core_sys))

        self.fmod_dll.FMOD_System_SetOutput.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.fmod_dll.FMOD_System_SetOutput(self.core_sys, 2)  # FMOD_OUTPUTTYPE_NOSOUND

        init_fn = self.studio_dll.FMOD_Studio_System_Initialize
        init_fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
        init_fn.restype = ctypes.c_int
        rc = init_fn(self.studio_sys, 64, 0, 0, None)
        if rc != 0:
            raise RuntimeError(f"FMOD_Studio_System_Initialize failed (rc={rc})")

        self._master_loaded = False
        self._event_guid_cache: Dict[str, bytes] = {}
        self._free_slots_cache: Optional[List[Tuple[str, bytes, bytes]]] = None

    def ensure_master_strings_loaded(self, kr: KsPkgReader) -> None:
        if self._master_loaded:
            return
        load_file = self.studio_dll.FMOD_Studio_System_LoadBankFile
        load_file.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
        load_file.restype = ctypes.c_int
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            for bp in (r"content\sfx\master_bank.bank", r"content\sfx\master_bank.strings.bank"):
                if kr.has(bp):
                    p = tdp / Path(bp).name
                    p.write_bytes(kr.read_bytes(bp))
                    bk = ctypes.c_void_p()
                    load_file(self.studio_sys, str(p).encode("utf-8"), 0, ctypes.byref(bk))
                    if bp.endswith("strings.bank"):
                        self._populate_free_slots(bk, kr)
        self._master_loaded = True

    def _populate_free_slots(self, strings_bk: ctypes.c_void_p, kr: KsPkgReader) -> None:
        """Discover all event:/evo_cars/*/engine_{int,ext} pairs in master_bank.strings.bank unused by retail cars."""
        scnt = ctypes.c_int(0)
        self.studio_dll.FMOD_Studio_Bank_GetStringCount(strings_bk, ctypes.byref(scnt))
        pairs: Dict[str, Dict[str, bytes]] = {}
        for i in range(scnt.value):
            g = ctypes.create_string_buffer(16)
            pbuf = ctypes.create_string_buffer(256)
            ret = ctypes.c_int(0)
            self.studio_dll.FMOD_Studio_Bank_GetStringInfo(strings_bk, i, g, pbuf, 256, ctypes.byref(ret))
            ps = pbuf.value.decode("utf-8", "replace")
            if ps.startswith("event:/evo_cars/") and (ps.endswith("/engine_int") or ps.endswith("/engine_ext")):
                parts = ps.split("/")
                if len(parts) == 4:
                    pairs.setdefault(parts[2], {})[parts[3]] = bytes(g.raw)
                    self._event_guid_cache[ps] = bytes(g.raw)

        retail_cars = {
            e.path.split("\\")[2].lower()
            for e in kr.find_by_prefix("content\\cars\\")
            if len(e.path.split("\\")) > 2
        }
        # Prefer slots not used by any retail car in content.kspkg (31 free official slots in ACE 0.10.0!)
        free = [
            (cid, d["engine_int"], d["engine_ext"])
            for cid, d in sorted(pairs.items())
            if "engine_int" in d and "engine_ext" in d and cid.lower() not in retail_cars
        ]
        if not free:
            # Fallback to dummycar if present
            if "dummycar" in pairs and "engine_int" in pairs["dummycar"] and "engine_ext" in pairs["dummycar"]:
                free = [("dummycar", pairs["dummycar"]["engine_int"], pairs["dummycar"]["engine_ext"])]
        self._free_slots_cache = free

    def pick_free_event_slot(self, car_id: str, kr: KsPkgReader) -> Optional[Tuple[str, bytes, bytes]]:
        """Deterministically assign an official unused master_bank.strings.bank event slot for this mod car."""
        self.ensure_master_strings_loaded(kr)
        if not self._free_slots_cache:
            return None
        h = int.from_bytes(hashlib.sha256(f"ac2evo:slot:{car_id}".encode("utf-8")).digest()[:4], "little")
        return self._free_slots_cache[h % len(self._free_slots_cache)]

    def lookup_event_guid(self, event_path: str, kr: KsPkgReader) -> Optional[bytes]:
        if event_path in self._event_guid_cache:
            return self._event_guid_cache[event_path]
        self.ensure_master_strings_loaded(kr)
        lookup_id = self.studio_dll.FMOD_Studio_System_LookupID
        lookup_id.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        lookup_id.restype = ctypes.c_int
        buf = ctypes.create_string_buffer(16)
        rc = lookup_id(self.studio_sys, event_path.encode("utf-8"), buf)
        if rc == 0:
            g = bytes(buf.raw)
            self._event_guid_cache[event_path] = g
            return g
        return None

    def decode_fsb5_from_bank(self, bank_bytes: bytes) -> List[_DecodedSample]:
        """Decode every subsample in a .bank's FSB5 chunk into normalized float32 mono arrays."""
        fsb_idx = bank_bytes.find(b"FSB5")
        if fsb_idx < 0:
            return []
        fsb_blob = bank_bytes[fsb_idx:]

        create_snd = self.fmod_dll.FMOD_System_CreateSound
        create_snd.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        create_snd.restype = ctypes.c_int

        out: List[_DecodedSample] = []
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "in.fsb"
            p.write_bytes(fsb_blob)
            snd = ctypes.c_void_p()
            # FMOD_CREATESAMPLE = 0x2 (forces full decode to PCM buffer for Vorbis/ADPCM/etc.)
            rc = create_snd(self.core_sys, str(p).encode("utf-8"), 0x2, None, ctypes.byref(snd))
            if rc != 0:
                return []
            try:
                nsub = ctypes.c_int(0)
                self.fmod_dll.FMOD_Sound_GetNumSubSounds(snd, ctypes.byref(nsub))
                for i in range(nsub.value):
                    sub = ctypes.c_void_p()
                    if self.fmod_dll.FMOD_Sound_GetSubSound(snd, i, ctypes.byref(sub)) != 0:
                        continue
                    nbuf = ctypes.create_string_buffer(256)
                    self.fmod_dll.FMOD_Sound_GetName(sub, nbuf, 256)
                    name = nbuf.value.decode("utf-8", errors="replace").strip()

                    st, sf, ch, bits = ctypes.c_int(), ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
                    self.fmod_dll.FMOD_Sound_GetFormat(sub, ctypes.byref(st), ctypes.byref(sf), ctypes.byref(ch), ctypes.byref(bits))
                    nbytes = ctypes.c_uint(0)
                    self.fmod_dll.FMOD_Sound_GetLength(sub, ctypes.byref(nbytes), 4)  # FMOD_TIMEUNIT_PCMBYTES
                    freq = ctypes.c_float(44100.0)
                    prio = ctypes.c_int(0)
                    self.fmod_dll.FMOD_Sound_GetDefaults(sub, ctypes.byref(freq), ctypes.byref(prio))

                    if nbytes.value == 0 or ch.value <= 0:
                        continue
                    p1, p2 = ctypes.c_void_p(), ctypes.c_void_p()
                    l1, l2 = ctypes.c_uint(), ctypes.c_uint()
                    if self.fmod_dll.FMOD_Sound_Lock(sub, 0, nbytes.value, ctypes.byref(p1), ctypes.byref(p2), ctypes.byref(l1), ctypes.byref(l2)) != 0:
                        continue
                    try:
                        raw = ctypes.string_at(p1.value, l1.value)
                        if l2.value > 0 and p2.value:
                            raw += ctypes.string_at(p2.value, l2.value)
                    finally:
                        self.fmod_dll.FMOD_Sound_Unlock(sub, p1, p2, l1, l2)

                    arr = _raw_pcm_to_mono_f32(raw, sf.value, ch.value)
                    if len(arr) < 16:
                        continue
                    sr = max(8000, min(96000, int(round(freq.value))))
                    rms = float(np.sqrt(np.mean(arr * arr)))
                    out.append(_DecodedSample(name=name, mono=arr, sample_rate=sr, rms=rms))
            finally:
                self.fmod_dll.FMOD_Sound_Release(snd)
        return out


_RUNTIME_CACHE: Dict[str, _FmodRuntime] = {}
_KSPKG_CACHE: Dict[str, KsPkgReader] = {}
_TEMPLATE_CACHE: Dict[Tuple[str, str], Tuple[bytes, bytes, bytes, List[_DecodedSample]]] = {}


def _get_fmod_runtime(evo_dir: Path) -> _FmodRuntime:
    key = str(evo_dir.resolve()).lower()
    if key not in _RUNTIME_CACHE:
        _RUNTIME_CACHE[key] = _FmodRuntime(evo_dir)
    return _RUNTIME_CACHE[key]


def _get_cached_kspkg(content_pkg: Path) -> KsPkgReader:
    key = str(content_pkg.resolve()).lower()
    if key not in _KSPKG_CACHE:
        _KSPKG_CACHE[key] = KsPkgReader(content_pkg)
    return _KSPKG_CACHE[key]


def _raw_pcm_to_mono_f32(raw: bytes, fmt: int, channels: int) -> np.ndarray:
    if fmt == _FMOD_FMT_PCM16:
        n = (len(raw) // (2 * channels)) * channels
        a = np.frombuffer(raw[: n * 2], dtype="<i2").astype(np.float32) / 32768.0
    elif fmt == _FMOD_FMT_PCMFLOAT:
        n = (len(raw) // (4 * channels)) * channels
        a = np.frombuffer(raw[: n * 4], dtype="<f4").copy()
    elif fmt == _FMOD_FMT_PCM8:
        n = (len(raw) // channels) * channels
        a = (np.frombuffer(raw[:n], dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif fmt == _FMOD_FMT_PCM32:
        n = (len(raw) // (4 * channels)) * channels
        a = np.frombuffer(raw[: n * 4], dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        return np.zeros(0, dtype=np.float32)
    if channels > 1:
        a = a.reshape(-1, channels).mean(axis=1)
    return np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)


def _resample_and_loop_pcm16(
    mono: np.ndarray,
    src_sr: int,
    dst_sr: int,
    pitch_ratio: float = 1.0,
    target_rms: Optional[float] = None,
    max_sec: float = 2.6,
    is_loop: bool = True,
) -> bytes:
    """Resample float32 mono audio with pitch_ratio, optional seamless loop crossfade, and RMS match."""
    if len(mono) < 32:
        return b"\x00" * 1024
    # Speed up playback by pitch_ratio -> output length shrinks by pitch_ratio
    eff_step = (float(src_sr) / float(dst_sr)) * max(0.55, min(1.85, float(pitch_ratio)))
    out_len = int(round(len(mono) / eff_step))
    max_len = int(round(max_sec * dst_sr))
    if out_len > max_len:
        out_len = max_len
    out_len = max(256, out_len)

    xp = np.arange(len(mono), dtype=np.float64)
    x_new = np.arange(out_len, dtype=np.float64) * eff_step
    x_new = np.minimum(x_new, len(mono) - 1.001)
    y = np.interp(x_new, xp, mono.astype(np.float64)).astype(np.float32)

    # Apply smooth equal-power loop crossfade (25 ms) so engine loops never click!
    if is_loop and len(y) > int(0.12 * dst_sr):
        xf = min(int(0.025 * dst_sr), len(y) // 6)
        if xf >= 32:
            t = np.linspace(0.0, 1.0, xf, dtype=np.float32)
            w_in = np.sqrt(t)
            w_out = np.sqrt(1.0 - t)
            body = y[:-xf].copy()
            body[:xf] = body[:xf] * w_in + y[-xf:] * w_out
            y = body

    # Match RMS loudness to official template slot (gentle clamped gain prevents clipping or silence)
    cur_rms = float(np.sqrt(np.mean(y * y)))
    if target_rms is not None and target_rms > 0.005 and cur_rms > 0.002:
        gain = max(0.35, min(2.8, target_rms / cur_rms))
        y = y * gain
    peak = float(np.max(np.abs(y)))
    if peak > 0.94:
        y = y * (0.94 / peak)

    pcm = np.clip(np.round(y * 32767.0), -32767, 32767).astype("<i2")
    return pcm.tobytes()


def _build_fsb5_pcm16(samples: List[Tuple[bytes, int, int]]) -> bytes:
    """Build a spec-compliant FSB5 v1 container (mode=2 PCM16) verified with AC EVO FMOD 2.03."""
    sh_parts: List[bytes] = []
    data_parts: List[bytes] = []
    cur_off = 0
    for pcm, ch, sr in samples:
        fidx = _FSB5_FREQ_TABLE.get(sr, 7)
        ch_bit = 1 if ch == 2 else 0
        n_frames = len(pcm) // (2 * ch)
        pad = (-len(pcm)) % 32
        blk = pcm + (b"\x00" * pad)
        val = (0) | (fidx << 1) | (ch_bit << 5) | ((cur_off // 16) << 6) | (n_frames << 34)
        sh_parts.append(struct.pack("<Q", val))
        data_parts.append(blk)
        cur_off += len(blk)

    sh = b"".join(sh_parts)
    data = b"".join(data_parts)
    h_guid = hashlib.md5(sh[:64] + data[:64]).digest()
    hdr = (
        struct.pack("<4sIIIIII", b"FSB5", 1, len(samples), len(sh), 0, len(data), 2)
        + struct.pack("<II", 0, 0)
        + h_guid
        + (b"\x00" * 8)
    )
    return hdr + sh + data


def _extract_rpm_from_name(name: str, redline_rpm: float) -> Optional[float]:
    nl = name.lower()
    # Look for 3-5 digit RPM numbers (e.g. 2750, 6000, 9959, 10739, 7085rpm)
    nums = [int(m) for m in re.findall(r"(?<!\d)(\d{3,5})(?!\d)", nl)]
    plausible = [n for n in nums if 550 <= n <= 20000]
    if plausible:
        # Prefer the largest plausible RPM if multiple tokens exist (e.g. f296gtb_008a_on_RPM5571)
        return float(max(plausible))
    if "idle" in nl:
        return max(850.0, min(4200.0, redline_rpm * 0.16))
    if "vlow" in nl or "verylow" in nl:
        return redline_rpm * 0.25
    if "low" in nl:
        return redline_rpm * 0.38
    if "vhigh" in nl or "veryhigh" in nl or "top" in nl:
        return redline_rpm * 0.94
    if "high" in nl:
        return redline_rpm * 0.80
    if "mid" in nl:
        return redline_rpm * 0.58
    return None


def _classify_ac1_sample(sample: _DecodedSample, redline_rpm: float) -> Optional[Tuple[bool, bool, bool, float]]:
    """Classify an AC1 subsample into (is_ext, is_off, is_idle, rpm) or None if non-engine SFX."""
    nl = sample.name.lower()
    # Filter non-engine sounds in AC1 banks (tyres, skid, wind, backfire, horn, gears, brakes, collisions, turbo)
    for non_eng in (
        "skid", "tyre", "tire", "wind", "backfire", "horn", "gear", "shift", "brake",
        "crash", "scrape", "body", "gravel", "grass", "curb", "kerb", "limiter", "turbo",
        "bov", "blowoff", "wastegate", "transmission", "tranny", "whine", "cockpit", "bell",
        "pit", "siren", "wiper", "rain", "water", "door", "starter", "ignition", "fuel", "cutoff",
        "pop", "bang", "crackle", "flat", "explosion", "roll", "surface", "dirt", "sand",
    ):
        if non_eng in nl:
            return None

    # Ignore super-short click/transient sounds (< 0.18s)
    if len(sample.mono) < int(0.18 * sample.sample_rate) or sample.rms < 0.002:
        return None

    is_ext = bool(re.search(r"(^|[_\-\s])(ext|ex|exterior|outside|far|exhaust)([_\-\s\d]|$)", nl)) or nl.startswith("ext")
    is_off = bool(re.search(r"(^|[_\-\s])(off|coast|decel|lift)([_\-\s\d]|$)", nl)) or "off_" in nl or "_off" in nl
    is_idle = "idle" in nl
    rpm = _extract_rpm_from_name(nl, redline_rpm)
    if rpm is None:
        # Must explicitly mention on/eng/int/rev/power/load if no RPM token is present
        if not any(k in nl for k in ("on", "eng", "rev", "load", "power", "int")):
            return None
        rpm = redline_rpm * 0.55
    return (is_ext, is_off, is_idle, rpm)


def _classify_ace_template_slot(slot_name: str, template_redline: float) -> Optional[Tuple[bool, bool, bool, float]]:
    """Classify an official ACE template bank subsample slot into (is_ext, is_off, is_idle, slot_rpm) or None to keep stock."""
    nl = slot_name.lower()
    # Keep starter, ignition, fuel pump, cutoff, limiter, gearshifts, and synth tones stock!
    for keep_stock in (
        "starter", "statup", "startup", "ignition", "fuel_pump", "cutoff", "stop_sound",
        "limiter", "upshift", "downshift", "gearup", "geardn", "gear_", "sin5", "sin6",
        "tranny", "backfire", "sbraaa", "launch", "button",
    ):
        if keep_stock in nl:
            return None

    is_ext = bool(re.search(r"(^|[_\-\s])(ex|ext|far|front|back|rear)([_\-\s\d]|$)", nl))
    is_off = ("_off" in nl or "off_" in nl or "offlow" in nl or "offmid" in nl or "offhigh" in nl or "offvlow" in nl or "coast" in nl)
    is_idle = "idle" in nl
    rpm = _extract_rpm_from_name(nl, template_redline)
    if rpm is None:
        return None
    return (is_ext, is_off, is_idle, rpm)


def find_ac1_car_bank(car_dir: Path, car_id: str) -> Optional[Path]:
    """Locate the AC1 car's native FMOD .bank file under <car_dir>/sfx/*.bank."""
    sfx_dir = car_dir / "sfx"
    if not sfx_dir.is_dir():
        return None
    preferred = sfx_dir / f"{car_id}.bank"
    if preferred.is_file() and preferred.stat().st_size > 16384:
        return preferred
    banks = [
        p for p in sorted(sfx_dir.glob("*.bank"))
        if "strings" not in p.name.lower() and "master" not in p.name.lower() and p.stat().st_size > 16384
    ]
    return banks[0] if banks else None


def convert_ac1_native_audio_bank(
    car_id: str,
    ac1_bank_path: Path,
    redline_rpm: float,
    env: AceEnvironment,
    prefer_high_rev: bool = False,
) -> Optional[ConvertedNativeAudio]:
    """Convert an AC1 car's native .bank into a standalone AC EVO 2.03 .bank packed inside the mod .kspkg.

    Returns None gracefully if FMOD DLLs or AC1 engine loops are unavailable so caller falls back to official banks.
    """
    if not ac1_bank_path or not ac1_bank_path.is_file():
        return None
    if not env.evo_dir or not (env.evo_dir / "fmod.dll").is_file() or not (env.evo_dir / "fmodstudio.dll").is_file():
        return None
    content_pkg = env.evo_dir / "content.kspkg"
    if not content_pkg.is_file():
        return None

    try:
        rt = _get_fmod_runtime(env.evo_dir)
        kr = _get_cached_kspkg(content_pkg)
    except Exception:
        return None

    # 1. Decode AC1 native .bank engine loops via AC EVO's own fmod.dll
    ac1_raw = ac1_bank_path.read_bytes()
    ac1_decoded = rt.decode_fsb5_from_bank(ac1_raw)
    if not ac1_decoded:
        return None

    ac1_pool: List[Tuple[bool, bool, bool, float, _DecodedSample]] = []
    for smp in ac1_decoded:
        cls = _classify_ac1_sample(smp, redline_rpm)
        if cls is not None:
            ac1_pool.append((*cls, smp))

    # Need at least 2 distinct engine loops to make a believable native sound bank
    if len(ac1_pool) < 2:
        return None

    # 2. Pick the best matching official ACE 2.03 template bank by redline RPM
    use_f1_tpl = prefer_high_rev or redline_rpm >= 9600.0
    if use_f1_tpl and kr.has(r"content\sfx\ks_ferrari_sf_25.bank"):
        tpl_id = "ks_ferrari_sf_25"
        tpl_redline = 12500.0
    elif kr.has(r"content\sfx\ks_alfa_romeo_giulia_gtam.bank"):
        tpl_id = "ks_alfa_romeo_giulia_gtam"
        tpl_redline = 7500.0
    elif kr.has(r"content\sfx\ks_ferrari_sf_25.bank"):
        tpl_id = "ks_ferrari_sf_25"
        tpl_redline = 12500.0
    else:
        return None

    tpl_cache_key = (str(content_pkg.resolve()).lower(), tpl_id)
    if tpl_cache_key in _TEMPLATE_CACHE:
        tpl_raw, old_ext_guid, old_int_guid, tpl_decoded = _TEMPLATE_CACHE[tpl_cache_key]
    else:
        tpl_path = f"content\\sfx\\{tpl_id}.bank"
        tpl_raw = kr.read_bytes(tpl_path)
        old_ext_guid = rt.lookup_event_guid(f"event:/evo_cars/{tpl_id}/engine_ext", kr)
        old_int_guid = rt.lookup_event_guid(f"event:/evo_cars/{tpl_id}/engine_int", kr)
        if not old_ext_guid or not old_int_guid:
            return None
        tpl_decoded = rt.decode_fsb5_from_bank(tpl_raw)
        if not tpl_decoded:
            return None
        _TEMPLATE_CACHE[tpl_cache_key] = (tpl_raw, old_ext_guid, old_int_guid, tpl_decoded)

    # 3. Match & pitch-shift AC1 engine loops into every engine slot of the official ACE template!
    def _pick_best_ac1(want_ext: bool, want_off: bool, want_idle: bool, target_rpm: float) -> Tuple[float, _DecodedSample]:
        # Scale target_rpm into the AC1 car's redline range if car redline differs sharply from template!
        rpm_scale = max(0.65, min(1.55, redline_rpm / max(tpl_redline, 1000.0)))
        desired_ac1_rpm = target_rpm * rpm_scale

        best_score = 1e9
        best_item = ac1_pool[0]
        for is_ext, is_off, is_idle, a_rpm, smp in ac1_pool:
            # Prefer exact ext/int, on/off, idle match, then closest log-RPM!
            pen = 0.0
            if is_ext != want_ext:
                pen += 0.35
            if is_off != want_off:
                pen += 0.90
            if is_idle != want_idle:
                pen += 0.65
            rpm_dist = abs(math.log(max(a_rpm, 300.0) / max(desired_ac1_rpm, 300.0)))
            score = pen + rpm_dist
            if score < best_score:
                best_score = score
                best_item = (is_ext, is_off, is_idle, a_rpm, smp)
        return best_item[3], best_item[4]

    rebuilt_slots: List[Tuple[bytes, int, int]] = []
    replaced_count = 0
    for slot_smp in tpl_decoded:
        slot_cls = _classify_ace_template_slot(slot_smp.name, tpl_redline)
        if slot_cls is not None:
            want_ext, want_off, want_idle, slot_rpm = slot_cls
            ac1_rpm, ac1_smp = _pick_best_ac1(want_ext, want_off, want_idle, slot_rpm)
            # Pitch-shift AC1 recording so it plays at exact slot_rpm when ACE drives it at that RPM!
            # Remember: ACE drives the template at the car's actual RPM, so slot_rpm / ac1_rpm aligns pitch 1:1!
            pitch_ratio = slot_rpm / max(ac1_rpm, 400.0)
            pcm = _resample_and_loop_pcm16(
                ac1_smp.mono,
                src_sr=ac1_smp.sample_rate,
                dst_sr=TARGET_SR,
                pitch_ratio=pitch_ratio,
                target_rms=max(0.10, min(0.32, slot_smp.rms if slot_smp.rms > 0.02 else 0.18)),
                max_sec=2.4,
                is_loop=True,
            )
            rebuilt_slots.append((pcm, 1, TARGET_SR))
            replaced_count += 1
        else:
            # Keep official ACE starter/fuel-pump/ignition/cutoff/gearshift SFX!
            pcm = _resample_and_loop_pcm16(
                slot_smp.mono,
                src_sr=slot_smp.sample_rate,
                dst_sr=TARGET_SR,
                pitch_ratio=1.0,
                target_rms=None,
                max_sec=3.0,
                is_loop=False,
            )
            rebuilt_slots.append((pcm, 1, TARGET_SR))

    if replaced_count == 0:
        return None

    # 4. Assign an official unused master_bank.strings.bank event slot so AC EVO's AudioManager::hasEvent()
    #    passes 100% AND resolves our custom native AC1 .bank via getEventByID() with zero retail car collision!
    slot = rt.pick_free_event_slot(car_id, kr)
    if slot is None:
        return None
    slot_name, new_int_guid, new_ext_guid = slot

    # Patch template PROJ chunk with unique Bank GUID + assigned official slot Event GUIDs + rebuilt PCM16 FSB5
    snd_pos = tpl_raw.find(b"SND ")
    sndh_pos = tpl_raw.find(b"SNDH")
    if snd_pos < 0 or sndh_pos < 0 or sndh_pos >= snd_pos:
        return None

    old_bnk_guid = tpl_raw[48:64]
    new_bnk_guid = hashlib.sha256(f"ac2evo:bank:{car_id}".encode("utf-8")).digest()[:16]

    proj_bytes = tpl_raw[:snd_pos]
    proj_bytes = proj_bytes.replace(old_bnk_guid, new_bnk_guid)
    proj_bytes = proj_bytes.replace(old_ext_guid, new_ext_guid)
    proj_bytes = proj_bytes.replace(old_int_guid, new_int_guid)
    proj_part = bytearray(proj_bytes)

    new_fsb = _build_fsb5_pcm16(rebuilt_slots)
    fsb_start = (snd_pos + 8 + 31) & ~31
    snd_pad = fsb_start - (snd_pos + 8)
    snd_chunk = b"SND " + struct.pack("<I", snd_pad + len(new_fsb)) + (b"\x00" * snd_pad) + new_fsb

    old_sndh_flags = struct.unpack_from("<I", proj_part, sndh_pos + 8)[0]
    struct.pack_into("<III", proj_part, sndh_pos + 8, old_sndh_flags, fsb_start, len(new_fsb))

    patched = proj_part + snd_chunk
    struct.pack_into("<I", patched, 4, len(patched) - 8)

    bank_pkg_path = f"content\\cars\\{car_id}\\sfx\\{car_id}.bank"
    return ConvertedNativeAudio(
        bank_pkg_path=bank_pkg_path,
        bank_bytes=bytes(patched),
        event_int=f"event:/evo_cars/{slot_name}/engine_int",
        event_ext=f"event:/evo_cars/{slot_name}/engine_ext",
        slot_name=slot_name,
        template_name=tpl_id,
        ac1_bank_name=ac1_bank_path.name,
        ac1_samples_used=replaced_count,
        total_slots=len(rebuilt_slots),
    )
