"""Local HTTP + JSON backend server for ac2evo Studio native desktop workbench."""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .ac1_reader import EncryptedModError, parse_ini
from .car_assembler import ConvertOptions, convert_ac1_car_to_evo
from .sdk_bridge import AceEnvironment, OfficialAssetCatalog, detect_environment, launch_sdk_editor
from .showroom import (
    ShowroomCache,
    ShowroomScene,
    build_ac1_car_showroom,
    build_evo_car_showroom,
    get_showroom_texture_png,
)
from .track_converter import (
    TrackConvertOptions,
    convert_ac1_track_to_evo,
    list_ac1_tracks,
    read_ac1_ai_spline,
)
from .workshop import (
    apply_car_tuning,
    apply_material_and_livery_edit,
    clone_car_variant,
    delete_installed_mod,
    extract_mod_thumbnail_png,
    inspect_car_workshop,
    install_ready_kspkg_drop,
    restore_mod_backup,
    scan_installed_mods,
    toggle_mod_enabled,
)


def _ui_static_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        p = Path(getattr(sys, "_MEIPASS")) / "ac2evo" / "studio_ui"
        if p.is_dir():
            return p
    return Path(__file__).resolve().parent / "studio_ui"


def _is_ace_running() -> bool:
    try:
        cp = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq AssettoCorsaEVO.exe", "/NH"],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "AssettoCorsaEVO.exe" in cp.stdout
    except Exception:
        return False


class StudioState:
    """Thread-safe shared backend state: cached environment, catalog, thumbnails, and async jobs."""

    def __init__(self, initial_sources: Optional[List[Path]] = None) -> None:
        self.env: AceEnvironment = detect_environment()
        self._catalog: Optional[OfficialAssetCatalog] = None
        self._catalog_lock = threading.Lock()
        self._thumb_cache: Dict[str, Optional[bytes]] = {}
        self._ac1_cars_cache: Optional[List[Dict[str, Any]]] = None
        self._ac1_tracks_cache: Optional[List[Dict[str, Any]]] = None
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._job_order: List[str] = []
        self._jobs_lock = threading.Lock()
        self.showroom_cache = ShowroomCache(max_scenes=4)
        self.initial_sources: List[str] = [str(p) for p in (initial_sources or []) if Path(p).exists()]
        self.last_heartbeat = time.monotonic()
        self.has_client_connected = False
        self.bye_at: Optional[float] = None

    def get_showroom_scene(self, source: str, item_id: str, force: bool = False) -> ShowroomScene:
        src = "ac1" if source == "ac1" else "evo"
        key = f"{src}:{item_id}"
        if not force:
            cached = self.showroom_cache.get(key)
            if cached is not None:
                return cached
        sc = build_ac1_car_showroom(item_id, self.env) if src == "ac1" else build_evo_car_showroom(item_id, self.env)
        self.showroom_cache.put(sc)
        return sc

    def get_catalog(self) -> OfficialAssetCatalog:
        with self._catalog_lock:
            if self._catalog is None:
                self._catalog = OfficialAssetCatalog(self.env)
            return self._catalog

    def list_ac1_cars_fast(self, force: bool = False) -> List[Dict[str, Any]]:
        if self._ac1_cars_cache is not None and not force:
            return self._ac1_cars_cache
        out: List[Dict[str, Any]] = []
        cdir = self.env.ac1_cars_dir
        if cdir and cdir.is_dir():
            for sub in sorted(cdir.iterdir(), key=lambda p: p.name.lower()):
                if not sub.is_dir():
                    continue
                if not any(sub.glob("*.kn5")):
                    continue
                ui_p = sub / "ui" / "ui_car.json"
                name = sub.name
                brand = ""
                cls = ""
                if ui_p.is_file():
                    try:
                        txt = ui_p.read_text(encoding="utf-8-sig", errors="replace")
                        import re as _re
                        obj = json.loads(_re.sub(r",\s*([}\]])", r"\1", txt))
                        if isinstance(obj, dict):
                            name = str(obj.get("name") or name).strip()
                            brand = str(obj.get("brand") or "").strip()
                            cls = str(obj.get("class") or "").strip()
                    except Exception:
                        pass
                skins_dir = sub / "skins"
                skins = (
                    [d.name for d in sorted(skins_dir.iterdir(), key=lambda p: p.name.lower()) if d.is_dir()]
                    if skins_dir.is_dir()
                    else []
                )
                has_sfx = (sub / "sfx").is_dir() and any((sub / "sfx").glob("*.bank"))
                out.append(
                    {
                        "id": sub.name,
                        "path": str(sub),
                        "name": name,
                        "brand": brand,
                        "class": cls,
                        "skins": skins,
                        "has_native_sfx": has_sfx,
                    }
                )
        self._ac1_cars_cache = out
        return out

    def list_ac1_tracks_fast(self, force: bool = False) -> List[Dict[str, Any]]:
        if self._ac1_tracks_cache is not None and not force:
            return self._ac1_tracks_cache
        tracks = list_ac1_tracks(self.env.ac1_dir)
        out = [
            {
                "id": t.track_id,
                "path": str(t.root_dir),
                "name": t.display_name,
                "country": t.country or "Unknown",
                "city": t.city,
                "length_m": t.length_m,
                "pitboxes": t.pitboxes,
                "has_preview": t.preview_path is not None,
                "layouts": [
                    {
                        "id": ly.layout_id,
                        "name": ly.display_name,
                        "length_m": ly.length_m,
                        "pitboxes": ly.pitboxes,
                        "has_ai": ly.fast_lane_ai is not None,
                    }
                    for ly in t.layouts
                ],
            }
            for t in tracks
        ]
        self._ac1_tracks_cache = out
        return out

    def get_mod_thumb(self, mod_id: str, force: bool = False) -> Optional[bytes]:
        if not force and mod_id in self._thumb_cache:
            return self._thumb_cache[mod_id]
        data = extract_mod_thumbnail_png(mod_id, self.env)
        self._thumb_cache[mod_id] = data
        return data

    def invalidate_thumb(self, mod_id: str) -> None:
        self._thumb_cache.pop(mod_id, None)

    def create_job(self, kind: str, title: str, total: int) -> str:
        jid = uuid.uuid4().hex[:10]
        with self._jobs_lock:
            self._jobs[jid] = {
                "id": jid,
                "kind": kind,
                "title": title,
                "status": "running",
                "progress": 0,
                "current": "",
                "done": 0,
                "total": total,
                "succeeded": 0,
                "failed": 0,
                "logs": [],
                "results": [],
                "started_at": time.time(),
            }
            self._job_order.append(jid)
            if len(self._job_order) > 20:
                old = self._job_order.pop(0)
                self._jobs.pop(old, None)
        return jid

    def log_job(self, jid: str, msg: str, progress: Optional[int] = None, current: Optional[str] = None) -> None:
        ts = time.strftime("%H:%M:%S")
        with self._jobs_lock:
            j = self._jobs.get(jid)
            if not j:
                return
            j["logs"].append(f"[{ts}] {msg}")
            if len(j["logs"]) > 400:
                j["logs"] = j["logs"][-400:]
            if progress is not None:
                j["progress"] = max(0, min(100, int(progress)))
            if current is not None:
                j["current"] = current

    def finish_job(self, jid: str, status: str = "done") -> None:
        with self._jobs_lock:
            j = self._jobs.get(jid)
            if j:
                j["status"] = status
                if status == "done":
                    j["progress"] = 100

    def get_jobs_snapshot(self) -> List[Dict[str, Any]]:
        with self._jobs_lock:
            return [dict(self._jobs[jid]) for jid in reversed(self._job_order) if jid in self._jobs]


def _make_handler(state: StudioState, static_dir: Path):
    class StudioHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return  # Keep terminal spotless

        def _send_json(self, obj: Any, status: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(self, raw: bytes, content_type: str, cache: str = "no-store") -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> Dict[str, Any]:
            n = int(self.headers.get("Content-Length", "0") or 0)
            if n <= 0:
                return {}
            raw = self.rfile.read(n)
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            state.last_heartbeat = time.monotonic()
            state.has_client_connected = True
            state.bye_at = None
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            try:
                if path == "/api/env":
                    e = state.env
                    cat = state.get_catalog()
                    mods = scan_installed_mods(e)
                    cars = state.list_ac1_cars_fast()
                    tracks = state.list_ac1_tracks_fast()
                    self._send_json(
                        {
                            "version": __version__,
                            "ac1_ok": bool(e.ac1_cars_dir and e.ac1_cars_dir.is_dir()),
                            "ac1_dir": str(e.ac1_dir) if e.ac1_dir else "",
                            "evo_ok": bool(e.evo_dir and e.evo_dir.is_dir()),
                            "evo_dir": str(e.evo_dir) if e.evo_dir else "",
                            "sdk_ok": bool(e.sdk_editor_exe and e.sdk_editor_exe.is_file()),
                            "sdk_dir": str(e.sdk_dir) if e.sdk_dir else "",
                            "mods_dir": str(e.mods_dir),
                            "mods_ok": e.mods_dir.is_dir(),
                            "ace_running": _is_ace_running(),
                            "ac1_cars_count": len(cars),
                            "ac1_tracks_count": len(tracks),
                            "installed_mods_count": len(mods),
                            "installed_enabled_count": sum(1 for m in mods if m["enabled"]),
                            "tyres_count": len(cat.tyres),
                            "audio_banks_count": len(cat.audio_presets),
                            "initial_sources": state.initial_sources,
                        }
                    )
                    return

                if path == "/api/catalog":
                    cat = state.get_catalog()
                    self._send_json(
                        {
                            "audio_banks": [
                                {
                                    "car_id": a.car_id,
                                    "label": a.label,
                                    "redline": a.redline,
                                    "turbo": a.turbo,
                                    "bank_path": a.bank_path,
                                }
                                for a in sorted(cat.audio_presets, key=lambda x: x.label.lower())
                            ],
                            "tyres": [
                                {
                                    "path": t.tyre_path,
                                    "name": Path(t.tyre_path).stem,
                                    "category": t.category,
                                    "width_mm": t.width_mm,
                                    "rim_in": t.rim_in,
                                }
                                for t in sorted(cat.tyres, key=lambda x: (x.category, x.width_mm, x.rim_in))
                            ],
                        }
                    )
                    return

                if path == "/api/ac1/cars":
                    force = qs.get("refresh", ["0"])[0] == "1"
                    self._send_json({"cars": state.list_ac1_cars_fast(force=force)})
                    return

                if path.startswith("/api/ac1/car-preview/"):
                    cid = urllib.parse.unquote(path[len("/api/ac1/car-preview/") :])
                    skin = qs.get("skin", [""])[0]
                    cdir = (state.env.ac1_cars_dir / cid) if state.env.ac1_cars_dir else None
                    img_p: Optional[Path] = None
                    if cdir and cdir.is_dir():
                        if skin:
                            for fn in ("preview.jpg", "preview.png"):
                                cand = cdir / "skins" / skin / fn
                                if cand.is_file():
                                    img_p = cand
                                    break
                        if img_p is None and (cdir / "skins").is_dir():
                            for fn in ("preview.jpg", "preview.png"):
                                found = next((cdir / "skins").rglob(fn), None)
                                if found is not None:
                                    img_p = found
                                    break
                    if img_p and img_p.is_file():
                        mt = "image/png" if img_p.suffix.lower() == ".png" else "image/jpeg"
                        self._send_bytes(img_p.read_bytes(), mt, cache="public, max-age=300")
                    else:
                        self.send_error(HTTPStatus.NOT_FOUND)
                    return

                if path == "/api/ac1/tracks":
                    force = qs.get("refresh", ["0"])[0] == "1"
                    self._send_json({"tracks": state.list_ac1_tracks_fast(force=force)})
                    return

                if path.startswith("/api/ac1/track-preview/"):
                    tid = urllib.parse.unquote(path[len("/api/ac1/track-preview/") :])
                    tdir = (state.env.ac1_dir / "content" / "tracks" / tid) if state.env.ac1_dir else None
                    img_p = None
                    if tdir and tdir.is_dir():
                        for cand in (tdir / "ui" / "preview.png", tdir / "ui" / "preview.jpg"):
                            if cand.is_file():
                                img_p = cand
                                break
                        if img_p is None and (tdir / "ui").is_dir():
                            img_p = next((tdir / "ui").rglob("preview.png"), None) or next((tdir / "ui").rglob("preview.jpg"), None)
                    if img_p and img_p.is_file():
                        mt = "image/png" if img_p.suffix.lower() == ".png" else "image/jpeg"
                        self._send_bytes(img_p.read_bytes(), mt, cache="public, max-age=300")
                    else:
                        self.send_error(HTTPStatus.NOT_FOUND)
                    return

                if path.startswith("/api/ac1/track-spline/"):
                    tid = urllib.parse.unquote(path[len("/api/ac1/track-spline/") :])
                    lid = qs.get("layout", [""])[0]
                    tdir = (state.env.ac1_dir / "content" / "tracks" / tid) if state.env.ac1_dir else None
                    fl_p = None
                    pl_p = None
                    if tdir and tdir.is_dir():
                        if lid and (tdir / lid / "ai" / "fast_lane.ai").is_file():
                            fl_p = tdir / lid / "ai" / "fast_lane.ai"
                            pl_p = tdir / lid / "ai" / "pit_lane.ai"
                        else:
                            fl_p = tdir / "ai" / "fast_lane.ai"
                            pl_p = tdir / "ai" / "pit_lane.ai"
                    sp = read_ac1_ai_spline(fl_p)
                    psp = read_ac1_ai_spline(pl_p)
                    if sp is None:
                        self._send_json({"has_spline": False, "points": [], "pit": []})
                        return
                    step = max(1, len(sp.points) // 260)
                    pts = [[round(float(p[0]), 2), round(float(p[2]), 2), round(float(p[1]), 2)] for p in sp.points[::step]]
                    pit_pts = []
                    if psp is not None:
                        pstep = max(1, len(psp.points) // 120)
                        pit_pts = [[round(float(p[0]), 2), round(float(p[2]), 2)] for p in psp.points[::pstep]]
                    self._send_json(
                        {
                            "has_spline": True,
                            "is_closed": sp.is_closed,
                            "length_m": round(sp.total_length_m, 1),
                            "raw_points": len(sp.points),
                            "points": pts,
                            "pit": pit_pts,
                        }
                    )
                    return

                if path == "/api/mods":
                    self._send_json({"mods": scan_installed_mods(state.env)})
                    return

                if path.startswith("/api/mods/thumb/"):
                    mid = urllib.parse.unquote(path[len("/api/mods/thumb/") :])
                    force = qs.get("t", [""])[0] != ""
                    raw = state.get_mod_thumb(mid, force=force)
                    if raw:
                        mt = "image/jpeg" if raw[:2] == b"\xff\xd8" else "image/png"
                        self._send_bytes(raw, mt, cache="public, max-age=120")
                    else:
                        self.send_error(HTTPStatus.NOT_FOUND)
                    return

                if path.startswith("/api/workshop/"):
                    mid = urllib.parse.unquote(path[len("/api/workshop/") :])
                    self._send_json(inspect_car_workshop(mid, state.env))
                    return

                if path == "/api/showroom/manifest":
                    src = qs.get("source", ["evo"])[0]
                    item_id = qs.get("id", [""])[0]
                    force = qs.get("force", [""])[0] == "1"
                    if not item_id:
                        self._send_json({"error": "Missing id"}, status=400)
                        return
                    try:
                        sc = state.get_showroom_scene(src, item_id, force=force)
                        self._send_json(sc.manifest)
                    except EncryptedModError as exc:
                        self._send_json({"error": f"加密 KN5 模组不支持预览：{exc}"}, status=422)
                    return

                if path == "/api/showroom/mesh.bin":
                    src = qs.get("source", ["evo"])[0]
                    item_id = qs.get("id", [""])[0]
                    if not item_id:
                        self.send_error(HTTPStatus.BAD_REQUEST)
                        return
                    sc = state.get_showroom_scene(src, item_id, force=False)
                    self._send_bytes(sc.mesh_blob, "application/octet-stream", cache="private, max-age=120")
                    return

                if path == "/api/showroom/tex":
                    src = qs.get("source", ["evo"])[0]
                    item_id = qs.get("id", [""])[0]
                    idx = int(qs.get("idx", ["-1"])[0])
                    sc = state.get_showroom_scene(src, item_id, force=False)
                    png = get_showroom_texture_png(sc, idx, state.env)
                    if png:
                        self._send_bytes(png, "image/png", cache="public, max-age=300")
                    else:
                        self.send_error(HTTPStatus.NOT_FOUND)
                    return

                if path == "/api/jobs":
                    self._send_json({"jobs": state.get_jobs_snapshot()})
                    return

                # Serve static Studio UI assets
                rel = "index.html" if path in ("/", "") else path.lstrip("/")
                fp = (static_dir / rel).resolve()
                if not str(fp).startswith(str(static_dir.resolve())) or not fp.is_file():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                ctype, _ = mimetypes.guess_type(str(fp))
                self._send_bytes(fp.read_bytes(), ctype or "application/octet-stream", cache="no-cache")
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)

        def do_POST(self) -> None:
            state.last_heartbeat = time.monotonic()
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path == "/api/ping":
                state.has_client_connected = True
                state.bye_at = None
                self._send_json({"ok": True})
                return
            if path == "/api/bye":
                state.bye_at = time.monotonic()
                self._send_json({"ok": True})
                return
            state.has_client_connected = True
            state.bye_at = None
            try:
                body = self._read_json_body()

                if path == "/api/mods/toggle":
                    res = toggle_mod_enabled(str(body["id"]), bool(body["enable"]), state.env)
                    self._send_json(res)
                    return

                if path == "/api/mods/delete":
                    mid = str(body["id"])
                    res = delete_installed_mod(mid, state.env)
                    state.invalidate_thumb(mid)
                    state.showroom_cache.invalidate(mid)
                    self._send_json(res)
                    return

                if path == "/api/mods/restore":
                    mid = str(body["id"])
                    ok = restore_mod_backup(mid, state.env)
                    state.invalidate_thumb(mid)
                    state.showroom_cache.invalidate(mid)
                    self._send_json({"id": mid, "restored": ok})
                    return

                if path == "/api/mods/clone":
                    res = clone_car_variant(
                        str(body["src_id"]),
                        str(body["new_id"]),
                        str(body["display_name"]),
                        state.env,
                    )
                    self._send_json(res)
                    return

                if path.startswith("/api/workshop/") and path.endswith("/tune"):
                    mid = urllib.parse.unquote(path[len("/api/workshop/") : -len("/tune")])
                    updated = apply_car_tuning(mid, body, env=state.env, catalog=state.get_catalog())
                    self._send_json(updated)
                    return

                if path.startswith("/api/workshop/") and path.endswith("/material"):
                    mid = urllib.parse.unquote(path[len("/api/workshop/") : -len("/material")])
                    liv_bytes = None
                    if body.get("livery_base64"):
                        b64 = str(body["livery_base64"])
                        if "," in b64:
                            b64 = b64.split(",", 1)[1]
                        liv_bytes = base64.b64decode(b64)
                    updated = apply_material_and_livery_edit(
                        mod_id=mid,
                        material_path=str(body["material_path"]),
                        color_rgba=body.get("color_rgba"),
                        roughness=body.get("roughness"),
                        metalness=body.get("metalness"),
                        clearcoat=body.get("clearcoat"),
                        clearcoat_roughness=body.get("clearcoat_roughness"),
                        livery_image_bytes=liv_bytes,
                        livery_filename=str(body.get("livery_filename") or "custom_livery.png"),
                        update_thumbnail=bool(body.get("update_thumbnail", False)),
                        env=state.env,
                    )
                    if body.get("update_thumbnail"):
                        state.invalidate_thumb(mid)
                    state.showroom_cache.invalidate(mid)
                    self._send_json(updated)
                    return

                if path == "/api/convert/cars":
                    sources = [Path(s) for s in body.get("sources", []) if s]
                    if not sources:
                        self._send_json({"error": "未选择任何车辆目录或压缩包"}, status=400)
                        return
                    jid = state.create_job("cars", f"转换 {len(sources)} 辆 AC1 车辆", len(sources))
                    opts_dict = dict(body)

                    def _run_cars() -> None:
                        cat = state.get_catalog()
                        for idx, src in enumerate(sources):
                            state.log_job(jid, f"[{idx + 1}/{len(sources)}] 开始转换 {src.name} ...", current=src.name)
                            try:
                                opts = ConvertOptions(
                                    skin_name=(opts_dict.get("skin_name") or None) if len(sources) == 1 else None,
                                    audio_mode=str(opts_dict.get("audio_mode") or "native"),
                                    audio_override_car_id=opts_dict.get("audio_override_car_id") or None,
                                    max_texture_size=int(opts_dict.get("max_texture_size") or 1024),
                                    tyre_mesh_mode=str(opts_dict.get("tyre_mesh_mode") or "auto"),
                                    export_sdk_workspace=bool(opts_dict.get("export_sdk_workspace", False)),
                                    install_to_mods=True,
                                )

                                def _pcb(p: int, m: str, _i=idx) -> None:
                                    overall = int(((_i + p / 100.0) / len(sources)) * 100)
                                    state.log_job(jid, f"  {m}", progress=overall)

                                res = convert_ac1_car_to_evo(src, options=opts, env=state.env, catalog=cat, progress_cb=_pcb)
                                state.invalidate_thumb(res.car_id)
                                with state._jobs_lock:
                                    j = state._jobs[jid]
                                    j["done"] += 1
                                    j["succeeded"] += 1
                                    j["results"].append(
                                        {
                                            "id": res.car_id,
                                            "name": res.display_name,
                                            "size_mb": res.kspkg_size_mb,
                                            "elapsed": res.elapsed_sec,
                                            "audio": res.audio_bank,
                                        }
                                    )
                                state.log_job(
                                    jid,
                                    f"完成 {res.display_name} ({res.kspkg_size_mb} MB · {res.elapsed_sec}s · {res.audio_bank})",
                                )
                            except EncryptedModError as enc:
                                with state._jobs_lock:
                                    state._jobs[jid]["done"] += 1
                                    state._jobs[jid]["failed"] += 1
                                state.log_job(jid, f"跳过加密 Mod {src.name}: {enc}")
                            except Exception as exc:
                                with state._jobs_lock:
                                    state._jobs[jid]["done"] += 1
                                    state._jobs[jid]["failed"] += 1
                                state.log_job(jid, f"失败 {src.name}: {exc}")
                        state.finish_job(jid, "done")

                    threading.Thread(target=_run_cars, daemon=True).start()
                    self._send_json({"job_id": jid})
                    return

                if path == "/api/convert/tracks":
                    items = body.get("items", [])
                    if not items:
                        self._send_json({"error": "未选择任何赛道"}, status=400)
                        return
                    jid = state.create_job("tracks", f"转换 {len(items)} 条 AC1 赛道", len(items))
                    opts_dict = dict(body)

                    def _run_tracks() -> None:
                        for idx, it in enumerate(items):
                            src = Path(it["path"]) if isinstance(it, dict) else Path(it)
                            lid = it.get("layout_id") if isinstance(it, dict) else None
                            state.log_job(jid, f"[{idx + 1}/{len(items)}] 开始转换赛道 {src.name} ...", current=src.name)
                            try:
                                opts = TrackConvertOptions(
                                    layout_id=lid if lid else None,
                                    max_texture_size=int(opts_dict.get("max_texture_size") or 1024),
                                    spatial_cell_m=float(opts_dict.get("spatial_cell_m") or 250.0),
                                    export_sdk_workspace=bool(opts_dict.get("export_sdk_workspace", False)),
                                    update_track_registry=bool(opts_dict.get("update_track_registry", True)),
                                    install_to_mods=True,
                                )

                                def _pcb(p: int, m: str, _i=idx) -> None:
                                    overall = int(((_i + p / 100.0) / len(items)) * 100)
                                    state.log_job(jid, f"  {m}", progress=overall)

                                res = convert_ac1_track_to_evo(src, options=opts, env=state.env, progress_cb=_pcb)
                                state.invalidate_thumb(res.track_id)
                                with state._jobs_lock:
                                    j = state._jobs[jid]
                                    j["done"] += 1
                                    j["succeeded"] += 1
                                    j["results"].append(
                                        {
                                            "id": res.track_id,
                                            "name": res.display_name,
                                            "size_mb": res.kspkg_size_mb,
                                            "elapsed": res.elapsed_sec,
                                            "tris": res.total_tris,
                                            "colliders": res.collider_chunks,
                                        }
                                    )
                                state.log_job(
                                    jid,
                                    f"完成赛道 {res.display_name} ({res.kspkg_size_mb} MB · {res.total_tris:,} 面 · {res.collider_chunks} 物理块 · {res.elapsed_sec}s)",
                                )
                            except Exception as exc:
                                with state._jobs_lock:
                                    state._jobs[jid]["done"] += 1
                                    state._jobs[jid]["failed"] += 1
                                state.log_job(jid, f"失败 {src.name}: {exc}")
                        state.finish_job(jid, "done")

                    threading.Thread(target=_run_tracks, daemon=True).start()
                    self._send_json({"job_id": jid})
                    return

                if path == "/api/drop-upload":
                    fname = Path(str(body.get("filename") or "dropped.bin")).name
                    b64 = str(body.get("data_base64") or "")
                    if "," in b64:
                        b64 = b64.split(",", 1)[1]
                    raw = base64.b64decode(b64)
                    drop_dir = Path(tempfile.gettempdir()) / "ac2evo_studio_drops"
                    drop_dir.mkdir(parents=True, exist_ok=True)
                    tmp_p = drop_dir / fname
                    tmp_p.write_bytes(raw)
                    res = install_ready_kspkg_drop([tmp_p], state.env)
                    # Detect whether remaining .zip is an AC1 car or track
                    detected_kind = ""
                    if res["needs_convert"] and tmp_p.suffix.lower() == ".zip":
                        import zipfile as _zf
                        with _zf.ZipFile(tmp_p, "r") as zf:
                            names = [n.lower() for n in zf.namelist()]
                            if any("ui_track.json" in n or "models.ini" in n or "surfaces.ini" in n for n in names):
                                detected_kind = "track"
                            else:
                                detected_kind = "car"
                    res["detected_kind"] = detected_kind
                    res["saved_path"] = str(tmp_p)
                    self._send_json(res)
                    return

                if path == "/api/pick-dialog":
                    mode = str(body.get("mode") or "folder")
                    selected = _native_pick_dialog(mode)
                    self._send_json({"path": selected or ""})
                    return

                if path == "/api/actions/open-mods":
                    state.env.mods_dir.mkdir(parents=True, exist_ok=True)
                    os.startfile(str(state.env.mods_dir))
                    self._send_json({"ok": True})
                    return

                if path == "/api/actions/open-sdk":
                    launch_sdk_editor(state.env)
                    self._send_json({"ok": True})
                    return

                if path == "/api/actions/launch-evo":
                    if state.env.evo_game_exe and state.env.evo_game_exe.is_file():
                        subprocess.Popen([str(state.env.evo_game_exe)], cwd=str(state.env.evo_dir))
                        self._send_json({"ok": True})
                    else:
                        self._send_json({"error": "未找到 AssettoCorsaEVO.exe"}, status=404)
                    return

                self.send_error(HTTPStatus.NOT_FOUND)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)

    return StudioHandler


def _native_pick_dialog(mode: str) -> Optional[str]:
    """Open native Windows folder or ZIP picker cleanly via an isolated hidden Tk root."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            if mode == "zip":
                p = filedialog.askopenfilename(
                    title="选择 AC1 模组或赛道 .zip 压缩包",
                    filetypes=[("ZIP / KSPKG", "*.zip *.kspkg"), ("All Files", "*.*")],
                )
            else:
                p = filedialog.askdirectory(title="选择 AC1 车辆或赛道目录")
            return p or None
        finally:
            root.destroy()
    except Exception:
        return None


def _find_app_browser() -> Optional[Path]:
    """Locate Microsoft Edge or Google Chrome on Windows for clean frameless --app desktop mode."""
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def launch_studio(
    initial_sources: Optional[List[Path]] = None,
    port: int = 0,
    open_window: bool = True,
) -> int:
    """Start ac2evo Studio backend and open the native frameless desktop workbench window."""
    static_dir = _ui_static_dir()
    state = StudioState(initial_sources=initial_sources)
    server = ThreadingHTTPServer(("127.0.0.1", port), _make_handler(state, static_dir))
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"

    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    if not open_window:
        print(f"ac2evo Studio running at {url}", flush=True)
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            server.shutdown()
            return 0

    browser_exe = _find_app_browser()
    tmp_root = Path(tempfile.gettempdir())
    # Prune stale per-run profile directories from previous runs (best-effort)
    for stale in tmp_root.glob("ac2evo_studio_run_*"):
        try:
            if stale.is_dir() and (time.time() - stale.stat().st_mtime) > 3600:
                shutil.rmtree(stale, ignore_errors=True)
        except Exception:
            pass

    profile_dir = tmp_root / f"ac2evo_studio_run_{os.getpid()}_{actual_port}"
    profile_dir.mkdir(parents=True, exist_ok=True)
    launched_at = time.monotonic()

    if browser_exe is not None:
        proc = subprocess.Popen(
            [
                str(browser_exe),
                f"--app={url}",
                "--new-window",
                "--window-size=1420,890",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-mode",
                "--disable-features=msEdgeSidebarV2,msEdgeStartupBoost",
            ]
        )
        try:
            # Never tear down the local HTTP server solely because the Edge stub PID exited early
            # (Edge can hand off to a worker process); require either window closure + heartbeat timeout
            # or an explicit /api/bye beacon without a reload.
            while True:
                time.sleep(0.4)
                now = time.monotonic()
                proc_alive = proc.poll() is None

                if state.bye_at is not None:
                    # Wait 2.5s after pagehide in case the user hit F5 / Refresh
                    if (now - state.bye_at) >= 2.5 and state.last_heartbeat <= state.bye_at:
                        break
                    continue

                if proc_alive:
                    continue

                # Browser stub exited: keep server alive while client is still heartbeating,
                # or during a 20s startup grace period for slow cold launches.
                if not state.has_client_connected:
                    if (now - launched_at) >= 20.0:
                        break
                else:
                    if (now - state.last_heartbeat) >= 10.0:
                        break
        except KeyboardInterrupt:
            try:
                proc.terminate()
            except Exception:
                pass
        finally:
            server.shutdown()
            shutil.rmtree(profile_dir, ignore_errors=True)
        return 0

    # Fallback: open in default browser and keep alive while tab pings
    webbrowser.open(url)
    try:
        while True:
            time.sleep(1.0)
            now = time.monotonic()
            if state.bye_at is not None and (now - state.bye_at) >= 2.5 and state.last_heartbeat <= state.bye_at:
                break
            if state.has_client_connected and (now - state.last_heartbeat) >= 30.0:
                break
            if not state.has_client_connected and (now - launched_at) >= 60.0:
                break
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        shutil.rmtree(profile_dir, ignore_errors=True)
    return 0
