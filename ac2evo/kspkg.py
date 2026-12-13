"""Official-spec AC EVO .kspkg (Kunos Package) archive reader and writer.

Format verified directly against AssettoCorsaEVOEditor.exe & AssettoCorsaEVO.exe:
  - Sequential file payloads starting at offset 0.
  - Non-.texturemips files are XOR-encrypted per-file from byte 0 with
    little-endian uint64 key 0x9F9721A97D1135C1 (entry flag byte = 1).
  - .texturemips files are stored raw/unencrypted (entry flag byte = 0)
    so DX12 DirectStorage can stream them directly.
  - Directory entries have flag=0, size=0, offset=0.
  - Zero-padding aligns the end of payload blobs to a 1 MiB (0x100000) boundary.
  - A 64 MiB (0x4000000) fixed File Table (262,144 slots x 256 bytes) is
    XOR-encrypted with 0x9F9721A97D1135C1 and written at EOF.
  - Each 256-byte File Table entry:
      [0..227]   UTF-8 path with backslashes (null-padded, max 227 bytes)
      [228]      uint8  is_directory (1 = directory, 0 = file)
      [229]      uint8  is_encrypted (1 = XOR payload, 0 = raw or directory)
      [230..231] uint16 path_length
      [232..239] uint64 FNV-1a 64-bit hash of path.lower().encode('utf-16le')
      [240..247] uint64 size
      [248..255] uint64 offset
  - Active entries are sorted strictly ascending by their 64-bit hash.
"""
from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np

KSPKG_XOR_KEY = np.uint64(0x9F9721A97D1135C1)
KSPKG_TABLE_SIZE = 64 * 1024 * 1024  # 0x4000000 (64 MiB)
KSPKG_ENTRY_SIZE = 256
KSPKG_MAX_ENTRIES = KSPKG_TABLE_SIZE // KSPKG_ENTRY_SIZE  # 262,144
KSPKG_TABLE_ALIGN = 1 * 1024 * 1024  # 0x100000 (1 MiB)
KSPKG_MAX_PATH_LEN = 227


def fnv1a64_utf16le_lower(path: str) -> int:
    """Compute MSVC std::hash<std::wstring>-compatible 64-bit FNV-1a of lowercased path."""
    norm = path.replace("/", "\\").lower()
    data = norm.encode("utf-16le")
    h = 0xCBF29CE484222325
    for b in data:
        h ^= b
        h = (h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def xor_buffer(data: bytes) -> bytes:
    """XOR a byte buffer from offset 0 with the repeating 8-byte KSPKG key."""
    n = len(data)
    if n == 0:
        return b""
    pad = (-n) % 8
    buf = data if pad == 0 else (data + b"\x00" * pad)
    arr = np.frombuffer(buf, dtype=np.uint64) ^ KSPKG_XOR_KEY
    return arr.view(np.uint8).tobytes()[:n]


def normalize_pkg_path(path: str) -> str:
    """Normalize an internal package path to lowercase-safe backslash form without leading slash."""
    p = path.replace("/", "\\").strip("\\")
    while "\\\\" in p:
        p = p.replace("\\\\", "\\")
    return p


@dataclass(frozen=True)
class KsPkgEntry:
    path: str
    offset: int
    size: int
    path_hash: int
    is_encrypted: bool
    is_dir: bool = False


class KsPkgReader:
    """Read-only inspector and extractor for .kspkg archives."""

    def __init__(self, pkg_path: Path | str):
        self.pkg_path = Path(pkg_path)
        self._entries: Dict[str, KsPkgEntry] = {}
        self._entries_lower: Dict[str, KsPkgEntry] = {}
        self._load_table()

    def _load_table(self) -> None:
        sz = self.pkg_path.stat().st_size
        if sz < KSPKG_TABLE_SIZE:
            raise ValueError(f"{self.pkg_path}: file too small ({sz} bytes) for 64 MiB table")
        with open(self.pkg_path, "rb") as f:
            f.seek(sz - KSPKG_TABLE_SIZE)
            raw = f.read(KSPKG_TABLE_SIZE)
        dec = (np.frombuffer(raw, dtype=np.uint64) ^ KSPKG_XOR_KEY).view(np.uint8).tobytes()
        for pos in range(0, KSPKG_TABLE_SIZE, KSPKG_ENTRY_SIZE):
            if dec[pos] == 0:
                break
            is_dir_flag = dec[pos + 228]
            flag = dec[pos + 229]
            plen = struct.unpack_from("<H", dec, pos + 230)[0]
            if plen == 0 or plen > KSPKG_MAX_PATH_LEN:
                break
            epath = dec[pos : pos + plen].decode("utf-8", errors="replace")
            h, fsize, foff = struct.unpack_from("<QQQ", dec, pos + 232)
            ent = KsPkgEntry(
                path=epath,
                offset=foff,
                size=fsize,
                path_hash=h,
                is_encrypted=(flag == 1),
                is_dir=(is_dir_flag == 1),
            )
            self._entries[epath] = ent
            self._entries_lower[epath.lower()] = ent

    def list_entries(self) -> List[KsPkgEntry]:
        return list(self._entries.values())

    def has(self, path: str) -> bool:
        return normalize_pkg_path(path).lower() in self._entries_lower

    def get_entry(self, path: str) -> Optional[KsPkgEntry]:
        return self._entries_lower.get(normalize_pkg_path(path).lower())

    def read_bytes(self, path: str) -> bytes:
        ent = self.get_entry(path)
        if ent is None:
            raise KeyError(f"Path not found in {self.pkg_path.name}: {path}")
        if ent.size == 0:
            return b""
        with open(self.pkg_path, "rb") as f:
            f.seek(ent.offset)
            raw = f.read(ent.size)
        return xor_buffer(raw) if ent.is_encrypted else raw

    def find_by_prefix(self, prefix: str, suffix: str = "") -> List[KsPkgEntry]:
        pref = normalize_pkg_path(prefix).lower()
        suf = suffix.lower()
        out = []
        for k, ent in self._entries_lower.items():
            if k.startswith(pref) and (not suf or k.endswith(suf)):
                out.append(ent)
        return sorted(out, key=lambda e: e.path)


class KsPkgWriter:
    """Official-spec .kspkg archive builder matching AssettoCorsaEVOEditor.exe."""

    def __init__(self) -> None:
        # Map lowercased path -> (canonical_path, raw_bytes)
        self._files: Dict[str, Tuple[str, bytes]] = {}

    def add_bytes(self, pkg_path: str, data: bytes) -> None:
        norm = normalize_pkg_path(pkg_path)
        if len(norm.encode("utf-8")) > KSPKG_MAX_PATH_LEN:
            raise ValueError(f"Package path exceeds {KSPKG_MAX_PATH_LEN} bytes: {norm}")
        self._files[norm.lower()] = (norm, data)

    def add_file(self, pkg_path: str, disk_path: Path | str) -> None:
        self.add_bytes(pkg_path, Path(disk_path).read_bytes())

    def add_directory_tree(self, root_dir: Path | str, base_pkg_prefix: str = "") -> int:
        root = Path(root_dir)
        count = 0
        for p in sorted(root.rglob("*")):
            if p.is_file():
                rel = p.relative_to(root).as_posix()
                pkg_p = f"{base_pkg_prefix}\\{rel}" if base_pkg_prefix else rel
                self.add_file(pkg_p, p)
                count += 1
        return count

    @property
    def file_count(self) -> int:
        return len(self._files)

    def write(self, out_path: Path | str) -> Tuple[int, int]:
        """Write the .kspkg archive. Returns (total_entries_including_dirs, total_bytes)."""
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        # Collect all implicit parent directories (matching sdk.kspkg / content.kspkg)
        dir_paths: Dict[str, str] = {}
        for _, (canonical, _) in self._files.items():
            parts = canonical.split("\\")
            for i in range(1, len(parts)):
                dp = "\\".join(parts[:i])
                dir_paths.setdefault(dp.lower(), dp)

        total_entries = len(self._files) + len(dir_paths)
        if total_entries > KSPKG_MAX_ENTRIES:
            raise ValueError(f"Too many files in package: {total_entries} > {KSPKG_MAX_ENTRIES}")

        records: List[Tuple[int, str, bool, bool, int, int]] = []
        # Deterministic payload order: sorted by path
        sorted_files = sorted(self._files.values(), key=lambda kv: kv[0].lower())

        with open(out_path, "wb") as f:
            # 1. Write file payloads
            for canonical, payload in sorted_files:
                offset = f.tell()
                size = len(payload)
                # Official packager rule: .texturemips stays raw (flag=0); all other files XORed (flag=1)
                is_enc = not canonical.lower().endswith(".texturemips")
                if size > 0:
                    f.write(xor_buffer(payload) if is_enc else payload)
                h = fnv1a64_utf16le_lower(canonical)
                records.append((h, canonical, False, is_enc, size, offset))

            # 2. Add directory records (is_dir=1 at byte 228, is_enc=0 at byte 229, size=0, offset=0)
            for dp in dir_paths.values():
                records.append((fnv1a64_utf16le_lower(dp), dp, True, False, 0, 0))

            # 3. Pad stream to 1 MiB boundary (0x100000) before table — matches Editor 0x141a7b822
            pos = f.tell()
            rem = pos & (KSPKG_TABLE_ALIGN - 1)
            pad_len = KSPKG_TABLE_ALIGN - rem  # Editor always writes (0x100000 - (pos & 0xfffff))
            f.write(b"\x00" * pad_len)

            # 4. Sort table strictly ascending by 64-bit FNV-1a hash
            records.sort(key=lambda r: r[0])

            # 5. Build 64 MiB table buffer and XOR it
            table = bytearray(KSPKG_TABLE_SIZE)
            for idx, (h, canonical, is_dir, is_enc, size, offset) in enumerate(records):
                base = idx * KSPKG_ENTRY_SIZE
                path_bytes = canonical.lower().encode("utf-8")
                plen = len(path_bytes)
                table[base : base + plen] = path_bytes
                table[base + 228] = 1 if is_dir else 0
                table[base + 229] = 1 if is_enc else 0
                struct.pack_into("<H", table, base + 230, plen)
                struct.pack_into("<QQQ", table, base + 232, h, size, offset)

            # Fast in-place numpy XOR of 64 MiB table
            tbl_arr = np.frombuffer(table, dtype=np.uint64) ^ KSPKG_XOR_KEY
            f.write(tbl_arr.tobytes())
            total_bytes = f.tell()

        return len(records), total_bytes
