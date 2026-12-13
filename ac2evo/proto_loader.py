"""Loads official AC EVO Protobuf schemas directly from the installed AC EVO SDK."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, Optional

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

_CACHED_POOL: Optional[descriptor_pool.DescriptorPool] = None
_CACHED_SOURCE: Optional[str] = None
_CACHED_SIG: Optional[Dict] = None


def invalidate_cache() -> None:
    """Clear the in-memory DescriptorPool cache so subsequent calls re-validate against disk."""
    global _CACHED_POOL, _CACHED_SOURCE, _CACHED_SIG
    _CACHED_POOL = None
    _CACHED_SOURCE = None
    _CACHED_SIG = None


def _exe_sig(exe_path: Path) -> Dict:
    stat = exe_path.stat()
    return {"exe": str(exe_path), "size": stat.st_size, "mtime": int(stat.st_mtime)}


def _default_cache_dir() -> Path:
    if getattr(sys, "frozen", False):
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ac2evo" / "cache"
        return base / "protos"
    return Path(__file__).resolve().parent / ".cache" / "protos"


def extract_protos_from_exe(exe_path: Path, cache_dir: Optional[Path] = None) -> Path:
    """Extract embedded FileDescriptorProtos from AssettoCorsaEVOEditor.exe (or Game exe) and cache."""
    cache = cache_dir or _default_cache_dir()
    meta_path = cache / "_meta.json"
    sig = _exe_sig(exe_path)

    if meta_path.is_file():
        try:
            old = json.loads(meta_path.read_text(encoding="utf-8"))
            if old == sig and any(cache.glob("*.pb")):
                return cache
        except Exception:
            pass

    cache.mkdir(parents=True, exist_ok=True)
    data = exe_path.read_bytes()
    found: Dict[str, bytes] = {}

    for m in re.finditer(rb"[a-zA-Z0-9_./\\-]{1,120}\.proto", data):
        start, end = m.start(), m.end()
        name = m.group(0).decode("ascii", errors="ignore")
        plen = end - start
        if plen > 127 or start < 2:
            continue
        if data[start - 2] != 0x0A or data[start - 1] != plen:
            continue

        base = start - 2
        p = base
        max_p = min(len(data), base + 256 * 1024)
        valid_end = base
        while p < max_p:
            tag_start = p
            shift = 0
            tag = 0
            bad = False
            while p < max_p:
                b = data[p]
                p += 1
                tag |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
                if shift > 35:
                    bad = True
                    break
            if bad or tag == 0:
                break
            fnum = tag >> 3
            wtype = tag & 7
            if fnum < 1 or fnum > 17 or wtype not in (0, 2):
                break
            if wtype == 0:
                shift = 0
                while p < max_p:
                    b = data[p]
                    p += 1
                    if not (b & 0x80):
                        break
                    shift += 7
                    if shift > 63:
                        bad = True
                        break
                if bad:
                    break
            else:
                shift = 0
                ln = 0
                while p < max_p:
                    b = data[p]
                    p += 1
                    ln |= (b & 0x7F) << shift
                    if not (b & 0x80):
                        break
                    shift += 7
                    if shift > 28:
                        bad = True
                        break
                if bad or ln < 0 or p + ln > max_p:
                    break
                p += ln
            if fnum == 1 and tag_start != base:
                break
            valid_end = p

        if valid_end > base + plen + 2:
            raw = data[base:valid_end]
            fdp = descriptor_pb2.FileDescriptorProto()
            try:
                fdp.ParseFromString(raw)
                if fdp.name == name and (len(fdp.message_type) > 0 or len(fdp.enum_type) > 0):
                    if name not in found or len(raw) > len(found[name]):
                        found[name] = raw
            except Exception:
                pass

    if len(found) < 20:
        raise RuntimeError(f"Only extracted {len(found)} protobuf descriptors from {exe_path}")

    for old_pb in cache.glob("*.pb"):
        old_pb.unlink(missing_ok=True)
    for name, raw in found.items():
        safe = name.replace("/", "__").replace("\\", "__") + ".pb"
        (cache / safe).write_bytes(raw)
    meta_path.write_text(json.dumps(sig, indent=2), encoding="utf-8")
    return cache


def get_descriptor_pool(sdk_exe: Optional[Path] = None) -> descriptor_pool.DescriptorPool:
    """Return a cached DescriptorPool containing all official AC EVO protobuf schemas.

    Automatically detects when the installed AC EVO SDK or retail game binary has been
    updated (size or mtime changed) and refreshes the cached schemas.
    """
    global _CACHED_POOL, _CACHED_SOURCE, _CACHED_SIG

    resolved_exe = sdk_exe if (sdk_exe is not None and sdk_exe.is_file()) else None
    if resolved_exe is None:
        from .sdk_bridge import detect_environment

        env = detect_environment()
        cand = env.sdk_editor_exe or env.evo_game_exe
        if cand is not None and cand.is_file():
            resolved_exe = cand

    target_sig = _exe_sig(resolved_exe) if resolved_exe is not None else None
    if _CACHED_POOL is not None:
        if target_sig is not None and _CACHED_SIG == target_sig:
            return _CACHED_POOL
        if target_sig is None and sdk_exe is None:
            return _CACHED_POOL

    cache = _default_cache_dir()
    if resolved_exe is not None:
        cache = extract_protos_from_exe(resolved_exe, cache)
    elif not any(cache.glob("*.pb")):
        raise FileNotFoundError(
            "Could not locate AssettoCorsaEVOEditor.exe or AssettoCorsaEVO.exe to load official schemas."
        )

    fdps: Dict[str, descriptor_pb2.FileDescriptorProto] = {}
    for p in sorted(cache.glob("*.pb")):
        fdp = descriptor_pb2.FileDescriptorProto()
        fdp.ParseFromString(p.read_bytes())
        fdps[fdp.name] = fdp

    pool = descriptor_pool.DescriptorPool()
    added = set()

    def add_recursive(name: str) -> None:
        if name in added or name not in fdps:
            return
        for dep in fdps[name].dependency:
            add_recursive(dep)
        try:
            pool.Add(fdps[name])
        except Exception:
            pass
        added.add(name)

    for name in sorted(fdps):
        add_recursive(name)

    _CACHED_POOL = pool
    _CACHED_SOURCE = str(resolved_exe) if resolved_exe else None
    _CACHED_SIG = target_sig
    return pool


def get_message_class(message_name: str, sdk_exe: Optional[Path] = None):
    """Return the dynamically constructed Protobuf Message class for an AC EVO message."""
    pool = get_descriptor_pool(sdk_exe)
    desc = pool.FindMessageTypeByName(message_name)
    return message_factory.GetMessageClass(desc)
