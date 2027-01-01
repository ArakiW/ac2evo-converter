"""ac2evo Studio — 100% Pure Native Qt 6 Desktop Workbench (Zero Browser / Zero Edge / Zero WebView2).

Six integrated Pit-Wall Telemetry stations:
  1. 车辆转换 (AC1 Car -> AC EVO 0.10.0 Converter)
  2. 赛道转换 (AC1 Track -> AC EVO Track + Non-Destructive Registry)
  3. Mod 车库 (Installed Mod Library + Native Drag-and-Drop)
  4. 3D 展厅 (Real-Time Hardware OpenGL 3.3 Core PBR Showroom)
  5. 动力工坊 (Live Dual-Trace Dyno, Tuning, Tyre/Audio Swap & Variant Cloning)
  6. 涂装材质 (PBR Material Editor & Custom Livery Replacement)
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QIcon, QPixmap, QSurfaceFormat
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .ac1_reader import EncryptedModError
from .car_assembler import ConvertOptions, convert_ac1_car_to_evo
from .i18n import get_lang, set_lang, tr
from .qt_showroom import CarShowroomGLWidget
from .qt_widgets import (
    AMBER,
    BG_WELL,
    CYAN,
    GREEN,
    INK_DIM,
    INK_MUTED,
    PITWALL_QSS,
    RED,
    DynoPlotWidget,
    PbrSphereWidget,
    TrackMapWidget,
    make_station_icon,
)
from .sdk_bridge import AceEnvironment, OfficialAssetCatalog, detect_environment, launch_ace_game, launch_sdk_editor
from .showroom import ShowroomCache, ShowroomScene, build_ac1_car_showroom, build_evo_car_showroom
from .track_converter import (
    TrackConvertOptions,
    convert_ac1_track_to_evo,
    disable_track_registry_hook,
    is_track_registry_hook_active,
    list_ac1_tracks,
    read_ac1_ai_spline,
    sync_track_registry_kspkg,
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


# ---------------------------------------------------------------------------
# Generic Background Worker Thread (Keeps UI 100% Responsive)
# ---------------------------------------------------------------------------

class _TaskWorker(QThread):
    finished_ok = Signal(object)
    failed = Signal(str)
    progress = Signal(int, str)

    def __init__(self, fn: Callable, *args, pass_progress: bool = False, **kwargs) -> None:
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self._pass_progress = pass_progress

    def run(self) -> None:
        try:
            if self._pass_progress:
                res = self._fn(*self._args, progress_cb=lambda p, m: self.progress.emit(int(p), str(m)), **self._kwargs)
            else:
                res = self._fn(*self._args, **self._kwargs)
            self.finished_ok.emit(res)
        except Exception as exc:
            self.failed.emit(str(exc))


class _ThumbBatchWorker(QThread):
    thumb_ready = Signal(str, bytes)

    def __init__(self, mod_ids: List[str], env: AceEnvironment) -> None:
        super().__init__()
        self._ids = mod_ids
        self._env = env
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        for mid in self._ids:
            if self._cancelled:
                return
            try:
                raw = extract_mod_thumbnail_png(mid, self._env)
                if raw and not self._cancelled:
                    self.thumb_ready.emit(mid, raw)
            except Exception:
                continue


def _is_ace_running() -> bool:
    try:
        cp = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq AssettoCorsaEVO.exe", "/NH"],
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="replace",
            timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "AssettoCorsaEVO.exe" in (cp.stdout or "")
    except Exception:
        return False


def _scan_ac1_cars_fast(env: AceEnvironment) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    cdir = env.ac1_cars_dir
    if not (cdir and cdir.is_dir()):
        return out
    for sub in sorted(cdir.iterdir(), key=lambda p: p.name.lower()):
        if not sub.is_dir() or not any(sub.glob("*.kn5")):
            continue
        name = sub.name
        brand = ""
        ui_p = sub / "ui" / "ui_car.json"
        if ui_p.is_file():
            try:
                txt = ui_p.read_text(encoding="utf-8-sig", errors="replace")
                obj = json.loads(re.sub(r",\s*([}\]])", r"\1", txt))
                if isinstance(obj, dict):
                    name = str(obj.get("name") or name).strip()
                    brand = str(obj.get("brand") or "").strip()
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
                "skins": skins,
                "has_native_sfx": has_sfx,
            }
        )
    return out


def _rgb_to_hex(rgb: List[float]) -> str:
    r = max(0, min(255, int(round(rgb[0] * 255))))
    g = max(0, min(255, int(round(rgb[1] * 255))))
    b = max(0, min(255, int(round(rgb[2] * 255))))
    return f"#{r:02X}{g:02X}{b:02X}"


def _hex_to_rgba(hx: str) -> List[float]:
    s = hx.strip().lstrip("#")
    if len(s) != 6:
        return [0.85, 0.85, 0.85, 1.0]
    try:
        return [int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0, 1.0]
    except ValueError:
        return [0.85, 0.85, 0.85, 1.0]


def _make_panel(role: str = "panel") -> QFrame:
    f = QFrame()
    f.setProperty("role", role)
    return f


def _make_label(text: str, role: str = "") -> QLabel:
    lbl = QLabel(text)
    if role:
        lbl.setProperty("role", role)
    return lbl


# ---------------------------------------------------------------------------
# Clone Variant Modal Dialog
# ---------------------------------------------------------------------------

class _CloneVariantDialog(QDialog):
    def __init__(self, src_id: str, src_name: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("克隆独立车辆变体", "Clone Independent Car Variant"))
        self.setFixedWidth(430)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.addWidget(
            _make_label(
                tr(
                    "将基于当前车辆创建独立 .kspkg，可在游戏内与原厂版本并存。",
                    "Creates a separate .kspkg from this car. Both versions appear in game.",
                ),
                "muted",
            )
        )

        form = QFormLayout()
        form.setSpacing(8)
        self.in_id = QLineEdit(f"{src_id}_tuned")
        self.in_name = QLineEdit(f"{src_name} Tuned")
        form.addRow(tr("新变体 ID (小写/数字/下划线):", "New variant ID (a-z, 0-9, _):"), self.in_id)
        form.addRow(tr("游戏内显示名称:", "In-game display name:"), self.in_name)
        lay.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok)
        btns.button(QDialogButtonBox.StandardButton.Ok).setText(tr("创建变体", "Create Variant"))
        btns.button(QDialogButtonBox.StandardButton.Ok).setProperty("role", "primary")
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("取消", "Cancel"))
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)


# ---------------------------------------------------------------------------
# Main Native Qt 6 Desktop Application Window
# ---------------------------------------------------------------------------

class Ac2EvoStudioWindow(QMainWindow):
    def __init__(self, initial_sources: Optional[List[Path]] = None) -> None:
        super().__init__()
        self._i18n_updaters: List[Callable[[], None]] = []
        self._bind_tr(
            lambda: self.setWindowTitle(
                tr(
                    f"ac2evo Studio v{__version__} — Assetto Corsa EVO 原生转换与调校工程台",
                    f"ac2evo Studio v{__version__} — Assetto Corsa EVO Native Conversion & Tuning Workbench",
                )
            )
        )
        self.resize(1420, 890)
        self.setMinimumSize(1250, 700)
        self.setAcceptDrops(True)

        ico_p = Path(__file__).resolve().parent / "assets" / "ac2evo.ico"
        if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
            frozen_ico = Path(getattr(sys, "_MEIPASS")) / "ac2evo" / "assets" / "ac2evo.ico"
            if frozen_ico.is_file():
                ico_p = frozen_ico
        if ico_p.is_file():
            self.setWindowIcon(QIcon(str(ico_p)))

        self.env: AceEnvironment = detect_environment()
        self.catalog: Optional[OfficialAssetCatalog] = None
        self.showroom_cache = ShowroomCache(max_scenes=4)

        self.ac1_cars: List[Dict[str, Any]] = []
        self.external_cars: List[Dict[str, Any]] = []
        self.ac1_tracks: List[Dict[str, Any]] = []
        self.external_tracks: List[Dict[str, Any]] = []
        self.installed_mods: List[Dict[str, Any]] = []
        self._thumb_pixmaps: Dict[str, QPixmap] = {}
        self._thumb_labels: Dict[str, QLabel] = {}
        self._workers: List[QThread] = []
        self._thumb_worker: Optional[_ThumbBatchWorker] = None

        self._lib_filter = "all"
        self._sr_source = "evo"
        self._sr_active_source: Optional[str] = None
        self._sr_active_id: Optional[str] = None
        self._sr_manifest: Optional[Dict[str, Any]] = None
        self._sr_mat_buttons: List[QPushButton] = []

        self._tune_mod_id: Optional[str] = None
        self._tune_data: Optional[Dict[str, Any]] = None
        self._liv_mod_id: Optional[str] = None
        self._liv_data: Optional[Dict[str, Any]] = None
        self._liv_mat_path: Optional[str] = None
        self._liv_pending_bytes: Optional[bytes] = None
        self._liv_pending_name: str = ""

        self._build_shell()
        self._refresh_env_probes()

        if initial_sources:
            for p in initial_sources:
                if Path(p).exists():
                    self._ingest_dropped_path(Path(p))

        # Kick off non-blocking background library scans right after window shows
        QTimer.singleShot(60, self._bootstrap_async)

    def _bind_tr(self, fn: Callable[[], None]) -> None:
        fn()
        self._i18n_updaters.append(fn)

    def _tr_label(self, zh: str, en: str, role: str = "") -> QLabel:
        lbl = _make_label("", role)
        self._bind_tr(lambda l=lbl, z=zh, e=en: l.setText(tr(z, e)))
        return lbl

    def _tr_btn(self, zh: str, en: str, role: str = "") -> QPushButton:
        btn = QPushButton("")
        if role:
            btn.setProperty("role", role)
        self._bind_tr(lambda b=btn, z=zh, e=en: b.setText(tr(z, e)))
        return btn

    def _tr_check(self, zh: str, en: str) -> QCheckBox:
        chk = QCheckBox("")
        self._bind_tr(lambda c=chk, z=zh, e=en: c.setText(tr(z, e)))
        return chk

    def _tr_form_row(self, form: QFormLayout, zh: str, en: str, field_widget: QWidget) -> None:
        lbl = self._tr_label(zh, en)
        form.addRow(lbl, field_widget)

    def _toggle_language(self) -> None:
        next_lang = "en" if get_lang() == "zh" else "zh"
        set_lang(next_lang, persist=True)
        for fn in self._i18n_updaters:
            try:
                fn()
            except RuntimeError:
                pass
        self._update_rail_labels()
        if self.opt_car_audio.count() >= 2:
            self.opt_car_audio.setItemText(0, tr("AC1 原生声浪（推荐）", "Native AC1 sound (recommended)"))
            self.opt_car_audio.setItemText(1, tr("81 套官方声浪自动匹配", "Auto-match from 81 official sound banks"))
        self._populate_catalog_combos()
        self._render_ac1_car_list()
        self._render_ac1_track_list()
        self._render_mod_grid()
        self._render_sr_list()
        self._render_tune_car_list()
        self._render_liv_car_list()
        self._refresh_track_hook_badge()
        if self._sr_manifest:
            self._update_sr_header_from_manifest(self._sr_manifest)
        else:
            self.lbl_sr_title.setText(
                tr("请选择左侧车辆加载实时 OpenGL 3.3 3D 展厅", "Select a car on the left to load the 3D showroom")
            )
            self.lbl_sr_telemetry.setText(
                tr(
                    "左键拖拽旋转 · 右键平移 · 滚轮缩放 · 双击重置机位",
                    "LMB: orbit · RMB: pan · Wheel: zoom · Double-click: reset",
                )
            )
        if self._tune_data:
            self._update_tune_header_from_data(self._tune_data)
        else:
            self.lbl_tune_title.setText(tr("请选择一辆已安装车辆", "Select an installed car"))
            self.lbl_tune_sub.setText(
                tr("点击左侧车辆加载实时马力机曲线与完整底盘物理参数", "Pick a car to load its dyno curve and physics")
            )
        if self._liv_data:
            self.lbl_liv_sub.setText(
                tr(
                    f"共 {len(self._liv_data['materials'])} 个 AC EVO 官方 PBR 材质",
                    f"{len(self._liv_data['materials'])} official AC EVO PBR materials",
                )
            )
        self.dyno_plot.update()
        self.track_map_widget.update()
        self._set_status(
            tr(
                f"已切换为中文 · AC1 车辆 {len(self.ac1_cars)} · AC1 赛道 {len(self.ac1_tracks)} · 已装 Mod {len(self.installed_mods)}",
                f"Switched to English · AC1 cars {len(self.ac1_cars)} · AC1 tracks {len(self.ac1_tracks)} · Installed mods {len(self.installed_mods)}",
            )
        )

    def _update_rail_labels(self) -> None:
        c_n = f"  ({len(self.ac1_cars)})" if self.ac1_cars else ""
        t_n = f"  ({len(self.ac1_tracks)})" if self.ac1_tracks else ""
        m_n = f"  ({len(self.installed_mods)})" if self.installed_mods else ""
        self.rail_btns["cars"].setText(f"  {tr('车辆转换', 'Car Converter')}{c_n}")
        self.rail_btns["tracks"].setText(f"  {tr('赛道转换', 'Track Converter')}{t_n}")
        self.rail_btns["library"].setText(f"  {tr('Mod 车库', 'Mod Library')}{m_n}")
        self.rail_btns["showroom"].setText(f"  {tr('3D 展厅', '3D Showroom')}")
        self.rail_btns["tuning"].setText(f"  {tr('动力工坊', 'Dyno && Tuning')}")
        self.rail_btns["livery"].setText(f"  {tr('涂装材质', 'Livery && PBR')}")

    def _track_worker(self, w: QThread) -> None:
        self._workers.append(w)
        w.finished.connect(lambda: self._workers.remove(w) if w in self._workers else None)
        w.start()

    # ======================================================================
    # Shell: Top Telemetry Bar + Left 6-Station Rail + Stacked Workbench
    # ======================================================================

    def _build_shell(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        vbox = QVBoxLayout(root)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)

        # Top Bar
        topbar = QFrame()
        topbar.setObjectName("TopBar")
        topbar.setFixedHeight(46)
        tlay = QHBoxLayout(topbar)
        tlay.setContentsMargins(14, 0, 14, 0)
        tlay.setSpacing(10)

        brand_ico = QLabel()
        brand_ico.setPixmap(make_station_icon("brand", AMBER, 22).pixmap(22, 22))
        brand_ico.setStyleSheet("background: transparent;")
        tlay.addWidget(brand_ico)

        brand_name = QLabel("ac2evo Studio")
        brand_name.setObjectName("BrandName")
        tlay.addWidget(brand_name)

        ver_tag = QLabel(f"v{__version__}")
        ver_tag.setObjectName("VersionTag")
        tlay.addWidget(ver_tag)

        tlay.addStretch(1)

        # Environment Probes
        self.lbl_probe_ac1 = _make_label("● AC1", "probe")
        self.lbl_probe_evo = _make_label("● AC EVO", "probe")
        self.lbl_probe_sdk = _make_label("● SDK", "probe")
        self.lbl_probe_mods = _make_label("● MODS --", "probe")
        self.lbl_probe_running = self._tr_label("AC EVO 运行中", "AC EVO running", "warnBadge")
        self.lbl_probe_running.setVisible(False)
        for w in (self.lbl_probe_ac1, self.lbl_probe_evo, self.lbl_probe_sdk, self.lbl_probe_mods, self.lbl_probe_running):
            tlay.addWidget(w)

        tlay.addStretch(1)

        self.btn_lang = QPushButton("")
        self._bind_tr(lambda: self.btn_lang.setText("EN" if get_lang() == "zh" else "中文"))
        self.btn_lang.setToolTip("Switch language / 切换中英文界面")
        self.btn_lang.setFixedWidth(54)
        self.btn_lang.clicked.connect(self._toggle_language)

        btn_mods_dir = self._tr_btn("mods 目录", "Mods Folder")
        btn_mods_dir.clicked.connect(self._open_mods_dir)
        btn_sdk = self._tr_btn("官方 SDK", "Official SDK")
        btn_sdk.clicked.connect(self._open_sdk)
        btn_evo = self._tr_btn("▶ 启动 AC EVO", "▶ Launch AC EVO", "outlineAmber")
        btn_evo.clicked.connect(self._launch_evo)
        tlay.addWidget(self.btn_lang)
        tlay.addWidget(btn_mods_dir)
        tlay.addWidget(btn_sdk)
        tlay.addWidget(btn_evo)
        vbox.addWidget(topbar)

        # Body Split: Rail + Stack
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        rail = QFrame()
        rail.setObjectName("StationRail")
        rail.setFixedWidth(208)
        rlay = QVBoxLayout(rail)
        rlay.setContentsMargins(8, 10, 8, 10)
        rlay.setSpacing(4)

        self.rail_btns: Dict[str, QPushButton] = {}
        stations = [
            ("cars", "cars"),
            ("tracks", "tracks"),
            ("library", "library"),
            ("showroom", "showroom"),
            ("tuning", "tuning"),
            ("livery", "livery"),
        ]
        for key, icon_k in stations:
            b = QPushButton("")
            b.setProperty("role", "railBtn")
            b.setCheckable(True)
            b.setIcon(make_station_icon(icon_k, INK_MUTED, 17))
            b.setIconSize(QSize(17, 17))
            b.clicked.connect(lambda _chk=False, k=key: self.switch_station(k))
            rlay.addWidget(b)
            self.rail_btns[key] = b
        self._update_rail_labels()

        rlay.addStretch(1)

        # Job Progress Footer Box
        self.job_box = _make_panel("well")
        self.job_box.setVisible(False)
        jlay = QVBoxLayout(self.job_box)
        jlay.setContentsMargins(8, 7, 8, 7)
        jlay.setSpacing(4)
        self.lbl_job_title = self._tr_label("任务进行中...", "Task in progress...", "muted")
        self.lbl_job_title.setWordWrap(True)
        self.job_bar = QProgressBar()
        self.job_bar.setRange(0, 100)
        jlay.addWidget(self.lbl_job_title)
        jlay.addWidget(self.job_bar)
        rlay.addWidget(self.job_box)

        drop_cue = QFrame()
        drop_cue.setObjectName("RailDropCue")
        dclay = QVBoxLayout(drop_cue)
        dclay.setContentsMargins(8, 8, 8, 8)
        lbl_dc = self._tr_label("支持直接拖入窗口\n.kspkg / .zip / 目录", "Drag & drop here:\n.kspkg / .zip / folder", "monoDim")
        lbl_dc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dclay.addWidget(lbl_dc)
        rlay.addWidget(drop_cue)

        lbl_disc = self._tr_label("非完美，仅供参考与方便移植", "Not perfect: for reference\nand easier porting", "monoDim")
        lbl_disc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        rlay.addWidget(lbl_disc)

        body.addWidget(rail)

        # 6-Station Stack
        self.stack = QStackedWidget()
        self.page_map: Dict[str, int] = {}
        self._build_view_cars()
        self._build_view_tracks()
        self._build_view_library()
        self._build_view_showroom()
        self._build_view_tuning()
        self._build_view_livery()
        body.addWidget(self.stack, 1)

        vbox.addLayout(body, 1)

        # Quiet Status Bar at bottom
        self.status_bar_lbl = self._tr_label(
            "就绪 — 纯原生 Qt 6 + OpenGL 3.3 引擎（无浏览器依赖）",
            "Ready — pure native Qt 6 + OpenGL 3.3 engine (no browser required)",
            "monoDim",
        )
        self.status_bar_lbl.setContentsMargins(12, 3, 12, 3)
        self.status_bar_lbl.setStyleSheet(f"background-color: {BG_WELL}; border-top: 1px solid #2A323D;")
        vbox.addWidget(self.status_bar_lbl)

        self.switch_station("cars")

    def _set_status(self, msg: str) -> None:
        self.status_bar_lbl.setText(msg)

    def _refresh_env_probes(self) -> None:
        def _style(lbl: QLabel, text: str, ok: bool) -> None:
            dot = f"<span style='color:{GREEN if ok else RED};'>●</span>"
            lbl.setText(f"{dot} {text}")

        _style(self.lbl_probe_ac1, "AC1", bool(self.env.ac1_cars_dir))
        _style(self.lbl_probe_evo, "AC EVO", bool(self.env.evo_game_exe))
        _style(self.lbl_probe_sdk, "SDK", bool(self.env.sdk_editor_exe))
        _style(self.lbl_probe_mods, f"MODS {len(self.installed_mods)}", self.env.mods_dir.is_dir())
        self.lbl_probe_running.setVisible(_is_ace_running())

    def switch_station(self, key: str) -> None:
        if key not in self.page_map:
            return
        for k, b in self.rail_btns.items():
            active = k == key
            b.setChecked(active)
            b.setIcon(make_station_icon(k, AMBER if active else INK_MUTED, 17))
        self.stack.setCurrentIndex(self.page_map[key])

        if key == "showroom":
            self.gl_showroom.start_rendering()
            self._render_sr_list()
            if not self._sr_active_id:
                first_car = next((m for m in self.installed_mods if m["kind"] == "car" and m["enabled"]), None)
                if first_car:
                    self.open_in_showroom("evo", first_car["id"])
                elif self.ac1_cars:
                    self.open_in_showroom("ac1", self.ac1_cars[0]["id"])
        else:
            self.gl_showroom.stop_rendering()

        if key == "library":
            self._render_mod_grid()
        elif key == "tuning":
            self._render_tune_car_list()
            if not self._tune_mod_id:
                fc = next((m for m in self.installed_mods if m["kind"] == "car" and m["enabled"]), None)
                if fc:
                    self._load_car_for_tuning(fc["id"])
        elif key == "livery":
            self._render_liv_car_list()
            if not self._liv_mod_id:
                fc = next((m for m in self.installed_mods if m["kind"] == "car" and m["enabled"]), None)
                if fc:
                    self._load_car_for_livery(fc["id"])

    def _bootstrap_async(self) -> None:
        self._set_status(
            tr(
                "正在扫描本地 AC1 车库、赛道库、已装 Mod 及官方资产目录...",
                "Scanning local AC1 cars, tracks, installed mods, and the official asset catalog...",
            )
        )

        def _load_all() -> Dict[str, Any]:
            cat = OfficialAssetCatalog(self.env)
            cars = _scan_ac1_cars_fast(self.env)
            tracks = []
            for t in list_ac1_tracks(self.env.ac1_dir):
                tracks.append(
                    {
                        "id": t.track_id,
                        "path": str(t.root_dir),
                        "name": t.display_name,
                        "country": t.country,
                        "length_m": t.length_m,
                        "pitboxes": t.pitboxes,
                        "layouts": [{"id": ly.layout_id, "name": ly.display_name} for ly in t.layouts],
                    }
                )
            mods = scan_installed_mods(self.env)
            return {"catalog": cat, "cars": cars, "tracks": tracks, "mods": mods}

        w = _TaskWorker(_load_all)
        w.finished_ok.connect(self._on_bootstrap_done)
        w.failed.connect(lambda err: self._set_status(tr(f"初始化扫描警告: {err}", f"Startup scan warning: {err}")))
        self._track_worker(w)

    def _on_bootstrap_done(self, data: Dict[str, Any]) -> None:
        self.catalog = data["catalog"]
        self.ac1_cars = data["cars"]
        self.ac1_tracks = data["tracks"]
        self.installed_mods = data["mods"]

        self._update_rail_labels()
        self._refresh_env_probes()
        self._populate_catalog_combos()
        self._refresh_track_hook_badge()

        self._render_ac1_car_list()
        self._render_ac1_track_list()
        self._render_mod_grid()
        self._render_sr_list()
        self._render_tune_car_list()
        self._render_liv_car_list()
        self._start_thumb_loader()
        self._set_status(
            tr(
                f"就绪 · AC1 车辆 {len(self.ac1_cars)} · AC1 赛道 {len(self.ac1_tracks)} · 已装 Mod {len(self.installed_mods)}",
                f"Ready · AC1 cars {len(self.ac1_cars)} · AC1 tracks {len(self.ac1_tracks)} · Installed mods {len(self.installed_mods)}",
            )
        )

    def _populate_catalog_combos(self) -> None:
        if self.catalog is None:
            return
        cur_car_aud = self.opt_car_audio.currentData()
        cur_swap_aud = self.in_audio_swap.currentData()
        cur_tf = self.in_tyre_front.currentData()
        cur_tr = self.in_tyre_rear.currentData()

        self.opt_car_audio.clear()
        self.opt_car_audio.addItem(tr("AC1 原生声浪（推荐）", "Native AC1 sound (recommended)"), "native")
        self.opt_car_audio.addItem(tr("81 套官方声浪自动匹配", "Auto-match from 81 official sound banks"), "official")
        self.in_audio_swap.clear()
        self.in_audio_swap.addItem(tr("保持当前声浪不变", "Keep current sound"), "")
        for ap in sorted(self.catalog.audio_presets, key=lambda x: x.car_id.lower()):
            lbl = ap.label or ap.car_id
            self.opt_car_audio.addItem(f"{tr('指定官方', 'Official')}: {lbl}", f"override:{ap.car_id}")
            self.in_audio_swap.addItem(lbl, ap.car_id)

        self.in_tyre_front.clear()
        self.in_tyre_rear.clear()
        self.in_tyre_front.addItem(tr("保持当前前轮配方", "Keep current front tyre"), "")
        self.in_tyre_rear.addItem(tr("保持当前后轮配方", "Keep current rear tyre"), "")
        for t in self.catalog.tyres:
            label = f"[{t.category}] {Path(t.tyre_path).stem} ({int(t.width_mm)}mm / {int(t.rim_in)}\")"
            self.in_tyre_front.addItem(label, t.tyre_path)
            self.in_tyre_rear.addItem(label, t.tyre_path)

        for combo, prev in (
            (self.opt_car_audio, cur_car_aud),
            (self.in_audio_swap, cur_swap_aud),
            (self.in_tyre_front, cur_tf),
            (self.in_tyre_rear, cur_tr),
        ):
            if prev is not None:
                idx = combo.findData(prev)
                if idx >= 0:
                    combo.setCurrentIndex(idx)

    # ======================================================================
    # STATION 1: AC1 CAR CONVERTER
    # ======================================================================

    def _build_view_cars(self) -> None:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # Left asset list column
        col = _make_panel("assetCol")
        col.setFixedWidth(316)
        clay = QVBoxLayout(col)
        clay.setContentsMargins(10, 10, 10, 10)
        clay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.addWidget(self._tr_label("AC1 本地车库", "AC1 Car Library", "h2"))
        hdr.addStretch(1)
        b_dir = self._tr_btn("选目录", "Folder...")
        b_dir.clicked.connect(self._pick_car_folder)
        b_zip = self._tr_btn("选 ZIP", "ZIP...")
        b_zip.clicked.connect(self._pick_car_zip)
        hdr.addWidget(b_dir)
        hdr.addWidget(b_zip)
        clay.addLayout(hdr)

        self.car_search = QLineEdit()
        self._bind_tr(lambda: self.car_search.setPlaceholderText(tr("筛选车名 / 品牌 / ID...", "Filter by name / brand / ID...")))
        self.car_search.textChanged.connect(self._render_ac1_car_list)
        clay.addWidget(self.car_search)

        self.car_list = QListWidget()
        self.car_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.car_list.itemSelectionChanged.connect(self._on_car_sel_changed)
        clay.addWidget(self.car_list, 1)

        ftr = QHBoxLayout()
        self.lbl_car_sel = _make_label(tr("已选 0 辆", "0 selected"), "monoDim")
        ftr.addWidget(self.lbl_car_sel)
        ftr.addStretch(1)
        b_all = self._tr_btn("全选", "Select All")
        b_all.clicked.connect(self.car_list.selectAll)
        b_clr = self._tr_btn("清空", "Clear")
        b_clr.clicked.connect(self.car_list.clearSelection)
        ftr.addWidget(b_all)
        ftr.addWidget(b_clr)
        clay.addLayout(ftr)
        lay.addWidget(col)

        # Right engineering bench
        bench = QVBoxLayout()
        bench.setContentsMargins(14, 14, 14, 14)
        bench.setSpacing(12)

        top_split = QHBoxLayout()
        top_split.setSpacing(12)

        # Preview card
        prev_card = _make_panel("panel")
        play = QVBoxLayout(prev_card)
        play.setContentsMargins(10, 10, 10, 10)
        play.setSpacing(8)
        self.lbl_car_preview = QLabel("")
        self.lbl_car_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_car_preview.setMinimumHeight(210)
        self.lbl_car_preview.setStyleSheet(f"background-color:{BG_WELL}; border:1px solid #2A323D; color:{INK_DIM};")
        play.addWidget(self.lbl_car_preview, 1)

        pmeta = QHBoxLayout()
        self.lbl_car_name = _make_label("", "h3")
        self.lbl_car_tags = _make_label("", "monoDim")
        self.btn_car_preview_3d = self._tr_btn("3D 展厅预览", "Preview in 3D")
        self.btn_car_preview_3d.setEnabled(False)
        self.btn_car_preview_3d.clicked.connect(self._preview_selected_ac1_car_3d)
        pmeta.addWidget(self.lbl_car_name)
        pmeta.addWidget(self.lbl_car_tags)
        pmeta.addStretch(1)
        pmeta.addWidget(self.btn_car_preview_3d)
        play.addLayout(pmeta)
        top_split.addWidget(prev_card, 11)

        # Options card
        opt_card = _make_panel("panel")
        olay = QVBoxLayout(opt_card)
        olay.setContentsMargins(12, 12, 12, 12)
        olay.setSpacing(9)
        olay.addWidget(self._tr_label("转换配置", "Conversion Settings", "h3"))

        form = QFormLayout()
        form.setSpacing(8)
        self.opt_car_skin = QComboBox()
        self.opt_car_skin.addItem(tr("自动默认涂装", "Default skin (auto)"), "")
        self.opt_car_skin.currentIndexChanged.connect(self._reload_car_preview_img)
        self.opt_car_audio = QComboBox()
        self.opt_car_audio.addItem(tr("AC1 原生声浪（推荐）", "Native AC1 sound (recommended)"), "native")
        self.opt_car_audio.addItem(tr("81 套官方声浪自动匹配", "Auto-match from 81 official sound banks"), "official")
        self.opt_car_tex = QComboBox()
        self.opt_car_tex.addItem("", 512)
        self.opt_car_tex.addItem("", 1024)
        self.opt_car_tex.addItem("", 2048)
        self.opt_car_tex.setCurrentIndex(1)
        self._bind_tr(
            lambda: (
                self.opt_car_tex.setItemText(0, tr("512 px（极速 / 小包体）", "512 px (fastest / small package)")),
                self.opt_car_tex.setItemText(1, tr("1024 px（推荐平衡）", "1024 px (recommended balance)")),
                self.opt_car_tex.setItemText(2, tr("2048 px（高清晰度）", "2048 px (high detail)")),
            )
        )
        self.opt_car_tyre = QComboBox()
        self.opt_car_tyre.addItem("", "auto")
        self.opt_car_tyre.addItem("", "ac1")
        self.opt_car_tyre.addItem("", "evo")
        self._bind_tr(
            lambda: (
                self.opt_car_tyre.setItemText(0, tr("自动 3D 轮毂贴合（推荐）", "Auto 3D rim fit (recommended)")),
                self.opt_car_tyre.setItemText(1, tr("保留 AC1 原厂一体轮组", "Keep original AC1 wheel assembly")),
                self.opt_car_tyre.setItemText(2, tr("强制替换官方 EVO 轮胎", "Force official EVO tyres")),
            )
        )
        self._tr_form_row(form, "涂装 (Skin):", "Skin:", self.opt_car_skin)
        self._tr_form_row(form, "引擎声浪模式:", "Engine sound:", self.opt_car_audio)
        self._tr_form_row(form, "贴图分辨率上限:", "Max texture size:", self.opt_car_tex)
        self._tr_form_row(form, "轮胎贴合模式:", "Tyre fit mode:", self.opt_car_tyre)
        olay.addLayout(form)

        self.chk_car_ws = self._tr_check(
            "同步导出官方 SDK 可编辑工程目录 (ACE-Modder\\mods)",
            "Also export editable SDK project (ACE-Modder\\mods)",
        )
        olay.addWidget(self.chk_car_ws)
        olay.addStretch(1)

        self.btn_convert_cars = self._tr_btn("一键转换并安装到 Assetto Corsa EVO", "Convert && Install to Assetto Corsa EVO", "primary")
        self.btn_convert_cars.setEnabled(False)
        self.btn_convert_cars.clicked.connect(self._run_convert_cars)
        olay.addWidget(self.btn_convert_cars)
        top_split.addWidget(opt_card, 10)
        bench.addLayout(top_split, 11)

        # Log console
        log_card = _make_panel("panel")
        llay = QVBoxLayout(log_card)
        llay.setContentsMargins(10, 8, 10, 10)
        llay.setSpacing(6)
        lh = QHBoxLayout()
        lh.addWidget(self._tr_label("转换管线输出", "Conversion Pipeline Output", "h3"))
        lh.addStretch(1)
        self.lbl_car_job_state = self._tr_label("就绪", "Ready", "monoDim")
        lh.addWidget(self.lbl_car_job_state)
        llay.addLayout(lh)
        self.car_log = QPlainTextEdit()
        self.car_log.setReadOnly(True)
        self.car_log.setStyleSheet('font-family: "Cascadia Mono", "Consolas", monospace; font-size: 11.5px;')
        self.car_log.setPlainText(
            tr(
                "就绪。支持多选 AC1 车辆批量转换（原生 FMOD 2.03 声浪 + VehicleLight 车灯 + 轮毂同轴对齐）。",
                "Ready. Select multiple AC1 cars to batch convert (native FMOD 2.03 sound + VehicleLight lighting + coaxial wheel alignment).",
            )
        )
        llay.addWidget(self.car_log, 1)
        bench.addWidget(log_card, 8)

        lay.addLayout(bench, 1)
        self.page_map["cars"] = self.stack.addWidget(page)

    def _render_ac1_car_list(self) -> None:
        q = self.car_search.text().strip().lower()
        self.car_list.blockSignals(True)
        self.car_list.clear()
        for c in self.external_cars + self.ac1_cars:
            if q and q not in c["id"].lower() and q not in c["name"].lower() and q not in c.get("brand", "").lower():
                continue
            sfx = " [SFX]" if c.get("has_native_sfx") else ""
            it = QListWidgetItem(f"{c['name']}\n{c['id']} · {c.get('brand') or 'AC1'}{sfx}")
            it.setData(Qt.ItemDataRole.UserRole, c)
            self.car_list.addItem(it)
        self.car_list.blockSignals(False)
        self._on_car_sel_changed()

    def _on_car_sel_changed(self) -> None:
        items = self.car_list.selectedItems()
        n = len(items)
        self.lbl_car_sel.setText(tr(f"已选 {n} 辆 / 共 {self.car_list.count()} 辆", f"{n} selected / {self.car_list.count()} cars"))
        self.btn_convert_cars.setEnabled(n > 0)
        if n == 0:
            self.lbl_car_name.setText(tr("未选择车辆", "No car selected"))
            self.lbl_car_tags.setText("")
            self.lbl_car_preview.setPixmap(QPixmap())
            self.lbl_car_preview.setText(
                tr(
                    "在左侧选择一辆或多辆 AC1 车辆\n或直接拖放车辆文件夹 / .zip 到窗口",
                    "Select one or more AC1 cars on the left,\nor drop a car folder / .zip onto the window",
                )
            )
            self.btn_car_preview_3d.setEnabled(False)
            self.opt_car_skin.clear()
            self.opt_car_skin.addItem(tr("自动默认涂装", "Default skin (auto)"), "")
            return
        car = items[0].data(Qt.ItemDataRole.UserRole)
        self.lbl_car_name.setText(
            tr(f"已批量选中 {n} 辆（首辆：{car['name']}）", f"{n} cars selected (first: {car['name']})")
            if n > 1
            else car["name"]
        )
        self.lbl_car_tags.setText(
            f"{car.get('brand') or car['id']}{tr(' · AC1 原生声浪', ' · Native AC1 sound') if car.get('has_native_sfx') else ''}"
        )
        self.btn_car_preview_3d.setEnabled(Path(car["path"]).is_dir())
        self.opt_car_skin.blockSignals(True)
        self.opt_car_skin.clear()
        self.opt_car_skin.addItem(tr("自动默认涂装", "Default skin (auto)"), "")
        for sk in car.get("skins", []):
            self.opt_car_skin.addItem(sk, sk)
        self.opt_car_skin.setEnabled(n == 1)
        self.opt_car_skin.blockSignals(False)
        self._reload_car_preview_img()

    def _reload_car_preview_img(self) -> None:
        items = self.car_list.selectedItems()
        if not items:
            return
        car = items[0].data(Qt.ItemDataRole.UserRole)
        cdir = Path(car["path"])
        skin = self.opt_car_skin.currentData() or ""
        img_p: Optional[Path] = None
        if cdir.is_dir():
            sdir = cdir / "skins"
            if skin and (sdir / skin / "preview.jpg").is_file():
                img_p = sdir / skin / "preview.jpg"
            elif sdir.is_dir():
                for p in sorted(sdir.rglob("preview.jpg")):
                    img_p = p
                    break
        if img_p and img_p.is_file():
            pm = QPixmap(str(img_p))
            if not pm.isNull():
                self.lbl_car_preview.setText("")
                self.lbl_car_preview.setPixmap(
                    pm.scaled(460, 230, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                )
                return
        self.lbl_car_preview.setPixmap(QPixmap())
        self.lbl_car_preview.setText(
            tr(
                f"{car['name']}\n（无本地 preview.jpg，可点击右下角「3D 展厅预览」）",
                f"{car['name']}\n(No local preview.jpg. Click Preview in 3D at the bottom right.)",
            )
        )

    def _preview_selected_ac1_car_3d(self) -> None:
        items = self.car_list.selectedItems()
        if not items:
            return
        car = items[0].data(Qt.ItemDataRole.UserRole)
        self.open_in_showroom("ac1", car["path"])

    def _pick_car_folder(self) -> None:
        p = QFileDialog.getExistingDirectory(self, tr("选择 AC1 车辆文件夹", "Select AC1 Car Folder"))
        if p:
            self._add_external_car(Path(p))

    def _pick_car_zip(self) -> None:
        p, _ = QFileDialog.getOpenFileName(
            self,
            tr("选择 AC1 车辆 .zip 包", "Select AC1 Car .zip Archive"),
            "",
            "ZIP Archives (*.zip);;All Files (*.*)",
        )
        if p:
            self._add_external_car(Path(p))

    def _add_external_car(self, p: Path) -> None:
        entry = {"id": p.stem, "path": str(p), "name": p.name, "brand": tr("外部来源", "External"), "skins": [], "has_native_sfx": False}
        self.external_cars.insert(0, entry)
        self._render_ac1_car_list()
        if self.car_list.count() > 0:
            self.car_list.setCurrentRow(0)

    def _run_convert_cars(self) -> None:
        items = self.car_list.selectedItems()
        if not items:
            return
        sources = [Path(it.data(Qt.ItemDataRole.UserRole)["path"]) for it in items]
        aud_val = str(self.opt_car_audio.currentData() or "native")
        audio_mode = "official" if aud_val == "official" or aud_val.startswith("override:") else "native"
        aud_ovr = aud_val[len("override:") :] if aud_val.startswith("override:") else None
        skin = str(self.opt_car_skin.currentData() or "") if len(sources) == 1 else ""
        tex_cap = int(self.opt_car_tex.currentData() or 1024)
        tyre_mode = str(self.opt_car_tyre.currentData() or "auto")
        export_ws = self.chk_car_ws.isChecked()

        self.btn_convert_cars.setEnabled(False)
        self.job_box.setVisible(True)
        self.job_bar.setValue(2)
        self.car_log.clear()
        self.car_log.appendPlainText(tr(f">>> 开始转换 {len(sources)} 辆 AC1 车辆...", f">>> Converting {len(sources)} AC1 car(s)..."))

        def _work(progress_cb) -> Dict[str, Any]:
            cat = self.catalog or OfficialAssetCatalog(self.env)
            logs: List[str] = []
            ok_n = 0
            enc_n = 0
            fail_n = 0
            total = len(sources)
            for idx, src in enumerate(sources):
                def _sub(p: int, m: str, i=idx):
                    pct = int(((i + p / 100.0) / max(1, total)) * 100)
                    progress_cb(pct, f"[{i+1}/{total}] {src.name}: {m}")
                try:
                    res = convert_ac1_car_to_evo(
                        src,
                        options=ConvertOptions(
                            skin_name=skin or None,
                            max_texture_size=tex_cap,
                            audio_mode=audio_mode,
                            audio_override_car_id=aud_ovr,
                            tyre_mesh_mode=tyre_mode,
                            export_sdk_workspace=export_ws,
                            install_to_mods=True,
                        ),
                        env=self.env,
                        catalog=cat,
                        progress_cb=_sub,
                    )
                    self.showroom_cache.invalidate(res.car_id)
                    ok_n += 1
                    logs.append(f"[OK] {res.display_name} -> {res.kspkg_path.name} ({res.kspkg_size_mb} MB, {res.elapsed_sec}s)")
                except EncryptedModError as enc:
                    enc_n += 1
                    logs.append(f"[SKIP encrypted] {src.name}: {enc}")
                except Exception as exc:
                    fail_n += 1
                    logs.append(f"[FAIL] {src.name}: {exc}")
            return {"logs": logs, "ok": ok_n, "enc": enc_n, "fail": fail_n, "total": total}

        w = _TaskWorker(_work, pass_progress=True)
        w.progress.connect(self._on_car_progress)
        w.finished_ok.connect(self._on_cars_converted)
        w.failed.connect(lambda err: (self.car_log.appendPlainText(f"[ERROR] {err}"), self._finish_job_ui()))
        self._track_worker(w)

    def _on_car_progress(self, pct: int, msg: str) -> None:
        self.job_bar.setValue(pct)
        self.lbl_job_title.setText(msg)
        self.lbl_car_job_state.setText(f"{pct}%")
        self.car_log.appendPlainText(msg)

    def _on_cars_converted(self, summary: Dict[str, Any]) -> None:
        for ln in summary.get("logs", []):
            self.car_log.appendPlainText(ln)
        ok_n = summary.get("ok", 0)
        enc_n = summary.get("enc", 0)
        fail_n = summary.get("fail", 0)
        tot = summary.get("total", 0)
        msg = tr(
            f"完成：成功 {ok_n}/{tot}" + (f" · 跳过 CSP 加密 {enc_n}" if enc_n else "") + (f" · 失败 {fail_n}" if fail_n else ""),
            f"Done: {ok_n}/{tot} converted" + (f" · {enc_n} skipped (CSP encrypted)" if enc_n else "") + (f" · {fail_n} failed" if fail_n else ""),
        )
        if enc_n > 0:
            self.car_log.appendPlainText(
                tr(
                    "提示：CSP 加密的第三方 AC1 Mod 会自动跳过（不破解 DRM），仅支持未加密的 AC1 车辆 Mod。",
                    "Note: CSP-encrypted third-party AC1 mods are skipped automatically (DRM is never bypassed). Only unencrypted AC1 mods can be converted.",
                )
            )
        self.car_log.appendPlainText(f">>> {msg} -> {self.env.mods_dir}")
        self._finish_job_ui()
        self.lbl_car_job_state.setText(msg)
        self._set_status(msg)
        self._reload_installed_mods()

    def _finish_job_ui(self) -> None:
        self.btn_convert_cars.setEnabled(len(self.car_list.selectedItems()) > 0)
        self.btn_convert_track.setEnabled(len(self.track_list.selectedItems()) > 0)
        self.job_bar.setValue(100)
        QTimer.singleShot(1500, lambda: self.job_box.setVisible(False))

    # ======================================================================
    # STATION 2: AC1 TRACK CONVERTER
    # ======================================================================

    def _build_view_tracks(self) -> None:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        col = _make_panel("assetCol")
        col.setFixedWidth(316)
        clay = QVBoxLayout(col)
        clay.setContentsMargins(10, 10, 10, 10)
        clay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.addWidget(self._tr_label("AC1 本地赛道库", "AC1 Track Library", "h2"))
        hdr.addStretch(1)
        b_dir = self._tr_btn("选目录", "Folder...")
        b_dir.clicked.connect(self._pick_track_folder)
        b_zip = self._tr_btn("选 ZIP", "ZIP...")
        b_zip.clicked.connect(self._pick_track_zip)
        hdr.addWidget(b_dir)
        hdr.addWidget(b_zip)
        clay.addLayout(hdr)

        self.track_search = QLineEdit()
        self._bind_tr(lambda: self.track_search.setPlaceholderText(tr("筛选赛道名 / 国家 / ID...", "Filter by name / country / ID...")))
        self.track_search.textChanged.connect(self._render_ac1_track_list)
        clay.addWidget(self.track_search)

        self.track_list = QListWidget()
        self.track_list.itemSelectionChanged.connect(self._on_track_sel_changed)
        clay.addWidget(self.track_list, 1)

        self.lbl_track_sel = _make_label(tr("共 0 条赛道", "0 tracks"), "monoDim")
        clay.addWidget(self.lbl_track_sel)
        lay.addWidget(col)

        bench = QVBoxLayout()
        bench.setContentsMargins(14, 14, 14, 14)
        bench.setSpacing(12)

        top_split = QHBoxLayout()
        top_split.setSpacing(12)

        map_card = _make_panel("panel")
        mlay = QVBoxLayout(map_card)
        mlay.setContentsMargins(10, 10, 10, 10)
        mlay.setSpacing(6)
        mh = QHBoxLayout()
        self.lbl_track_title = self._tr_label("赛道矢量走线预览", "Track Vector Line Preview", "h3")
        self.lbl_track_meta = _make_label("fast_lane.ai", "monoDim")
        mh.addWidget(self.lbl_track_title)
        mh.addStretch(1)
        mh.addWidget(self.lbl_track_meta)
        mlay.addLayout(mh)

        self.track_map_widget = TrackMapWidget()
        mlay.addWidget(self.track_map_widget, 1)
        lbl_legend = self._tr_label(
            "━ 琥珀: fast_lane.ai 理想赛车线   ━ 青色: pit_lane.ai 维修区   ● 绿点: 起终点",
            "━ Amber: fast_lane.ai   ━ Cyan: pit_lane.ai   ● Green: start/finish",
            "monoDim",
        )
        lbl_legend.setWordWrap(True)
        mlay.addWidget(lbl_legend)
        top_split.addWidget(map_card, 11)

        opt_card = _make_panel("panel")
        olay = QVBoxLayout(opt_card)
        olay.setContentsMargins(12, 12, 12, 12)
        olay.setSpacing(8)
        olay.addWidget(self._tr_label("赛道转换参数", "Track Conversion Settings", "h3"))

        form = QFormLayout()
        form.setSpacing(8)
        self.opt_track_layout = QComboBox()
        self.opt_track_layout.currentIndexChanged.connect(self._load_selected_track_spline)
        self.opt_track_cell = QComboBox()
        self.opt_track_cell.addItem("", 180.0)
        self.opt_track_cell.addItem("", 250.0)
        self.opt_track_cell.addItem("", 400.0)
        self.opt_track_cell.setCurrentIndex(1)
        self._bind_tr(
            lambda: (
                self.opt_track_cell.setItemText(0, tr("180 m（精细剔除）", "180 m (fine culling)")),
                self.opt_track_cell.setItemText(1, tr("250 m（推荐平衡）", "250 m (recommended balance)")),
                self.opt_track_cell.setItemText(2, tr("400 m（大块少 DrawCall）", "400 m (large chunks, fewer draw calls)")),
            )
        )
        self.opt_track_tex = QComboBox()
        self.opt_track_tex.addItem("", 512)
        self.opt_track_tex.addItem("", 1024)
        self.opt_track_tex.addItem("", 2048)
        self.opt_track_tex.setCurrentIndex(1)
        self._bind_tr(
            lambda: (
                self.opt_track_tex.setItemText(0, tr("512 px（极速导出）", "512 px (fastest export)")),
                self.opt_track_tex.setItemText(1, tr("1024 px（推荐）", "1024 px (recommended)")),
                self.opt_track_tex.setItemText(2, tr("2048 px（高清晰度）", "2048 px (high detail)")),
            )
        )
        self._tr_form_row(form, "赛道布局 (Layout):", "Track layout:", self.opt_track_layout)
        self._tr_form_row(form, "空间分块尺寸:", "Spatial chunk size:", self.opt_track_cell)
        self._tr_form_row(form, "赛道贴图上限:", "Max texture size:", self.opt_track_tex)
        olay.addLayout(form)

        self.chk_track_reg = self._tr_check(
            "更新赛道注册表并启用可逆 content.kspkg 挂载钩子（游戏内可见）",
            "Update track registry & reversible content.kspkg hook (required in-game)",
        )
        self.chk_track_reg.setChecked(True)
        self.chk_track_ws = self._tr_check(
            "同步导出官方 SDK 赛道工程目录 (ACE-Modder\\mods)",
            "Also export editable SDK track project",
        )
        olay.addWidget(self.chk_track_reg)
        olay.addWidget(self.chk_track_ws)

        # Reversible content.kspkg track-table hook status & 1-click restore row
        hook_row = QHBoxLayout()
        hook_row.setSpacing(6)
        self.lbl_track_hook_state = _make_label("", "monoDim")
        self.btn_track_hook_sync = self._tr_btn("同步赛道挂载", "Sync Track Hook")
        self.btn_track_hook_sync.clicked.connect(self._sync_track_hook_now)
        self.btn_track_hook_restore = self._tr_btn("还原原版表", "Restore Vanilla")
        self.btn_track_hook_restore.clicked.connect(self._restore_track_hook_now)
        hook_row.addWidget(self.lbl_track_hook_state, 1)
        hook_row.addWidget(self.btn_track_hook_sync)
        hook_row.addWidget(self.btn_track_hook_restore)
        olay.addLayout(hook_row)
        self._refresh_track_hook_badge()

        olay.addStretch(1)

        self.btn_convert_track = self._tr_btn("转换赛道并打包 KSPKG", "Convert Track && Package KSPKG", "primary")
        self.btn_convert_track.setEnabled(False)
        self.btn_convert_track.clicked.connect(self._run_convert_track)
        olay.addWidget(self.btn_convert_track)
        top_split.addWidget(opt_card, 10)
        bench.addLayout(top_split, 11)

        log_card = _make_panel("panel")
        llay = QVBoxLayout(log_card)
        llay.setContentsMargins(10, 8, 10, 10)
        llay.addWidget(self._tr_label("赛道管线输出", "Track Pipeline Output", "h3"))
        self.track_log = QPlainTextEdit()
        self.track_log.setReadOnly(True)
        self.track_log.setStyleSheet('font-family: "Cascadia Mono", "Consolas", monospace; font-size: 11.5px;')
        self.track_log.setPlainText(
            tr(
                "选择左侧 AC1 赛道即可预览 fast_lane.ai 矢量走线并转换为 AC EVO .track / .scene / 碰撞体 / AI 样条包。",
                "Select an AC1 track on the left to preview its fast_lane.ai line and convert it to an AC EVO .track / .scene / collider / AI spline package.",
            )
        )
        llay.addWidget(self.track_log, 1)
        bench.addWidget(log_card, 8)

        lay.addLayout(bench, 1)
        self.page_map["tracks"] = self.stack.addWidget(page)

    def _refresh_track_hook_badge(self) -> None:
        if not hasattr(self, "lbl_track_hook_state"):
            return
        active = is_track_registry_hook_active(self.env)
        if active:
            self.lbl_track_hook_state.setText(
                f"<span style='color:{GREEN};'>●</span> "
                + tr("赛道钩子已启用（游戏内可见）", "Track hook active (visible in-game)")
            )
        else:
            self.lbl_track_hook_state.setText(
                f"<span style='color:{INK_DIM};'>●</span> "
                + tr("原版 content.kspkg（未挂载赛道钩子）", "Vanilla content.kspkg (track hook off)")
            )
        self.btn_track_hook_restore.setEnabled(active)

    def _sync_track_hook_now(self) -> None:
        if _is_ace_running():
            QMessageBox.warning(
                self,
                tr("请先关闭 AC EVO", "Close AC EVO First"),
                tr(
                    "检测到 Assetto Corsa EVO 正在运行，请先关闭游戏再同步赛道注册表钩子。",
                    "Assetto Corsa EVO is currently running. Please close the game before syncing the track registry hook.",
                ),
            )
            return
        try:
            reg = sync_track_registry_kspkg(self.env.mods_dir, self.env, auto_hook=True)
            self._refresh_track_hook_badge()
            if reg is None:
                self._set_status(tr("当前没有已启用的自定义赛道，已保持原版 content.kspkg", "No enabled custom tracks found; content.kspkg remains vanilla"))
            else:
                ok = is_track_registry_hook_active(self.env)
                self._set_status(
                    tr("赛道注册表与 content.kspkg 挂载钩子已同步（重启游戏即显示赛道）", "Track registry & content.kspkg hook synced (launch AC EVO to see custom tracks)")
                    if ok
                    else tr("已生成赛道注册表，但 content.kspkg 无写入权限（请关闭游戏或以管理员运行）", "Track registry built, but content.kspkg could not be updated (close game or check permissions)")
                )
        except Exception as exc:
            QMessageBox.warning(self, tr("同步失败", "Sync Failed"), str(exc))

    def _restore_track_hook_now(self) -> None:
        if _is_ace_running():
            QMessageBox.warning(
                self,
                tr("请先关闭 AC EVO", "Close AC EVO First"),
                tr(
                    "请先关闭 Assetto Corsa EVO，再还原原版 content.kspkg。",
                    "Please close Assetto Corsa EVO before restoring vanilla content.kspkg.",
                ),
            )
            return
        ok, msg = disable_track_registry_hook(self.env)
        self._refresh_track_hook_badge()
        if ok:
            self._set_status(tr("已 100% 字节级还原 Steam 原版 content.kspkg", "Restored Steam content.kspkg bit-for-bit to vanilla"))
        else:
            QMessageBox.warning(self, tr("还原失败", "Restore Failed"), msg)

    def _render_ac1_track_list(self) -> None:
        q = self.track_search.text().strip().lower()
        self.track_list.blockSignals(True)
        self.track_list.clear()
        for t in self.external_tracks + self.ac1_tracks:
            if q and q not in t["id"].lower() and q not in t["name"].lower() and q not in t.get("country", "").lower():
                continue
            ly_str = (
                tr(f" · {len(t.get('layouts', []))} 布局", f" · {len(t.get('layouts', []))} layouts")
                if len(t.get("layouts", [])) > 1
                else ""
            )
            it = QListWidgetItem(f"{t['name']}{ly_str}\n{t.get('country') or 'Circuit'} · {t.get('length_m', 0)}m · {t.get('pitboxes', 0)} pit")
            it.setData(Qt.ItemDataRole.UserRole, t)
            self.track_list.addItem(it)
        self.track_list.blockSignals(False)
        self.lbl_track_sel.setText(tr(f"共 {self.track_list.count()} 条赛道", f"{self.track_list.count()} tracks"))

    def _on_track_sel_changed(self) -> None:
        items = self.track_list.selectedItems()
        self.btn_convert_track.setEnabled(len(items) > 0)
        if not items:
            return
        tr_item = items[0].data(Qt.ItemDataRole.UserRole)
        self.lbl_track_title.setText(f"{tr_item['name']} · {tr_item.get('country') or 'Circuit'}")
        self.opt_track_layout.blockSignals(True)
        self.opt_track_layout.clear()
        for ly in tr_item.get("layouts") or [{"id": "", "name": tr_item["name"]}]:
            self.opt_track_layout.addItem(ly["name"] or tr("默认布局", "Default layout"), ly["id"])
        self.opt_track_layout.blockSignals(False)
        self._load_selected_track_spline()

    def _load_selected_track_spline(self) -> None:
        items = self.track_list.selectedItems()
        if not items:
            return
        tr_item = items[0].data(Qt.ItemDataRole.UserRole)
        tdir = Path(tr_item["path"])
        lid = str(self.opt_track_layout.currentData() or "")
        fl = (tdir / lid / "ai" / "fast_lane.ai") if (lid and (tdir / lid / "ai" / "fast_lane.ai").is_file()) else (tdir / "ai" / "fast_lane.ai")
        pl = (tdir / lid / "ai" / "pit_lane.ai") if (lid and (tdir / lid / "ai" / "pit_lane.ai").is_file()) else (tdir / "ai" / "pit_lane.ai")
        sp = read_ac1_ai_spline(fl)
        psp = read_ac1_ai_spline(pl)
        if sp is None:
            self.track_map_widget.set_spline(
                [],
                [],
                empty_text=tr(
                    "该布局无 fast_lane.ai 文件（仍可正常转换静态场景与碰撞体）",
                    "This layout has no fast_lane.ai\n(static scene and colliders can still be converted)",
                ),
            )
            self.lbl_track_meta.setText(tr("无 AI 样条", "No AI spline"))
            return
        step = max(1, len(sp.points) // 260)
        fpts = [(float(p[0]), float(p[2])) for p in sp.points[::step]]
        ppts = []
        if psp is not None:
            pstep = max(1, len(psp.points) // 120)
            ppts = [(float(p[0]), float(p[2])) for p in psp.points[::pstep]]
        self.track_map_widget.set_spline(fpts, ppts, sp.is_closed)
        self.lbl_track_meta.setText(
            tr(
                f"{int(round(sp.total_length_m))} m · {len(sp.points)} AI 点 · {'闭合赛道' if sp.is_closed else '点对点'}",
                f"{int(round(sp.total_length_m))} m · {len(sp.points)} AI points · {'closed circuit' if sp.is_closed else 'point-to-point'}",
            )
        )

    def _pick_track_folder(self) -> None:
        p = QFileDialog.getExistingDirectory(self, tr("选择 AC1 赛道文件夹", "Select AC1 Track Folder"))
        if p:
            self._add_external_track(Path(p))

    def _pick_track_zip(self) -> None:
        p, _ = QFileDialog.getOpenFileName(
            self,
            tr("选择 AC1 赛道 .zip 包", "Select AC1 Track .zip Archive"),
            "",
            "ZIP Archives (*.zip);;All Files (*.*)",
        )
        if p:
            self._add_external_track(Path(p))

    def _add_external_track(self, p: Path) -> None:
        entry = {"id": p.stem, "path": str(p), "name": p.name, "country": tr("外部赛道", "External track"), "length_m": 0, "pitboxes": 16, "layouts": [{"id": "", "name": p.name}]}
        self.external_tracks.insert(0, entry)
        self._render_ac1_track_list()
        if self.track_list.count() > 0:
            self.track_list.setCurrentRow(0)

    def _run_convert_track(self) -> None:
        items = self.track_list.selectedItems()
        if not items:
            return
        tr_item = items[0].data(Qt.ItemDataRole.UserRole)
        src = Path(tr_item["path"])
        lid = str(self.opt_track_layout.currentData() or "") or None
        cell_m = float(self.opt_track_cell.currentData() or 250.0)
        tex_cap = int(self.opt_track_tex.currentData() or 1024)
        upd_reg = self.chk_track_reg.isChecked()
        exp_ws = self.chk_track_ws.isChecked()

        self.btn_convert_track.setEnabled(False)
        self.job_box.setVisible(True)
        self.job_bar.setValue(2)
        self.track_log.clear()
        self.track_log.appendPlainText(tr(f">>> 开始转换赛道：{tr_item['name']} ...", f">>> Converting track: {tr_item['name']} ..."))

        def _work(progress_cb):
            return convert_ac1_track_to_evo(
                src,
                options=TrackConvertOptions(
                    layout_id=lid,
                    max_texture_size=tex_cap,
                    spatial_cell_m=cell_m,
                    update_track_registry=upd_reg,
                    enable_content_hook=upd_reg,
                    export_sdk_workspace=exp_ws,
                    install_to_mods=True,
                ),
                env=self.env,
                progress_cb=progress_cb,
            )

        def _on_track_done(res) -> None:
            hook_note = (
                tr(" | content.kspkg 赛道钩子已启用", " | content.kspkg track hook active")
                if res.hook_active
                else ""
            )
            self.track_log.appendPlainText(
                f"[OK] {res.display_name} -> {res.kspkg_path.name} ({res.kspkg_size_mb} MB, {res.mesh_chunks} chunks, {res.collider_chunks} colliders, {res.elapsed_sec}s){hook_note}"
            )
            for warn in res.warnings:
                self.track_log.appendPlainText(f"[WARN] {warn}")
            self._finish_job_ui()
            self._refresh_track_hook_badge()
            self._reload_installed_mods()

        w = _TaskWorker(_work, pass_progress=True)
        w.progress.connect(lambda pct, m: (self.job_bar.setValue(pct), self.lbl_job_title.setText(m), self.track_log.appendPlainText(m)))
        w.finished_ok.connect(_on_track_done)
        w.failed.connect(lambda err: (self.track_log.appendPlainText(f"[FAIL] {err}"), self._finish_job_ui()))
        self._track_worker(w)

    # ======================================================================
    # STATION 3: INSTALLED MOD LIBRARY
    # ======================================================================

    def _build_view_library(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.addWidget(self._tr_label("已安装 Mod 车库 (Saved Games\\ACE\\mods)", "Installed Mods (Saved Games\\ACE\\mods)", "h2"))
        hdr.addStretch(1)

        self._lib_seg_btns: Dict[str, QPushButton] = {}
        for k, zh, en in (("all", "全部", "All"), ("car", "车辆", "Cars"), ("track", "赛道", "Tracks"), ("disabled", "已停用", "Disabled")):
            b = self._tr_btn(zh, en, "seg")
            b.setCheckable(True)
            b.setChecked(k == "all")
            b.clicked.connect(lambda _c=False, fk=k: self._set_lib_filter(fk))
            hdr.addWidget(b)
            self._lib_seg_btns[k] = b

        self.lib_search = QLineEdit()
        self._bind_tr(lambda: self.lib_search.setPlaceholderText(tr("检索已装 Mod...", "Search installed mods...")))
        self.lib_search.setFixedWidth(210)
        self.lib_search.textChanged.connect(self._render_mod_grid)
        hdr.addWidget(self.lib_search)

        b_ref = self._tr_btn("刷新", "Refresh")
        b_ref.clicked.connect(self._reload_installed_mods)
        hdr.addWidget(b_ref)
        lay.addLayout(hdr)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._lib_grid_host = QWidget()
        self._lib_grid_layout = QGridLayout(self._lib_grid_host)
        self._lib_grid_layout.setContentsMargins(0, 0, 4, 0)
        self._lib_grid_layout.setSpacing(10)
        scroll.setWidget(self._lib_grid_host)
        lay.addWidget(scroll, 1)

        self.page_map["library"] = self.stack.addWidget(page)

    def _set_lib_filter(self, fk: str) -> None:
        self._lib_filter = fk
        for k, b in self._lib_seg_btns.items():
            b.setChecked(k == fk)
        self._render_mod_grid()

    def _reload_installed_mods(self) -> None:
        def _scan():
            return scan_installed_mods(self.env)

        w = _TaskWorker(_scan)
        w.finished_ok.connect(self._on_mods_reloaded)
        self._track_worker(w)

    def _on_mods_reloaded(self, mods: List[Dict[str, Any]]) -> None:
        self.installed_mods = mods
        self._update_rail_labels()
        self._refresh_env_probes()
        self._refresh_track_hook_badge()
        self._render_mod_grid()
        self._render_sr_list()
        self._render_tune_car_list()
        self._render_liv_car_list()
        self._start_thumb_loader()

    def _start_thumb_loader(self) -> None:
        missing = [m["id"] for m in self.installed_mods if m["id"] not in self._thumb_pixmaps]
        if not missing:
            return
        if self._thumb_worker is not None:
            self._thumb_worker.cancel()
            self._thumb_worker.wait(100)
        tw = _ThumbBatchWorker(missing, self.env)
        tw.thumb_ready.connect(self._on_thumb_decoded)
        self._thumb_worker = tw
        tw.start()

    def _on_thumb_decoded(self, mod_id: str, raw: bytes) -> None:
        pm = QPixmap()
        if pm.loadFromData(raw):
            scaled = pm.scaled(260, 124, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self._thumb_pixmaps[mod_id] = scaled
            lbl = self._thumb_labels.get(mod_id)
            if lbl is not None:
                try:
                    lbl.setText("")
                    lbl.setPixmap(scaled)
                except RuntimeError:
                    pass

    def _render_mod_grid(self) -> None:
        self._thumb_labels.clear()
        while self._lib_grid_layout.count():
            it = self._lib_grid_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        q = self.lib_search.text().strip().lower()
        filtered = []
        for m in self.installed_mods:
            if self._lib_filter == "car" and m["kind"] != "car":
                continue
            if self._lib_filter == "track" and m["kind"] != "track":
                continue
            if self._lib_filter == "disabled" and m["enabled"]:
                continue
            if q and q not in m["id"].lower() and q not in m["display_name"].lower() and q not in m["brand"].lower():
                continue
            filtered.append(m)

        cols = 4
        for c_i in range(cols):
            self._lib_grid_layout.setColumnStretch(c_i, 1)
        for idx, m in enumerate(filtered):
            card = _make_panel("panel")
            card.setFixedHeight(252)
            card.setMinimumWidth(0)
            clay = QVBoxLayout(card)
            clay.setContentsMargins(0, 0, 0, 8)
            clay.setSpacing(6)

            thumb = QLabel(m["id"])
            thumb.setFixedHeight(124)
            thumb.setMinimumWidth(0)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            thumb.setStyleSheet(f"background-color:{BG_WELL}; border-bottom:1px solid #2A323D; color:{INK_DIM}; font-family:Consolas; font-size:11px;")
            if m["id"] in self._thumb_pixmaps:
                thumb.setText("")
                thumb.setPixmap(self._thumb_pixmaps[m["id"]])
            self._thumb_labels[m["id"]] = thumb
            clay.addWidget(thumb)

            inner = QVBoxLayout()
            inner.setContentsMargins(9, 2, 9, 0)
            inner.setSpacing(5)

            trow = QHBoxLayout()
            nm = _make_label(m["display_name"], "h3")
            nm.setMinimumWidth(0)
            nm.setWordWrap(False)
            sz = _make_label(f"{m['size_mb']} MB", "monoDim")
            trow.addWidget(nm, 1)
            trow.addWidget(sz)
            inner.addLayout(trow)

            sub_lbl = _make_label(f"{m['brand']} · {m['subtitle']}", "monoDim")
            sub_lbl.setMinimumWidth(0)
            inner.addWidget(sub_lbl)

            # Badges row
            brow = QHBoxLayout()
            brow.setSpacing(4)
            if not m["enabled"]:
                b_off = _make_label(tr("已停用", "Disabled"), "badge")
                b_off.setProperty("kind", "off")
                brow.addWidget(b_off)
            for btxt in (m.get("badges") or [])[:3]:
                bl = _make_label(btxt, "badge")
                bl.setProperty("kind", "sfx" if "SFX" in btxt else "lights" if "LIGHT" in btxt else "lcd")
                brow.addWidget(bl)
            brow.addStretch(1)
            inner.addLayout(brow)

            # Action buttons
            arow = QHBoxLayout()
            arow.setSpacing(4)
            b_tog = QPushButton(tr("停用", "Disable") if m["enabled"] else tr("启用", "Enable"))
            b_tog.setStyleSheet("padding:3px 5px; font-size:11.5px;")
            b_tog.clicked.connect(lambda _c=False, md=m: self._toggle_mod(md))
            arow.addWidget(b_tog)

            if m["kind"] == "car" and m["enabled"]:
                b_3d = QPushButton("3D")
                b_3d.setStyleSheet("padding:3px 5px; font-size:11.5px;")
                b_3d.clicked.connect(lambda _c=False, mid=m["id"]: self.open_in_showroom("evo", mid))
                b_tn = QPushButton(tr("调校", "Tune"))
                b_tn.setStyleSheet("padding:3px 5px; font-size:11.5px;")
                b_tn.clicked.connect(lambda _c=False, mid=m["id"]: (self.switch_station("tuning"), self._load_car_for_tuning(mid)))
                b_lv = QPushButton(tr("涂装", "Livery"))
                b_lv.setStyleSheet("padding:3px 5px; font-size:11.5px;")
                b_lv.clicked.connect(lambda _c=False, mid=m["id"]: (self.switch_station("livery"), self._load_car_for_livery(mid)))
                arow.addWidget(b_3d)
                arow.addWidget(b_tn)
                arow.addWidget(b_lv)

            b_del = QPushButton(tr("删", "Del"))
            b_del.setProperty("role", "danger")
            b_del.setStyleSheet("padding:3px 5px; font-size:11.5px;")
            b_del.clicked.connect(lambda _c=False, md=m: self._delete_mod(md))
            arow.addWidget(b_del)
            inner.addLayout(arow)

            clay.addLayout(inner)
            self._lib_grid_layout.addWidget(card, idx // cols, idx % cols)

        self._lib_grid_layout.setRowStretch((len(filtered) // cols) + 1, 1)

    def _toggle_mod(self, m: Dict[str, Any]) -> None:
        toggle_mod_enabled(m["id"], not m["enabled"], self.env)
        self._set_status(
            tr(
                f"{m['display_name']} 已{'停用' if m['enabled'] else '启用'}",
                f"{m['display_name']} {'disabled' if m['enabled'] else 'enabled'}",
            )
        )
        self._reload_installed_mods()

    def _delete_mod(self, m: Dict[str, Any]) -> None:
        ans = QMessageBox.question(
            self,
            tr("确认删除", "Confirm Delete"),
            tr(
                f"确定永久删除 {m['display_name']} ({m['id']}.kspkg) 吗？",
                f"Permanently delete {m['display_name']} ({m['id']}.kspkg)?",
            ),
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        delete_installed_mod(m["id"], self.env)
        self.showroom_cache.invalidate(m["id"])
        self._thumb_pixmaps.pop(m["id"], None)
        self._set_status(tr(f"已删除 {m['display_name']}", f"Deleted {m['display_name']}"))
        self._reload_installed_mods()

    # ======================================================================
    # STATION 4: REAL-TIME NATIVE OPENGL 3.3 PBR 3D SHOWROOM
    # ======================================================================

    def _build_view_showroom(self) -> None:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # Left car selector column
        col = _make_panel("assetCol")
        col.setFixedWidth(292)
        clay = QVBoxLayout(col)
        clay.setContentsMargins(10, 10, 10, 10)
        clay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.addWidget(self._tr_label("3D 展厅车辆", "Showroom Cars", "h2"))
        hdr.addStretch(1)
        b_rel = self._tr_btn("重载", "Reload")
        b_rel.clicked.connect(lambda: self.open_in_showroom(self._sr_active_source or "evo", self._sr_active_id, force=True) if self._sr_active_id else None)
        hdr.addWidget(b_rel)
        clay.addLayout(hdr)

        src_row = QHBoxLayout()
        src_row.setSpacing(4)
        self.btn_sr_evo = self._tr_btn("已装 EVO Mod", "EVO Mods", "seg")
        self.btn_sr_evo.setCheckable(True)
        self.btn_sr_evo.setChecked(True)
        self.btn_sr_evo.clicked.connect(lambda: self._set_sr_source("evo"))
        self.btn_sr_ac1 = self._tr_btn("AC1 本地车库", "AC1 Library", "seg")
        self.btn_sr_ac1.setCheckable(True)
        self.btn_sr_ac1.clicked.connect(lambda: self._set_sr_source("ac1"))
        src_row.addWidget(self.btn_sr_evo, 1)
        src_row.addWidget(self.btn_sr_ac1, 1)
        clay.addLayout(src_row)

        self.sr_search = QLineEdit()
        self._bind_tr(lambda: self.sr_search.setPlaceholderText(tr("筛选车名 / 品牌 / ID...", "Filter by name / brand / ID...")))
        self.sr_search.textChanged.connect(self._render_sr_list)
        clay.addWidget(self.sr_search)

        self.sr_list = QListWidget()
        self.sr_list.itemClicked.connect(self._on_sr_item_clicked)
        clay.addWidget(self.sr_list, 1)

        ftr = QHBoxLayout()
        self.lbl_sr_count = _make_label(tr("0 辆可预览", "0 cars"), "monoDim")
        ftr.addWidget(self.lbl_sr_count)
        ftr.addStretch(1)
        ftr.addWidget(self._tr_label("拖拽旋转 · 滚轮缩放", "Drag: orbit · Wheel: zoom", "monoDim"))
        clay.addLayout(ftr)
        lay.addWidget(col)

        # Right OpenGL stage
        stage = QVBoxLayout()
        stage.setContentsMargins(0, 0, 0, 0)
        stage.setSpacing(0)

        # Compact Top Telemetry Strip + Camera Presets
        hud_bar = _make_panel("panel")
        hud_bar.setStyleSheet("border: none; border-bottom: 1px solid #2A323D; border-radius: 0;")
        hlay = QHBoxLayout(hud_bar)
        hlay.setContentsMargins(12, 6, 12, 6)
        hlay.setSpacing(8)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        t_top = QHBoxLayout()
        t_top.setSpacing(7)
        self.lbl_sr_title = _make_label(
            tr("请选择左侧车辆加载实时 OpenGL 3.3 3D 展厅", "Select a car on the left to load the 3D showroom"),
            "h3",
        )
        self.lbl_sr_pill = _make_label("OPENGL 3.3", "badge")
        self.lbl_sr_pill.setProperty("kind", "sfx")
        self.lbl_sr_fps = _make_label("-- FPS", "monoDim")
        t_top.addWidget(self.lbl_sr_title)
        t_top.addWidget(self.lbl_sr_pill)
        t_top.addWidget(self.lbl_sr_fps)
        t_top.addStretch(1)
        title_col.addLayout(t_top)
        self.lbl_sr_telemetry = _make_label(
            tr("左键拖拽旋转 · 右键平移 · 滚轮缩放 · 双击重置机位", "LMB: orbit · RMB: pan · Wheel: zoom · Double-click: reset"),
            "monoDim",
        )
        self.lbl_sr_telemetry.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title_col.addWidget(self.lbl_sr_telemetry)
        hlay.addLayout(title_col, 1)

        self._sr_cam_btns: Dict[str, QPushButton] = {}
        for cid, czh, cen in (
            ("hero", "3/4 展厅", "3/4"),
            ("side", "正侧", "Side"),
            ("front", "车头", "Front"),
            ("rear", "车尾", "Rear"),
            ("top", "俯视", "Top"),
            ("cockpit", "座舱", "Cockpit"),
        ):
            cb = self._tr_btn(czh, cen, "toggle")
            cb.setCheckable(True)
            cb.setChecked(cid == "hero")
            cb.clicked.connect(lambda _c=False, k=cid: self._set_sr_camera(k))
            hlay.addWidget(cb)
            self._sr_cam_btns[cid] = cb
        stage.addWidget(hud_bar)

        # Pure Native Hardware OpenGL 3.3 Core PBR Widget
        self.gl_showroom = CarShowroomGLWidget(self.env)
        self.gl_showroom.fps_updated.connect(lambda fps: self.lbl_sr_fps.setText(f"{fps} FPS"))
        self.gl_showroom.spin_changed.connect(lambda on: self.btn_sr_spin.setChecked(on))
        stage.addWidget(self.gl_showroom, 1)

        # Bottom Pit-Wall Control Dock
        dock = QFrame()
        dock.setObjectName("ShowroomDock")
        dlay = QVBoxLayout(dock)
        dlay.setContentsMargins(12, 8, 12, 8)
        dlay.setSpacing(7)

        r1 = QHBoxLayout()
        r1.setSpacing(6)
        self.btn_sr_spin = self._tr_btn("转台自转", "Turntable", "toggle")
        self.btn_sr_spin.setCheckable(True)
        self.btn_sr_spin.setChecked(True)
        self.btn_sr_spin.toggled.connect(lambda v: setattr(self.gl_showroom, "auto_spin", v))

        self.btn_sr_wheel = self._tr_btn("轮毂旋转", "Wheel Spin", "toggle")
        self.btn_sr_wheel.setCheckable(True)
        self.btn_sr_wheel.toggled.connect(self._on_sr_wheel_spin_toggled)

        self.btn_sr_lights = self._tr_btn("车灯开关", "Lights", "toggle")
        self.btn_sr_lights.setCheckable(True)
        self.btn_sr_lights.setChecked(True)
        self.btn_sr_lights.toggled.connect(self._on_sr_lights_toggled)

        self.btn_sr_wire = self._tr_btn("线框检查", "Wireframe", "toggle")
        self.btn_sr_wire.setCheckable(True)
        self.btn_sr_wire.toggled.connect(lambda v: (setattr(self.gl_showroom, "wireframe", v), self.gl_showroom.update()))

        self.btn_sr_int = self._tr_btn("座舱内饰", "Interior", "toggle")
        self.btn_sr_int.setCheckable(True)
        self.btn_sr_int.setChecked(True)
        self.btn_sr_int.toggled.connect(lambda v: (setattr(self.gl_showroom, "show_interior", v), self.gl_showroom.update()))

        for b in (self.btn_sr_spin, self.btn_sr_wheel, self.btn_sr_lights, self.btn_sr_wire, self.btn_sr_int):
            r1.addWidget(b)

        r1.addSpacing(8)
        r1.addWidget(self._tr_label("前轮转向", "Steer", "muted"))
        self.sr_steer_slider = QSlider(Qt.Orientation.Horizontal)
        self.sr_steer_slider.setRange(-32, 32)
        self.sr_steer_slider.setValue(0)
        self.sr_steer_slider.setFixedWidth(120)
        self.lbl_sr_steer = _make_label("0°", "monoDim")
        self.lbl_sr_steer.setFixedWidth(34)
        self.sr_steer_slider.valueChanged.connect(self._on_sr_steer_changed)
        r1.addWidget(self.sr_steer_slider)
        r1.addWidget(self.lbl_sr_steer)

        r1.addStretch(1)

        self.sr_env_combo = QComboBox()
        self.sr_env_combo.addItem("", 0)
        self.sr_env_combo.addItem("", 1)
        self.sr_env_combo.addItem("", 2)
        self._bind_tr(
            lambda: (
                self.sr_env_combo.setItemText(0, tr("暗棚影室光", "Dark Studio")),
                self.sr_env_combo.setItemText(1, tr("维修区暖光", "Pit Garage")),
                self.sr_env_combo.setItemText(2, tr("正午日光场", "Midday Sun")),
            )
        )
        self.sr_env_combo.currentIndexChanged.connect(
            lambda _i: (setattr(self.gl_showroom, "env_mode", int(self.sr_env_combo.currentData() or 0)), self.gl_showroom.update())
        )
        r1.addWidget(self.sr_env_combo)

        self.btn_sr_jump_tune = self._tr_btn("动力工坊", "Tuning")
        self.btn_sr_jump_tune.setEnabled(False)
        self.btn_sr_jump_tune.clicked.connect(lambda: (self.switch_station("tuning"), self._load_car_for_tuning(self._sr_active_id)) if self._sr_active_id else None)
        self.btn_sr_jump_liv = self._tr_btn("涂装材质", "Livery")
        self.btn_sr_jump_liv.setEnabled(False)
        self.btn_sr_jump_liv.clicked.connect(lambda: (self.switch_station("livery"), self._load_car_for_livery(self._sr_active_id)) if self._sr_active_id else None)
        self.btn_sr_jump_conv = self._tr_btn("转入一键转换", "Convert This Car", "primary")
        self.btn_sr_jump_conv.setVisible(False)
        self.btn_sr_jump_conv.clicked.connect(self._jump_sr_ac1_to_convert)
        r1.addWidget(self.btn_sr_jump_tune)
        r1.addWidget(self.btn_sr_jump_liv)
        r1.addWidget(self.btn_sr_jump_conv)
        dlay.addLayout(r1)

        # Material Highlight Chip Strip
        r2 = QHBoxLayout()
        r2.setSpacing(8)
        r2.addWidget(self._tr_label("材质高亮检查", "Highlight material", "monoDim"))
        mat_scroll = QScrollArea()
        mat_scroll.setFixedHeight(32)
        mat_scroll.setWidgetResizable(True)
        mat_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._sr_mat_host = QWidget()
        self._sr_mat_lay = QHBoxLayout(self._sr_mat_host)
        self._sr_mat_lay.setContentsMargins(0, 0, 0, 0)
        self._sr_mat_lay.setSpacing(5)
        mat_scroll.setWidget(self._sr_mat_host)
        r2.addWidget(mat_scroll, 1)
        dlay.addLayout(r2)

        stage.addWidget(dock)
        lay.addLayout(stage, 1)
        self.page_map["showroom"] = self.stack.addWidget(page)

    def _set_sr_source(self, src: str) -> None:
        self._sr_source = src
        self.btn_sr_evo.setChecked(src == "evo")
        self.btn_sr_ac1.setChecked(src == "ac1")
        self._render_sr_list()

    def _render_sr_list(self) -> None:
        q = self.sr_search.text().strip().lower()
        self.sr_list.clear()
        if self._sr_source == "evo":
            items = [
                {"id": m["id"], "name": m["display_name"], "brand": m["brand"], "sub": f"{m['size_mb']} MB"}
                for m in self.installed_mods
                if m["kind"] == "car" and m["enabled"]
            ]
        else:
            items = [
                {"id": c["id"], "name": c["name"], "brand": c.get("brand") or "AC1", "sub": "SFX" if c.get("has_native_sfx") else "KN5"}
                for c in self.ac1_cars
            ]
        shown = 0
        for it_d in items:
            if q and q not in it_d["id"].lower() and q not in it_d["name"].lower() and q not in it_d["brand"].lower():
                continue
            item = QListWidgetItem(f"{it_d['name']}\n{it_d['id']} · {it_d['brand']} ({it_d['sub']})")
            item.setData(Qt.ItemDataRole.UserRole, it_d["id"])
            self.sr_list.addItem(item)
            if self._sr_active_source == self._sr_source and self._sr_active_id == it_d["id"]:
                item.setSelected(True)
            shown += 1
        self.lbl_sr_count.setText(tr(f"{shown} 辆可预览", f"{shown} cars"))

    def _on_sr_item_clicked(self, item: QListWidgetItem) -> None:
        cid = item.data(Qt.ItemDataRole.UserRole)
        if cid:
            self.open_in_showroom(self._sr_source, cid)

    def _set_sr_camera(self, preset: str) -> None:
        for k, b in self._sr_cam_btns.items():
            b.setChecked(k == preset)
        self.gl_showroom.auto_spin = False
        self.btn_sr_spin.setChecked(False)
        self.gl_showroom.set_camera_preset(preset)

    def _on_sr_steer_changed(self, deg: int) -> None:
        self.lbl_sr_steer.setText(f"{'+' if deg > 0 else ''}{deg}°")
        self.gl_showroom.steer_deg = float(deg)
        self.gl_showroom.update()

    def _on_sr_wheel_spin_toggled(self, on: bool) -> None:
        self.gl_showroom.wheel_spin = bool(on)
        if on:
            self.gl_showroom.start_rendering()
        self.gl_showroom.update()

    def _on_sr_lights_toggled(self, on: bool) -> None:
        self.gl_showroom.lights_on = bool(on)
        self.gl_showroom.start_rendering()
        self.gl_showroom.update()

    def open_in_showroom(self, source: str, item_id: str, force: bool = False) -> None:
        src = "ac1" if source == "ac1" else "evo"
        self._sr_source = src
        self._sr_active_source = src
        self._sr_active_id = item_id
        self.btn_sr_evo.setChecked(src == "evo")
        self.btn_sr_ac1.setChecked(src == "ac1")
        if self.stack.currentIndex() != self.page_map["showroom"]:
            self.switch_station("showroom")
        else:
            self._render_sr_list()

        self.lbl_sr_title.setText(
            tr(
                f"正在解析 3D 模型与 PBR 材质 ({Path(item_id).name})...",
                f"Reading 3D model and PBR materials ({Path(item_id).name})...",
            )
        )
        self.lbl_sr_telemetry.setText(tr("正在加载几何缓冲与纹理...", "Loading geometry buffers and textures..."))

        key = f"{src}:{item_id}"
        if not force:
            cached = self.showroom_cache.get(key)
            if cached is not None:
                self._apply_showroom_scene(cached)
                return

        def _extract() -> ShowroomScene:
            sc = build_ac1_car_showroom(item_id, self.env) if src == "ac1" else build_evo_car_showroom(item_id, self.env)
            self.showroom_cache.put(sc)
            return sc

        w = _TaskWorker(_extract)
        w.finished_ok.connect(self._apply_showroom_scene)
        w.failed.connect(
            lambda err: (
                self.lbl_sr_title.setText(tr("3D 模型加载失败", "Failed to load 3D model")),
                self.lbl_sr_telemetry.setText(err),
                self._set_status(tr(f"3D 加载失败: {err}", f"3D load failed: {err}")),
            )
        )
        self._track_worker(w)

    def _update_sr_header_from_manifest(self, m: Dict[str, Any]) -> None:
        st = m["stats"]
        b = m["bounds"]
        is_evo = m["source_kind"] == "evo"
        self.lbl_sr_title.setText(m["display_name"])
        self.lbl_sr_pill.setText("AC EVO .KSPKG" if is_evo else tr("AC1 .KN5 原车", "AC1 .KN5 ORIGINAL"))
        self.lbl_sr_pill.setProperty("kind", "sfx" if is_evo else "lcd")
        self.lbl_sr_pill.style().unpolish(self.lbl_sr_pill)
        self.lbl_sr_pill.style().polish(self.lbl_sr_pill)
        has_popup = int(st.get("popup_bones", 0)) > 0
        self.btn_sr_lights.setText(tr("车灯 / 跳灯开关", "Pop-up Lights") if has_popup else tr("车灯开关", "Lights"))
        popup_tag = tr(f" · 跳灯×{st['popup_bones']}", f" · pop-ups×{st['popup_bones']}") if has_popup else ""
        self.lbl_sr_telemetry.setText(
            tr(
                f"{st['tris']:,} tris · {st['verts']:,} verts · {st['materials']} mats · {st['textures']} tex{popup_tag} · 轴距 {b['wheelbase_m']:.2f}m · 轮距 {b['track_m']:.2f}m",
                f"{st['tris']:,} tris · {st['verts']:,} verts · {st['materials']} mats · {st['textures']} tex{popup_tag} · WB {b['wheelbase_m']:.2f}m · track {b['track_m']:.2f}m",
            )
        )

    def _apply_showroom_scene(self, scene: ShowroomScene) -> None:
        self._sr_manifest = scene.manifest
        self.gl_showroom.load_scene(scene)
        m = scene.manifest
        st = m["stats"]
        b = m["bounds"]
        is_evo = m["source_kind"] == "evo"

        # Match steering slider range to this car's real mechanical full lock (e.g. F1 +-20 deg, GT/Road +-30..32 deg)
        max_st = max(18, min(32, int(b.get("max_steer_deg", 32))))
        cur_st = max(-max_st, min(max_st, int(round(self.gl_showroom.steer_deg))))
        self.sr_steer_slider.blockSignals(True)
        self.sr_steer_slider.setRange(-max_st, max_st)
        self.sr_steer_slider.setValue(cur_st)
        self.sr_steer_slider.blockSignals(False)
        self.lbl_sr_steer.setText(f"{'+' if cur_st > 0 else ''}{cur_st}°")
        self.gl_showroom.steer_deg = float(cur_st)

        self._update_sr_header_from_manifest(m)

        self.btn_sr_jump_tune.setVisible(is_evo)
        self.btn_sr_jump_tune.setEnabled(is_evo)
        self.btn_sr_jump_liv.setVisible(is_evo)
        self.btn_sr_jump_liv.setEnabled(is_evo)
        self.btn_sr_jump_conv.setVisible(not is_evo)
        for k, btn in self._sr_cam_btns.items():
            btn.setChecked(k == "hero")

        # Populate material highlight chips
        self._sr_mat_buttons.clear()
        while self._sr_mat_lay.count():
            it = self._sr_mat_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for idx, mat in enumerate(m["materials"]):
            tag = " ★" if mat.get("light_role") else (" ◇" if mat.get("alpha_mode") == "blend" else "")
            ch = QPushButton(f"{mat['name']}{tag}")
            ch.setProperty("role", "matChip")
            ch.setCheckable(True)
            ch.clicked.connect(lambda checked, mi=idx, btn=ch: self._toggle_mat_highlight(mi, checked, btn))
            self._sr_mat_lay.addWidget(ch)
            self._sr_mat_buttons.append(ch)
        self._sr_mat_lay.addStretch(1)
        self._set_status(
            tr(
                f"3D 展厅已加载 {m['display_name']} ({st['tris']:,} tris)",
                f"3D showroom loaded {m['display_name']} ({st['tris']:,} tris)",
            )
        )

    def _toggle_mat_highlight(self, mat_idx: int, checked: bool, active_btn: QPushButton) -> None:
        for b in self._sr_mat_buttons:
            if b is not active_btn:
                b.setChecked(False)
        self.gl_showroom.highlight_mat_idx = mat_idx if checked else -1
        self.gl_showroom.update()

    def _jump_sr_ac1_to_convert(self) -> None:
        if not self._sr_active_id:
            return
        self.switch_station("cars")
        self.car_search.setText(Path(self._sr_active_id).name)
        if self.car_list.count() > 0:
            self.car_list.setCurrentRow(0)

    # ======================================================================
    # STATION 5: WORKSHOP TUNING & LIVE DYNO
    # ======================================================================

    def _build_view_tuning(self) -> None:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        col = _make_panel("assetCol")
        col.setFixedWidth(296)
        clay = QVBoxLayout(col)
        clay.setContentsMargins(10, 10, 10, 10)
        clay.setSpacing(8)
        hdr = QHBoxLayout()
        hdr.addWidget(self._tr_label("选择已装车辆", "Installed Cars", "h2"))
        hdr.addStretch(1)
        b_rf = self._tr_btn("刷新", "Refresh")
        b_rf.clicked.connect(self._reload_installed_mods)
        hdr.addWidget(b_rf)
        clay.addLayout(hdr)
        self.tune_search = QLineEdit()
        self._bind_tr(lambda: self.tune_search.setPlaceholderText(tr("检索可调校车辆...", "Search tunable cars...")))
        self.tune_search.textChanged.connect(self._render_tune_car_list)
        clay.addWidget(self.tune_search)
        self.tune_list = QListWidget()
        self.tune_list.itemClicked.connect(lambda it: self._load_car_for_tuning(it.data(Qt.ItemDataRole.UserRole)))
        clay.addWidget(self.tune_list, 1)
        lay.addWidget(col)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        host = QWidget()
        hlay = QVBoxLayout(host)
        hlay.setContentsMargins(14, 14, 14, 14)
        hlay.setSpacing(12)

        top = QHBoxLayout()
        tc = QVBoxLayout()
        tc.setSpacing(2)
        self.lbl_tune_title = _make_label(tr("请选择一辆已安装车辆", "Select an installed car"), "h2")
        self.lbl_tune_sub = _make_label(tr("点击左侧车辆加载实时马力机曲线与完整底盘物理参数", "Pick a car to load its dyno curve and physics"), "monoDim")
        for lbl in (self.lbl_tune_title, self.lbl_tune_sub):
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            tc.addWidget(lbl)
        top.addLayout(tc, 1)

        self.btn_tune_3d = self._tr_btn("3D 展厅", "3D Showroom")
        self.btn_tune_3d.setEnabled(False)
        self.btn_tune_3d.clicked.connect(lambda: self.open_in_showroom("evo", self._tune_mod_id) if self._tune_mod_id else None)
        self.btn_tune_clone = self._tr_btn("克隆变体", "Clone Variant")
        self.btn_tune_clone.setEnabled(False)
        self.btn_tune_clone.clicked.connect(self._open_clone_dialog)
        self.btn_tune_restore = self._tr_btn("恢复原厂备份", "Restore Stock")
        self.btn_tune_restore.setEnabled(False)
        self.btn_tune_restore.clicked.connect(self._restore_tune_backup)
        self.btn_tune_save = self._tr_btn("写入 .kspkg 保存调校", "Save Tuning", "primary")
        self.btn_tune_save.setEnabled(False)
        self.btn_tune_save.clicked.connect(self._save_tuning)
        for b in (self.btn_tune_3d, self.btn_tune_clone, self.btn_tune_restore, self.btn_tune_save):
            top.addWidget(b)
        hlay.addLayout(top)

        # Live Dual-Trace Dyno Panel
        dyno_card = _make_panel("panel")
        dlay = QVBoxLayout(dyno_card)
        dlay.setContentsMargins(12, 10, 12, 12)
        dlay.setSpacing(8)
        rrow = QHBoxLayout()
        rrow.setSpacing(24)

        def _readout(zh: str, en: str, role: str) -> QLabel:
            box = QVBoxLayout()
            box.setSpacing(1)
            box.addWidget(self._tr_label(zh, en, "monoDim"))
            val = _make_label("--", role)
            box.addWidget(val)
            rrow.addLayout(box)
            return val

        self.lbl_dyno_hp = _readout("峰值马力", "Peak Power", "readoutAmber")
        self.lbl_dyno_tq = _readout("峰值扭矩", "Peak Torque", "readoutCyan")
        self.lbl_dyno_pwr = _readout("推重比", "Power/Weight", "readoutInk")
        self.lbl_dyno_red = _readout("断油红线", "Redline", "readoutInk")
        rrow.addStretch(1)
        rrow.addWidget(self._tr_label("━ 马力 (HP)   ━ 扭矩 (Nm)   ┄ 原厂基准", "━ Power (HP)   ━ Torque (Nm)   ┄ Stock baseline", "monoDim"))
        dlay.addLayout(rrow)

        self.dyno_plot = DynoPlotWidget()
        dlay.addWidget(self.dyno_plot)
        hlay.addWidget(dyno_card)

        # 3-column Calibrated Rig
        rig = QHBoxLayout()
        rig.setSpacing(12)

        # Col 1: Powertrain
        c1 = _make_panel("panel")
        c1l = QVBoxLayout(c1)
        c1l.setContentsMargins(12, 10, 12, 12)
        c1l.setSpacing(8)
        c1l.addWidget(self._tr_label("动力与增压", "Power & Boost", "h3"))

        self.sl_pwr, self.lbl_pwr = self._make_slider_row(c1l, "动力倍率 (Power Mult)", "Power Multiplier", 50, 250, 100, lambda v: f"{v/100:.2f}×")
        self.sl_red, self.lbl_red = self._make_slider_row(c1l, "断油红线 (Redline)", "Redline", 4000, 18000, 8000, lambda v: f"{v} RPM", step=100)
        self.sl_bst, self.lbl_bst = self._make_slider_row(c1l, "涡轮增压值 (Boost)", "Turbo Boost", 0, 350, 0, lambda v: f"{v/100:.2f} bar", step=5)
        for sl in (self.sl_pwr, self.sl_red, self.sl_bst):
            sl.valueChanged.connect(self._recompute_live_dyno)

        f1 = QFormLayout()
        self.in_traction = QComboBox()
        self.in_traction.addItems(["RWD", "FWD", "AWD"])
        self.in_final = QDoubleSpinBox()
        self.in_final.setRange(1.8, 7.5); self.in_final.setSingleStep(0.05); self.in_final.setDecimals(3)
        self._tr_form_row(f1, "驱动形式:", "Drivetrain:", self.in_traction)
        self._tr_form_row(f1, "主减速比:", "Final drive:", self.in_final)
        c1l.addLayout(f1)
        c1l.addStretch(1)
        rig.addWidget(c1, 1)

        # Col 2: Chassis & Brakes
        c2 = _make_panel("panel")
        c2l = QVBoxLayout(c2)
        c2l.setContentsMargins(12, 10, 12, 12)
        c2l.setSpacing(8)
        c2l.addWidget(self._tr_label("底盘、刹车与转向", "Chassis, Brakes & Steering", "h3"))
        f2 = QFormLayout()
        self.in_mass = QDoubleSpinBox(); self.in_mass.setRange(450, 3500); self.in_mass.setSingleStep(10); self.in_mass.setDecimals(1)
        self.in_mass.valueChanged.connect(self._recompute_live_dyno)
        self.in_brake_tq = QDoubleSpinBox(); self.in_brake_tq.setRange(1000, 14000); self.in_brake_tq.setSingleStep(100); self.in_brake_tq.setDecimals(0)
        self.in_brake_bias = QDoubleSpinBox(); self.in_brake_bias.setRange(45, 88); self.in_brake_bias.setSingleStep(0.5); self.in_brake_bias.setDecimals(1)
        self.in_ffb = QDoubleSpinBox(); self.in_ffb.setRange(0.3, 4.0); self.in_ffb.setSingleStep(0.05); self.in_ffb.setDecimals(2)
        self.in_sp_f = QDoubleSpinBox(); self.in_sp_f.setRange(10000, 400000); self.in_sp_f.setSingleStep(2000); self.in_sp_f.setDecimals(0)
        self.in_sp_r = QDoubleSpinBox(); self.in_sp_r.setRange(10000, 400000); self.in_sp_r.setSingleStep(2000); self.in_sp_r.setDecimals(0)
        self.in_cam_f = QDoubleSpinBox(); self.in_cam_f.setRange(-8.0, 2.0); self.in_cam_f.setSingleStep(0.1); self.in_cam_f.setDecimals(2)
        self.in_cam_r = QDoubleSpinBox(); self.in_cam_r.setRange(-8.0, 2.0); self.in_cam_r.setSingleStep(0.1); self.in_cam_r.setDecimals(2)
        self._tr_form_row(f2, "整备质量 (kg):", "Curb mass (kg):", self.in_mass)
        self._tr_form_row(f2, "最大制动力矩 (Nm):", "Brake torque (Nm):", self.in_brake_tq)
        self._tr_form_row(f2, "刹车前轴分配 (%):", "Front brake bias (%):", self.in_brake_bias)
        self._tr_form_row(f2, "FFB 力度倍率:", "FFB multiplier:", self.in_ffb)
        self._tr_form_row(f2, "前弹簧刚度 (N/m):", "Front spring (N/m):", self.in_sp_f)
        self._tr_form_row(f2, "后弹簧刚度 (N/m):", "Rear spring (N/m):", self.in_sp_r)
        self._tr_form_row(f2, "前轮倾角 (°):", "Front camber (°):", self.in_cam_f)
        self._tr_form_row(f2, "后轮倾角 (°):", "Rear camber (°):", self.in_cam_r)
        c2l.addLayout(f2)
        rig.addWidget(c2, 1)

        # Col 3: Aero, Tyres & Audio
        c3 = _make_panel("panel")
        c3l = QVBoxLayout(c3)
        c3l.setContentsMargins(12, 10, 12, 12)
        c3l.setSpacing(8)
        c3l.addWidget(self._tr_label("空力、官方轮胎与声浪更换", "Aero, Official Tyres & Sound", "h3"))
        self.sl_df, self.lbl_df = self._make_slider_row(c3l, "下压力倍率 (Downforce)", "Downforce Multiplier", 40, 250, 100, lambda v: f"{v/100:.2f}×", step=5)
        self.sl_dr, self.lbl_dr = self._make_slider_row(c3l, "风阻倍率 (Drag)", "Drag Multiplier", 50, 200, 100, lambda v: f"{v/100:.2f}×", step=5)

        c3l.addWidget(self._tr_label("前轮官方配方（351 套官方轮胎）", "Front tyre (351 official tyres)", "muted"))
        self.in_tyre_front = QComboBox()
        c3l.addWidget(self.in_tyre_front)
        c3l.addWidget(self._tr_label("后轮官方配方", "Rear tyre", "muted"))
        self.in_tyre_rear = QComboBox()
        c3l.addWidget(self.in_tyre_rear)
        c3l.addWidget(self._tr_label("更换官方声浪包（81 套官方声浪）", "Swap sound bank (81 official banks)", "muted"))
        self.in_audio_swap = QComboBox()
        c3l.addWidget(self.in_audio_swap)
        for combo in (self.in_tyre_front, self.in_tyre_rear, self.in_audio_swap):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(12)
        c3l.addStretch(1)
        rig.addWidget(c3, 1)

        hlay.addLayout(rig)
        hlay.addStretch(1)
        scroll.setWidget(host)
        lay.addWidget(scroll, 1)
        self.page_map["tuning"] = self.stack.addWidget(page)

    def _make_slider_row(
        self, parent_lay: QVBoxLayout, label_zh: str, label_en: str, mn: int, mx: int, val: int, fmt_fn, step: int = 1
    ) -> Tuple[QSlider, QLabel]:
        row = QHBoxLayout()
        row.addWidget(self._tr_label(label_zh, label_en, "muted"))
        row.addStretch(1)
        val_lbl = _make_label(fmt_fn(val), "monoDim")
        row.addWidget(val_lbl)
        parent_lay.addLayout(row)
        sl = QSlider(Qt.Orientation.Horizontal)
        sl.setRange(mn, mx)
        sl.setSingleStep(step)
        sl.setValue(val)
        sl.valueChanged.connect(lambda v: val_lbl.setText(fmt_fn(v)))
        parent_lay.addWidget(sl)
        return sl, val_lbl

    def _render_tune_car_list(self) -> None:
        q = self.tune_search.text().strip().lower()
        self.tune_list.clear()
        for m in self.installed_mods:
            if m["kind"] != "car" or not m["enabled"]:
                continue
            if q and q not in m["id"].lower() and q not in m["display_name"].lower():
                continue
            it = QListWidgetItem(f"{m['display_name']}\n{m['id']} ({m['size_mb']} MB)")
            it.setData(Qt.ItemDataRole.UserRole, m["id"])
            self.tune_list.addItem(it)
            if m["id"] == self._tune_mod_id:
                it.setSelected(True)

    def _load_car_for_tuning(self, mod_id: str) -> None:
        self._tune_mod_id = mod_id
        self._set_status(tr(f"正在读取 {mod_id} 物理参数...", f"Reading physics for {mod_id}..."))
        w = _TaskWorker(inspect_car_workshop, mod_id, self.env)
        w.finished_ok.connect(self._apply_tune_data)
        w.failed.connect(lambda err: self._set_status(tr(f"读取物理失败: {err}", f"Failed to read physics: {err}")))
        self._track_worker(w)

    def _update_tune_header_from_data(self, data: Dict[str, Any]) -> None:
        p = data["physics"]
        self.lbl_tune_title.setText(f"{data['display_name']} ({data.get('brand') or data['mod_id']})")
        aud_s = tr("AC1 原生声浪", "Native AC1") if data["audio"]["is_native"] else (data["audio"]["event_int"] or tr("官方声浪", "Official"))
        self.lbl_tune_sub.setText(
            tr(
                f"{p['traction_type']} · {max(1, len(p['gears']) - 2)} 速 · 当前声浪: {aud_s}",
                f"{p['traction_type']} · {max(1, len(p['gears']) - 2)}-speed · Sound: {aud_s}",
            )
        )
        self.lbl_tune_sub.setToolTip(self.lbl_tune_sub.text())

    def _apply_tune_data(self, data: Dict[str, Any]) -> None:
        self._tune_data = data
        p = data["physics"]
        self._update_tune_header_from_data(data)

        self.sl_pwr.setValue(100)
        self.sl_red.setValue(int(p["redline_rpm"]))
        self.sl_bst.setValue(int(round(p["turbo_boost_bar"] * 100)))
        self.in_traction.setCurrentText(p["traction_type"])
        self.in_final.setValue(float(p["final_drive"]))
        self.in_mass.setValue(float(p["total_mass_kg"]))
        self.in_brake_tq.setValue(float(p["brake_torque_nm"]))
        self.in_brake_bias.setValue(float(p["brake_front_bias"]))
        self.in_ffb.setValue(float(p["ffb_mult"]))
        self.in_sp_f.setValue(float(p["front_spring_rate"]))
        self.in_sp_r.setValue(float(p["rear_spring_rate"]))
        self.in_cam_f.setValue(float(p["front_camber_deg"]))
        self.in_cam_r.setValue(float(p["rear_camber_deg"]))
        self.sl_df.setValue(100)
        self.sl_dr.setValue(100)

        idx_f = self.in_tyre_front.findData(p.get("front_tyre") or "")
        self.in_tyre_front.setCurrentIndex(max(0, idx_f))
        idx_r = self.in_tyre_rear.findData(p.get("rear_tyre") or "")
        self.in_tyre_rear.setCurrentIndex(max(0, idx_r))
        self.in_audio_swap.setCurrentIndex(0)

        self.btn_tune_3d.setEnabled(True)
        self.btn_tune_clone.setEnabled(True)
        self.btn_tune_save.setEnabled(True)
        self.btn_tune_restore.setEnabled(bool(data["has_backup"]))
        self._recompute_live_dyno()
        self._set_status(tr(f"已加载 {data['display_name']} 马力机数据", f"Loaded dyno data for {data['display_name']}"))

    def _recompute_live_dyno(self) -> None:
        if not self._tune_data:
            return
        base_dyno = self._tune_data.get("dyno") or []
        p = self._tune_data["physics"]
        pmult = self.sl_pwr.value() / 100.0
        new_red = self.sl_red.value()
        old_bst = float(p["turbo_boost_bar"])
        new_bst = self.sl_bst.value() / 100.0
        bst_ratio = (1.0 + new_bst) / max(1.0 + old_bst, 0.2)
        scale = pmult * bst_ratio

        live_pts = [
            {"rpm": pt["rpm"], "torque_nm": pt["torque_nm"] * scale, "power_hp": pt["power_hp"] * scale}
            for pt in base_dyno
        ]
        if live_pts and new_red > live_pts[-1]["rpm"] + 150:
            last_tq = live_pts[-1]["torque_nm"] * 0.92
            live_pts.append({"rpm": new_red, "torque_nm": last_tq, "power_hp": (new_red * last_tq) / 7127.0})

        peak_hp = max((d["power_hp"] for d in live_pts), default=0.0)
        peak_tq = max((d["torque_nm"] for d in live_pts), default=0.0)
        mass_t = max(0.45, self.in_mass.value() / 1000.0)
        self.lbl_dyno_hp.setText(f"{peak_hp:.1f} HP")
        self.lbl_dyno_tq.setText(f"{peak_tq:.1f} Nm")
        self.lbl_dyno_pwr.setText(f"{peak_hp / mass_t:.0f} HP/t")
        self.lbl_dyno_red.setText(f"{new_red} RPM")
        self.dyno_plot.set_curves(base_dyno, live_pts, new_red)

    def _save_tuning(self) -> None:
        if not self._tune_mod_id:
            return
        patch = {
            "power_mult": self.sl_pwr.value() / 100.0,
            "redline_rpm": self.sl_red.value(),
            "turbo_boost_bar": self.sl_bst.value() / 100.0,
            "traction_type": self.in_traction.currentText(),
            "final_drive": self.in_final.value(),
            "total_mass_kg": self.in_mass.value(),
            "brake_torque_nm": self.in_brake_tq.value(),
            "brake_front_bias": self.in_brake_bias.value(),
            "ffb_mult": self.in_ffb.value(),
            "front_spring_rate": self.in_sp_f.value(),
            "rear_spring_rate": self.in_sp_r.value(),
            "front_camber_deg": self.in_cam_f.value(),
            "rear_camber_deg": self.in_cam_r.value(),
            "downforce_mult": self.sl_df.value() / 100.0,
            "drag_mult": self.sl_dr.value() / 100.0,
            "front_tyre": self.in_tyre_front.currentData() or "",
            "rear_tyre": self.in_tyre_rear.currentData() or "",
            "audio_override_car_id": self.in_audio_swap.currentData() or "",
        }
        self.btn_tune_save.setEnabled(False)
        self.btn_tune_save.setText(tr("正在写入 .kspkg ...", "Writing .kspkg ..."))
        mid = self._tune_mod_id
        w = _TaskWorker(apply_car_tuning, mid, patch, env=self.env, catalog=self.catalog)
        w.finished_ok.connect(
            lambda updated: (
                self.btn_tune_save.setText(tr("写入 .kspkg 保存调校", "Save Tuning")),
                self._apply_tune_data(updated),
                self._set_status(
                    tr(
                        f"调校已写入 {mid}.kspkg（原厂已自动备份 .bak）",
                        f"Tuning saved to {mid}.kspkg (stock version backed up as .bak)",
                    )
                ),
            )
        )
        w.failed.connect(
            lambda err: (
                self.btn_tune_save.setText(tr("写入 .kspkg 保存调校", "Save Tuning")),
                self.btn_tune_save.setEnabled(True),
                QMessageBox.warning(self, tr("写入失败", "Write Failed"), err),
            )
        )
        self._track_worker(w)

    def _restore_tune_backup(self) -> None:
        if not self._tune_mod_id:
            return
        if restore_mod_backup(self._tune_mod_id, self.env):
            self.showroom_cache.invalidate(self._tune_mod_id)
            self._load_car_for_tuning(self._tune_mod_id)
            self._set_status(tr(f"已还原 {self._tune_mod_id} 的原厂备份", f"Restored stock backup for {self._tune_mod_id}"))

    def _open_clone_dialog(self) -> None:
        if not self._tune_mod_id or not self._tune_data:
            return
        dlg = _CloneVariantDialog(self._tune_mod_id, self._tune_data["display_name"], self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        nid = dlg.in_id.text().strip()
        nname = dlg.in_name.text().strip()
        if not nid or not nname:
            return
        w = _TaskWorker(clone_car_variant, self._tune_mod_id, nid, nname, self.env)
        w.finished_ok.connect(
            lambda res: (
                self._set_status(
                    tr(
                        f"成功克隆变体：{res['display_name']} ({res['new_id']}.kspkg)",
                        f"Variant cloned: {res['display_name']} ({res['new_id']}.kspkg)",
                    )
                ),
                self._reload_installed_mods(),
            )
        )
        w.failed.connect(lambda err: QMessageBox.warning(self, tr("克隆失败", "Clone Failed"), err))
        self._track_worker(w)

    # ======================================================================
    # STATION 6: LIVERY & PBR MATERIAL STUDIO
    # ======================================================================

    def _build_view_livery(self) -> None:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        col = _make_panel("assetCol")
        col.setFixedWidth(226)
        clay = QVBoxLayout(col)
        clay.setContentsMargins(10, 10, 10, 10)
        clay.setSpacing(8)
        clay.addWidget(self._tr_label("选择车辆", "Select Car", "h2"))
        self.liv_car_search = QLineEdit()
        self._bind_tr(lambda: self.liv_car_search.setPlaceholderText(tr("检索车辆...", "Search cars...")))
        self.liv_car_search.textChanged.connect(self._render_liv_car_list)
        clay.addWidget(self.liv_car_search)
        self.liv_car_list = QListWidget()
        self.liv_car_list.itemClicked.connect(lambda it: self._load_car_for_livery(it.data(Qt.ItemDataRole.UserRole)))
        clay.addWidget(self.liv_car_list, 1)
        lay.addWidget(col)

        # Material list column
        mcol = _make_panel("assetCol")
        mcol.setFixedWidth(222)
        mlay = QVBoxLayout(mcol)
        mlay.setContentsMargins(10, 10, 10, 10)
        mlay.setSpacing(8)
        mlay.addWidget(self._tr_label("车身与零件材质", "Body & Part Materials", "h3"))
        self.liv_mat_search = QLineEdit()
        self._bind_tr(lambda: self.liv_mat_search.setPlaceholderText(tr("筛选 skin / paint / rim...", "Filter skin / paint / rim...")))
        self.liv_mat_search.textChanged.connect(self._render_liv_mat_list)
        mlay.addWidget(self.liv_mat_search)
        self.liv_mat_list = QListWidget()
        self.liv_mat_list.itemClicked.connect(lambda it: self._select_liv_material(it.data(Qt.ItemDataRole.UserRole)))
        mlay.addWidget(self.liv_mat_list, 1)
        lay.addWidget(mcol)

        # Right Editor Bench
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        host = QWidget()
        elay = QVBoxLayout(host)
        elay.setContentsMargins(14, 14, 14, 14)
        elay.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        tc = QVBoxLayout()
        self.lbl_liv_title = self._tr_label("涂装与 PBR 材质实验室", "Livery & PBR Material Studio", "h2")
        self.lbl_liv_title.setMinimumWidth(0)
        self.lbl_liv_sub = self._tr_label(
            "编辑车漆金属度/粗糙度/清漆或替换 PNG/JPG/DDS 涂装贴图",
            "Edit paint PBR values or replace the livery texture",
            "monoDim",
        )
        self.lbl_liv_sub.setMinimumWidth(0)
        tc.addWidget(self.lbl_liv_title)
        tc.addWidget(self.lbl_liv_sub)
        hdr.addLayout(tc, 1)

        self.btn_liv_3d = self._tr_btn("3D 展厅", "3D Showroom")
        self.btn_liv_3d.setEnabled(False)
        self.btn_liv_3d.clicked.connect(lambda: self.open_in_showroom("evo", self._liv_mod_id, force=True) if self._liv_mod_id else None)
        self.btn_liv_restore = self._tr_btn("还原备份", "Restore Backup")
        self.btn_liv_restore.setEnabled(False)
        self.btn_liv_restore.clicked.connect(self._restore_liv_backup)
        self.btn_liv_apply = self._tr_btn("保存至 .kspkg", "Save to .kspkg", "primary")
        self.btn_liv_apply.setEnabled(False)
        self.btn_liv_apply.clicked.connect(self._apply_liv_material)
        hdr.addWidget(self.btn_liv_3d)
        hdr.addWidget(self.btn_liv_restore)
        hdr.addWidget(self.btn_liv_apply)
        elay.addLayout(hdr)

        # PBR Sphere + Info Strip
        pbr_card = _make_panel("panel")
        pbl = QVBoxLayout(pbr_card)
        pbl.setContentsMargins(14, 12, 14, 14)
        pbl.setSpacing(12)

        top_sph = QHBoxLayout()
        top_sph.setSpacing(14)
        self.pbr_sphere = PbrSphereWidget()
        top_sph.addWidget(self.pbr_sphere)

        meta_c = QVBoxLayout()
        self.lbl_mat_name = self._tr_label("未选择材质", "No material selected", "h2")
        self.lbl_mat_type = _make_label("--", "monoDim")
        self.lbl_mat_tex = _make_label("--", "monoDim")
        meta_c.addWidget(self.lbl_mat_name)
        meta_c.addWidget(self.lbl_mat_type)
        meta_c.addWidget(self.lbl_mat_tex)

        # Color picker + 6 racing presets
        crow = QHBoxLayout()
        crow.setSpacing(6)
        self.in_mat_hex = QLineEdit("#D92626")
        self.in_mat_hex.setFixedWidth(90)
        self.in_mat_hex.textChanged.connect(self._update_pbr_sphere)
        b_pick = self._tr_btn("选色器", "Pick Color")
        b_pick.clicked.connect(self._pick_mat_color)
        crow.addWidget(self.in_mat_hex)
        crow.addWidget(b_pick)
        for zh_c, en_c, hx in (
            ("红", "Red", "#D40000"),
            ("黄", "Yellow", "#F5B700"),
            ("绿", "Green", "#0A5C36"),
            ("蓝", "Blue", "#1D6FA5"),
            ("银", "Silver", "#BFC7D1"),
            ("碳", "Carbon", "#1D2024"),
        ):
            sw = QPushButton("")
            sw.setFixedSize(22, 22)
            self._bind_tr(lambda b=sw, z=zh_c, e=en_c, h=hx: b.setToolTip(f"{tr(z, e)} ({h})"))
            sw.setStyleSheet(f"background-color:{hx}; border:1px solid #556070; border-radius:3px;")
            sw.clicked.connect(lambda _c=False, c_hx=hx: self.in_mat_hex.setText(c_hx))
            crow.addWidget(sw)
        crow.addStretch(1)
        meta_c.addLayout(crow)
        top_sph.addLayout(meta_c, 1)
        pbl.addLayout(top_sph)

        # 4 PBR Sliders
        self.sl_rough, _ = self._make_slider_row(pbl, "粗糙度 (Roughness)", "Roughness", 2, 100, 22, lambda v: f"{v/100:.2f}")
        self.sl_metal, _ = self._make_slider_row(pbl, "金属度 (Metalness)", "Metalness", 0, 100, 35, lambda v: f"{v/100:.2f}")
        self.sl_cc, _ = self._make_slider_row(pbl, "清漆层强度 (ClearCoat)", "Clearcoat Strength", 0, 100, 80, lambda v: f"{v/100:.2f}")
        self.sl_ccr, _ = self._make_slider_row(pbl, "清漆粗糙度 (ClearCoat Roughness)", "Clearcoat Roughness", 1, 50, 6, lambda v: f"{v/100:.2f}")
        for sl in (self.sl_rough, self.sl_metal, self.sl_cc, self.sl_ccr):
            sl.valueChanged.connect(self._update_pbr_sphere)
        elay.addWidget(pbr_card)

        # Custom Livery File Picker Card
        liv_card = _make_panel("panel")
        ll = QVBoxLayout(liv_card)
        ll.setContentsMargins(14, 12, 14, 14)
        ll.setSpacing(8)
        ll.addWidget(self._tr_label("自定义车身涂装贴图替换 (PNG / JPG / DDS)", "Custom Livery Texture Replacement (PNG / JPG / DDS)", "h3"))
        lrow = QHBoxLayout()
        self.lbl_liv_file = self._tr_label(
            "未选择外部涂装文件（仅更新上方 PBR 车漆参数）",
            "No livery file selected (only PBR values will be saved)",
            "muted",
        )
        b_lpick = self._tr_btn("选择涂装图片...", "Choose Image...")
        b_lpick.clicked.connect(self._pick_livery_file)
        lrow.addWidget(self.lbl_liv_file, 1)
        lrow.addWidget(b_lpick)
        ll.addLayout(lrow)
        self.chk_liv_thumb = self._tr_check(
            "同步刷新该车辆在游戏车库中的 1:1 缩略图",
            "Also refresh this car's 1:1 in-game garage thumbnail",
        )
        ll.addWidget(self.chk_liv_thumb)
        elay.addWidget(liv_card)

        elay.addStretch(1)
        scroll.setWidget(host)
        lay.addWidget(scroll, 1)
        self.page_map["livery"] = self.stack.addWidget(page)

    def _render_liv_car_list(self) -> None:
        q = self.liv_car_search.text().strip().lower()
        self.liv_car_list.clear()
        for m in self.installed_mods:
            if m["kind"] != "car" or not m["enabled"]:
                continue
            if q and q not in m["id"].lower() and q not in m["display_name"].lower():
                continue
            it = QListWidgetItem(f"{m['display_name']}\n{m['id']}")
            it.setData(Qt.ItemDataRole.UserRole, m["id"])
            self.liv_car_list.addItem(it)
            if m["id"] == self._liv_mod_id:
                it.setSelected(True)

    def _load_car_for_livery(self, mod_id: str) -> None:
        self._liv_mod_id = mod_id
        self._liv_mat_path = None
        self._liv_pending_bytes = None
        self._liv_pending_name = ""
        self.lbl_liv_file.setText(
            tr("未选择外部涂装文件（仅更新上方 PBR 车漆参数）", "No livery file selected (only PBR values will be saved)")
        )
        w = _TaskWorker(inspect_car_workshop, mod_id, self.env)
        w.finished_ok.connect(self._apply_liv_data)
        self._track_worker(w)

    def _apply_liv_data(self, data: Dict[str, Any]) -> None:
        self._liv_data = data
        self.lbl_liv_title.setText(data["display_name"])
        self.lbl_liv_sub.setText(
            tr(
                f"共 {len(data['materials'])} 个 AC EVO 官方 PBR 材质",
                f"{len(data['materials'])} official AC EVO PBR materials",
            )
        )
        self.btn_liv_3d.setEnabled(True)
        self.btn_liv_restore.setEnabled(bool(data["has_backup"]))
        self._render_liv_mat_list()
        if data["materials"]:
            # Auto-select paint/skin material if present
            pref = next((m for m in data["materials"] if any(k in m["name"].lower() for k in ("skin", "paint", "body"))), data["materials"][0])
            self._select_liv_material(pref)

    def _render_liv_mat_list(self) -> None:
        q = self.liv_mat_search.text().strip().lower()
        self.liv_mat_list.clear()
        for m in (self._liv_data or {}).get("materials", []):
            if q and q not in m["name"].lower() and q not in m["type"].lower():
                continue
            it = QListWidgetItem(f"{m['name']}\nR:{m['roughness']}  M:{m['metalness']}  CC:{m['clearcoat']}")
            it.setData(Qt.ItemDataRole.UserRole, m)
            self.liv_mat_list.addItem(it)
            if m["path"] == self._liv_mat_path:
                it.setSelected(True)

    def _select_liv_material(self, mat: Dict[str, Any]) -> None:
        self._liv_mat_path = mat["path"]
        self.lbl_mat_name.setText(mat["name"])
        self.lbl_mat_type.setText(f"{tr('类型', 'Type')}: {mat['type']}")
        tex = mat.get("albedo_texture") or ""
        self.lbl_mat_tex.setText(
            f"{tr('基础贴图', 'Base texture')}: {tex.split(chr(92))[-1] if tex else tr('纯色无贴图', 'none (solid color)')}"
        )
        self.in_mat_hex.setText(_rgb_to_hex(mat.get("color") or [0.85, 0.85, 0.85]))
        self.sl_rough.setValue(max(2, min(100, int(round(mat["roughness"] * 100)))))
        self.sl_metal.setValue(max(0, min(100, int(round(mat["metalness"] * 100)))))
        self.sl_cc.setValue(max(0, min(100, int(round(mat["clearcoat"] * 100)))))
        self.sl_ccr.setValue(max(1, min(50, int(round(mat["clearcoat_roughness"] * 100)))))
        self.btn_liv_apply.setEnabled(True)
        self._update_pbr_sphere()

    def _update_pbr_sphere(self) -> None:
        rgba = _hex_to_rgba(self.in_mat_hex.text())
        self.pbr_sphere.set_params(
            (rgba[0], rgba[1], rgba[2]),
            self.sl_rough.value() / 100.0,
            self.sl_metal.value() / 100.0,
            self.sl_cc.value() / 100.0,
            self.sl_ccr.value() / 100.0,
        )

    def _pick_mat_color(self) -> None:
        col = QColorDialog.getColor(QColor(self.in_mat_hex.text()), self, tr("选择车漆颜色", "Select Paint Color"))
        if col.isValid():
            self.in_mat_hex.setText(col.name().upper())

    def _pick_livery_file(self) -> None:
        p, _ = QFileDialog.getOpenFileName(
            self,
            tr("选择自定义涂装贴图", "Select Custom Livery Texture"),
            "",
            "Images (*.png *.jpg *.jpeg *.dds);;All Files (*.*)",
        )
        if not p:
            return
        fp = Path(p)
        self._liv_pending_bytes = fp.read_bytes()
        self._liv_pending_name = fp.name
        self.lbl_liv_file.setText(
            tr(
                f"已选贴图：{fp.name} ({len(self._liv_pending_bytes)//1024} KB)",
                f"Selected texture: {fp.name} ({len(self._liv_pending_bytes)//1024} KB)",
            )
        )

    def _apply_liv_material(self) -> None:
        if not self._liv_mod_id or not self._liv_mat_path:
            return
        self.btn_liv_apply.setEnabled(False)
        self.btn_liv_apply.setText(tr("正在写入 .kspkg ...", "Writing .kspkg ..."))
        mid = self._liv_mod_id
        w = _TaskWorker(
            apply_material_and_livery_edit,
            mod_id=mid,
            material_path=self._liv_mat_path,
            color_rgba=_hex_to_rgba(self.in_mat_hex.text()),
            roughness=self.sl_rough.value() / 100.0,
            metalness=self.sl_metal.value() / 100.0,
            clearcoat=self.sl_cc.value() / 100.0,
            clearcoat_roughness=self.sl_ccr.value() / 100.0,
            livery_image_bytes=self._liv_pending_bytes,
            livery_filename=self._liv_pending_name or "custom_livery.png",
            update_thumbnail=self.chk_liv_thumb.isChecked(),
            env=self.env,
        )
        w.finished_ok.connect(
            lambda updated: (
                self.btn_liv_apply.setText(tr("保存至 .kspkg", "Save to .kspkg")),
                self.showroom_cache.invalidate(mid),
                self._thumb_pixmaps.pop(mid, None),
                self._apply_liv_data(updated),
                self._set_status(
                    tr(
                        f"材质与涂装已写入 {mid}.kspkg — 点「3D 展厅」可立即查看",
                        f"Material and livery saved to {mid}.kspkg — click 3D Showroom to view the result",
                    )
                ),
            )
        )
        w.failed.connect(
            lambda err: (
                self.btn_liv_apply.setText(tr("保存至 .kspkg", "Save to .kspkg")),
                self.btn_liv_apply.setEnabled(True),
                QMessageBox.warning(self, tr("写入失败", "Write Failed"), err),
            )
        )
        self._track_worker(w)

    def _restore_liv_backup(self) -> None:
        if not self._liv_mod_id:
            return
        if restore_mod_backup(self._liv_mod_id, self.env):
            self.showroom_cache.invalidate(self._liv_mod_id)
            self._thumb_pixmaps.pop(self._liv_mod_id, None)
            self._load_car_for_livery(self._liv_mod_id)
            self._set_status(tr(f"已还原 {self._liv_mod_id} 原厂材质备份", f"Restored stock material backup for {self._liv_mod_id}"))

    # ======================================================================
    # Native OS Drag-and-Drop (Files & Folders Directly Without Copying!)
    # ======================================================================

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        for u in urls:
            local = u.toLocalFile()
            if local:
                self._ingest_dropped_path(Path(local))

    def _ingest_dropped_path(self, p: Path) -> None:
        if not p.exists():
            return
        suf = p.suffix.lower()
        if p.is_file() and suf in (".kspkg", ".json"):
            drop_res = install_ready_kspkg_drop([p], self.env)
            installed = drop_res.get("installed") or []
            if installed:
                self._reload_installed_mods()
                self.switch_station("library")
                self._set_status(tr(f"已直接安装到 mods 目录: {', '.join(installed)}", f"Installed to the mods folder: {', '.join(installed)}"))
            return
        if p.is_dir():
            if (p / "models.ini").is_file() or (p / "ui" / "ui_track.json").is_file():
                self._add_external_track(p)
                self.switch_station("tracks")
                self._set_status(tr(f"已识别 AC1 赛道目录：{p.name}", f"AC1 track folder detected: {p.name}"))
            else:
                self._add_external_car(p)
                self.switch_station("cars")
                self._set_status(tr(f"已识别 AC1 车辆目录：{p.name}", f"AC1 car folder detected: {p.name}"))
            return
        if p.is_file() and suf == ".zip":
            try:
                with zipfile.ZipFile(p, "r") as zf:
                    names = [n.lower() for n in zf.namelist()]
                if any(n.endswith(".kspkg") for n in names):
                    drop_res = install_ready_kspkg_drop([p], self.env)
                    installed = drop_res.get("installed") or []
                    self._reload_installed_mods()
                    self.switch_station("library")
                    self._set_status(tr(f"已解压并安装 .kspkg: {', '.join(installed)}", f"Extracted and installed .kspkg: {', '.join(installed)}"))
                elif any("ui_track.json" in n or n.endswith("models.ini") for n in names):
                    self._add_external_track(p)
                    self.switch_station("tracks")
                    self._set_status(tr(f"已识别 AC1 赛道压缩包：{p.name}", f"AC1 track archive detected: {p.name}"))
                else:
                    self._add_external_car(p)
                    self.switch_station("cars")
                    self._set_status(tr(f"已识别 AC1 车辆压缩包：{p.name}", f"AC1 car archive detected: {p.name}"))
            except Exception as exc:
                self._set_status(tr(f"拖入文件解析失败: {exc}", f"Failed to read dropped file: {exc}"))

    # ======================================================================
    # Topbar OS Launch Actions
    # ======================================================================

    def _open_mods_dir(self) -> None:
        self.env.mods_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(self.env.mods_dir))

    def _open_sdk(self) -> None:
        try:
            if launch_sdk_editor(self.env):
                self._set_status(tr("正在启动官方 AssettoCorsaEVOEditor.exe ...", "Launching official AssettoCorsaEVOEditor.exe ..."))
            else:
                QMessageBox.warning(
                    self,
                    tr("未找到官方 SDK", "Official SDK Not Found"),
                    tr(
                        "未检测到 Steam 里的 Assetto Corsa EVO SDK（可在 Steam「库 → 工具」免费安装）。",
                        "Assetto Corsa EVO SDK was not found in Steam (install it free from Steam Library -> Tools).",
                    ),
                )
        except Exception as exc:
            QMessageBox.warning(self, tr("无法启动 SDK", "Cannot Launch SDK"), str(exc))

    def _launch_evo(self) -> None:
        ok, mode = launch_ace_game(self.env)
        if ok:
            self._set_status(
                tr("正在通过 Steam 启动 Assetto Corsa EVO ...", "Launching Assetto Corsa EVO via Steam...")
                if mode == "steam"
                else tr("正在启动 Assetto Corsa EVO ...", "Launching Assetto Corsa EVO ...")
            )
        else:
            QMessageBox.warning(
                self,
                tr("未找到游戏", "Game Not Found"),
                tr("未检测到本机 AssettoCorsaEVO.exe 安装路径。", "No AssettoCorsaEVO.exe installation was found on this PC."),
            )


def launch_qt_studio(initial_sources: Optional[List[Path]] = None) -> int:
    """Launch the pure native Qt 6 + OpenGL 3.3 Core ac2evo Studio desktop application."""
    fmt = QSurfaceFormat()
    fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    fmt.setSamples(4)
    fmt.setDepthBufferSize(24)
    QSurfaceFormat.setDefaultFormat(fmt)

    app = QApplication.instance()
    created = app is None
    if created:
        app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    app.setStyleSheet(PITWALL_QSS)

    win = Ac2EvoStudioWindow(initial_sources=initial_sources)
    win.show()
    if created:
        return int(app.exec())
    return 0
