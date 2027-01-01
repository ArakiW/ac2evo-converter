"""One-click native Windows GUI for ac2evo (AC1 -> AC EVO Official-Pipeline Converter)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Dict, List, Optional

from . import __version__
from .ac1_reader import EncryptedModError
from .car_assembler import ConversionResult, ConvertOptions, convert_ac1_car_to_evo
from .i18n import tr
from .sdk_bridge import AceEnvironment, OfficialAssetCatalog, detect_environment, launch_sdk_editor

# Motorsport dark theme palette
BG_ROOT = "#101318"
BG_CARD = "#171C24"
BG_INPUT = "#1F2631"
BG_HOVER = "#262F3D"
BORDER = "#2B3442"
TEXT_MAIN = "#F1F5F9"
TEXT_MUTED = "#94A3B8"
ACCENT_RED = "#E1261C"
ACCENT_RED_HOVER = "#F0362B"
ACCENT_GREEN = "#22C55E"
ACCENT_AMBER = "#F59E0B"


class Ac2EvoApp:
    def __init__(self, root: tk.Tk, initial_sources: Optional[List[Path]] = None) -> None:
        self.root = root
        self.root.title(
            tr(
                f"ac2evo v{__version__} — Assetto Corsa → Assetto Corsa EVO 一键 Mod 转换器（官方管线）",
                f"ac2evo v{__version__} — Assetto Corsa → Assetto Corsa EVO One-Click Mod Converter (Official Pipeline)",
            )
        )
        self.root.geometry("1080x720")
        self.root.minsize(920, 620)
        self.root.configure(bg=BG_ROOT)
        self._apply_window_icon()

        self.env: AceEnvironment = detect_environment()
        self.catalog: Optional[OfficialAssetCatalog] = None
        self.all_ac1_cars: List[str] = []
        self.selected_sources: List[Path] = []
        self.selected_source: Optional[Path] = None
        self.is_converting = False

        self._configure_styles()
        self._build_ui()
        if initial_sources:
            valid = [Path(p) for p in initial_sources if Path(p).exists()]
            if valid:
                self._select_sources(valid)
        self._init_async()

    def _apply_window_icon(self) -> None:
        try:
            candidates = [
                Path(getattr(sys, "_MEIPASS", "")) / "ac2evo" / "assets" / "ac2evo.ico",
                Path(__file__).resolve().parent / "assets" / "ac2evo.ico",
            ]
            for ico in candidates:
                if ico.is_file():
                    self.root.iconbitmap(default=str(ico))
                    break
        except Exception:
            pass

    def _configure_styles(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Dark.TFrame", background=BG_ROOT)
        style.configure("Card.TFrame", background=BG_CARD)
        style.configure("Dark.TLabel", background=BG_ROOT, foreground=TEXT_MAIN, font=("Segoe UI", 10))
        style.configure("Card.TLabel", background=BG_CARD, foreground=TEXT_MAIN, font=("Segoe UI", 10))
        style.configure("Muted.TLabel", background=BG_CARD, foreground=TEXT_MUTED, font=("Segoe UI", 9))
        style.configure("Title.TLabel", background=BG_ROOT, foreground=TEXT_MAIN, font=("Segoe UI Semibold", 15))
        style.configure("Sub.TLabel", background=BG_ROOT, foreground=TEXT_MUTED, font=("Segoe UI", 9))
        style.configure("Section.TLabel", background=BG_CARD, foreground=TEXT_MAIN, font=("Segoe UI Semibold", 10))
        style.configure("Dark.TCheckbutton", background=BG_CARD, foreground=TEXT_MAIN, font=("Segoe UI", 9))
        style.map("Dark.TCheckbutton", background=[("active", BG_CARD)], foreground=[("active", TEXT_MAIN)])
        style.configure(
            "Red.Horizontal.TProgressbar",
            troughcolor=BG_INPUT,
            background=ACCENT_RED,
            bordercolor=BORDER,
            lightcolor=ACCENT_RED,
            darkcolor=ACCENT_RED,
        )
        style.configure(
            "Dark.TCombobox",
            fieldbackground=BG_INPUT,
            background=BG_INPUT,
            foreground=TEXT_MAIN,
            arrowcolor=TEXT_MAIN,
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", BG_INPUT), ("disabled", BG_INPUT)],
            foreground=[("readonly", TEXT_MAIN), ("disabled", TEXT_MUTED)],
            selectbackground=[("readonly", BG_INPUT)],
            selectforeground=[("readonly", TEXT_MAIN)],
        )

    def _make_btn(self, parent, text: str, command, primary: bool = False, width: int = 0) -> tk.Button:
        bg = ACCENT_RED if primary else BG_INPUT
        hover = ACCENT_RED_HOVER if primary else BG_HOVER
        font = ("Segoe UI Semibold", 11) if primary else ("Segoe UI", 9)
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=TEXT_MAIN,
            activebackground=hover,
            activeforeground=TEXT_MAIN,
            relief=tk.FLAT,
            bd=0,
            padx=14,
            pady=8 if primary else 5,
            cursor="hand2",
            font=font,
            width=width if width else None,
        )
        btn.bind("<Enter>", lambda _e: btn.configure(bg=hover) if btn["state"] != tk.DISABLED else None)
        btn.bind("<Leave>", lambda _e: btn.configure(bg=bg) if btn["state"] != tk.DISABLED else None)
        return btn

    def _build_ui(self) -> None:
        # Header
        hdr = tk.Frame(self.root, bg=BG_ROOT, padx=18, pady=12)
        hdr.pack(fill=tk.X)

        left_hdr = tk.Frame(hdr, bg=BG_ROOT)
        left_hdr.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(
            left_hdr,
            text=tr("ac2evo  |  Assetto Corsa → Assetto Corsa EVO 一键转换器", "ac2evo  |  Assetto Corsa → Assetto Corsa EVO One-Click Converter"),
            style="Title.TLabel",
        ).pack(anchor=tk.W)
        self.env_status_var = tk.StringVar(
            value=tr("正在检测 Steam AC1 / AC EVO / 官方 SDK 环境...", "Detecting Steam AC1 / AC EVO / official SDK...")
        )
        ttk.Label(left_hdr, textvariable=self.env_status_var, style="Sub.TLabel").pack(anchor=tk.W, pady=(2, 0))

        right_hdr = tk.Frame(hdr, bg=BG_ROOT)
        right_hdr.pack(side=tk.RIGHT)
        self._make_btn(right_hdr, tr("打开 mods 目录", "Open Mods Folder"), self._open_mods_dir).pack(side=tk.LEFT, padx=4)
        self._make_btn(right_hdr, tr("已安装 Mod", "Installed Mods"), self._open_installed_mods_dialog).pack(side=tk.LEFT, padx=4)
        self._make_btn(right_hdr, tr("启动官方 SDK", "Launch Official SDK"), self._launch_sdk).pack(side=tk.LEFT, padx=4)

        # Main 2-column split
        body = tk.Frame(self.root, bg=BG_ROOT, padx=18, pady=4)
        body.pack(fill=tk.BOTH, expand=True)

        # LEFT CARD: AC1 Car Picker + External Folder / ZIP
        left = tk.Frame(body, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=12)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=False, padx=(0, 12))
        left.configure(width=350)
        left.pack_propagate(False)

        ttk.Label(
            left,
            text=tr("1. 选择要转换的 AC1 车辆（支持 Ctrl/Shift 多选）", "1. Select AC1 cars (Ctrl/Shift multi-select)"),
            style="Section.TLabel",
        ).pack(anchor=tk.W, pady=(0, 8))

        pick_row = tk.Frame(left, bg=BG_CARD)
        pick_row.pack(fill=tk.X, pady=(0, 8))
        self._make_btn(pick_row, tr("选车辆文件夹...", "Car folder..."), self._browse_folder).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))
        self._make_btn(pick_row, tr("选 .zip 压缩包...", ".zip archive..."), self._browse_zip).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 0))

        search_row = tk.Frame(left, bg=BG_CARD)
        search_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(search_row, text=tr("筛选本地 AC1 车库:", "Filter local AC1 cars:"), style="Muted.TLabel").pack(anchor=tk.W)
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._refresh_car_list())
        search_entry = tk.Entry(
            search_row,
            textvariable=self.search_var,
            bg=BG_INPUT,
            fg=TEXT_MAIN,
            insertbackground=TEXT_MAIN,
            relief=tk.FLAT,
            font=("Segoe UI", 10),
        )
        search_entry.pack(fill=tk.X, ipady=5, pady=(3, 0))

        list_frame = tk.Frame(left, bg=BG_INPUT)
        list_frame.pack(fill=tk.BOTH, expand=True)
        sb = tk.Scrollbar(list_frame)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.car_listbox = tk.Listbox(
            list_frame,
            bg=BG_INPUT,
            fg=TEXT_MAIN,
            selectbackground=ACCENT_RED,
            selectforeground=TEXT_MAIN,
            activestyle="none",
            selectmode=tk.EXTENDED,
            exportselection=False,
            relief=tk.FLAT,
            bd=0,
            font=("Consolas", 9),
            yscrollcommand=sb.set,
        )
        self.car_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.config(command=self.car_listbox.yview)
        self.car_listbox.bind("<<ListboxSelect>>", self._on_car_selected)

        list_footer = tk.Frame(left, bg=BG_CARD)
        list_footer.pack(fill=tk.X, pady=(6, 0))
        self.list_count_var = tk.StringVar(value=tr("共 0 辆本地 AC1 车辆", "0 AC1 cars"))
        ttk.Label(list_footer, textvariable=self.list_count_var, style="Muted.TLabel").pack(side=tk.LEFT)
        self._make_btn(list_footer, tr("清空", "Clear"), self._clear_selection).pack(side=tk.RIGHT, padx=(4, 0))
        self._make_btn(list_footer, tr("全选当前", "Select All"), self._select_all_filtered).pack(side=tk.RIGHT)

        # RIGHT COLUMN: Options + One-Click Convert + Live Log
        right = tk.Frame(body, bg=BG_ROOT)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Selected car + Options Card
        opt_card = tk.Frame(right, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        opt_card.pack(fill=tk.X, pady=(0, 10))

        ttk.Label(
            opt_card,
            text=tr("2. 转换配置（默认全自动，直接点转换即可）", "2. Conversion settings (defaults are automatic, just click Convert)"),
            style="Section.TLabel",
        ).pack(anchor=tk.W, pady=(0, 8))

        self.sel_title_var = tk.StringVar(
            value=tr("尚未选择车辆（请在左侧列表点击，或选择文件夹 / .zip）", "No car selected (pick one from the list, or choose a folder / .zip)")
        )
        tk.Label(
            opt_card,
            textvariable=self.sel_title_var,
            bg=BG_INPUT,
            fg=TEXT_MAIN,
            anchor=tk.W,
            padx=10,
            pady=7,
            font=("Segoe UI Semibold", 10),
        ).pack(fill=tk.X, pady=(0, 10))

        grid = tk.Frame(opt_card, bg=BG_CARD)
        grid.pack(fill=tk.X)
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(3, weight=1)

        # Row 0: Skin & Audio
        ttk.Label(grid, text=tr("涂装 (Skin):", "Skin:"), style="Card.TLabel").grid(row=0, column=0, sticky=tk.W, pady=4, padx=(0, 8))
        self.skin_var = tk.StringVar(value=tr("(自动默认)", "(Auto default)"))
        self.skin_combo = ttk.Combobox(grid, textvariable=self.skin_var, state="readonly", style="Dark.TCombobox")
        self.skin_combo.grid(row=0, column=1, sticky=tk.EW, pady=4, padx=(0, 14))

        ttk.Label(grid, text=tr("引擎声浪:", "Engine sound:"), style="Card.TLabel").grid(row=0, column=2, sticky=tk.W, pady=4, padx=(0, 8))
        self.audio_var = tk.StringVar(value=tr("(自动移植 AC1 原生声浪 · 推荐)", "(Native AC1 sound · recommended)"))
        self.audio_combo = ttk.Combobox(grid, textvariable=self.audio_var, state="readonly", style="Dark.TCombobox")
        self.audio_combo.grid(row=0, column=3, sticky=tk.EW, pady=4)

        # Row 1: Texture max size & Tyre mesh
        ttk.Label(grid, text=tr("贴图分辨率上限:", "Max texture size:"), style="Card.TLabel").grid(row=1, column=0, sticky=tk.W, pady=4, padx=(0, 8))
        self.tex_var = tk.StringVar(value=tr("1024 (推荐/平衡)", "1024 (recommended)"))
        self.tex_combo = ttk.Combobox(
            grid,
            textvariable=self.tex_var,
            state="readonly",
            values=[
                tr("512 (极速/小体积)", "512 (fastest / small)"),
                tr("1024 (推荐/平衡)", "1024 (recommended)"),
                tr("2048 (高清/大体积)", "2048 (HD / large)"),
            ],
            style="Dark.TCombobox",
        )
        self.tex_combo.grid(row=1, column=1, sticky=tk.EW, pady=4, padx=(0, 14))

        ttk.Label(grid, text=tr("轮胎模型策略:", "Tyre mesh:"), style="Card.TLabel").grid(row=1, column=2, sticky=tk.W, pady=4, padx=(0, 8))
        self.tyre_var = tk.StringVar(value=tr("auto (智能分离/防重影)", "auto (smart split / no ghosting)"))
        self.tyre_combo = ttk.Combobox(
            grid,
            textvariable=self.tyre_var,
            state="readonly",
            values=[
                tr("auto (智能分离/防重影)", "auto (smart split / no ghosting)"),
                tr("evo (强制使用 EVO 官方轮胎)", "evo (force official EVO tyres)"),
                tr("ac1 (保留 AC1 原轮组)", "ac1 (keep original AC1 wheels)"),
            ],
            style="Dark.TCombobox",
        )
        self.tyre_combo.grid(row=1, column=3, sticky=tk.EW, pady=4)

        # Row 2: Checkboxes
        chk_row = tk.Frame(opt_card, bg=BG_CARD)
        chk_row.pack(fill=tk.X, pady=(8, 10))
        self.install_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            chk_row,
            text=tr("转换完成后自动安装到 Saved Games\\ACE\\mods（进游戏直接可开）", "Auto-install to Saved Games\\ACE\\mods when done"),
            variable=self.install_var,
            style="Dark.TCheckbutton",
        ).pack(side=tk.LEFT, padx=(0, 16))
        self.workspace_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            chk_row,
            text=tr("同时导出官方 SDK 可编辑工程目录", "Also export editable official SDK project"),
            variable=self.workspace_var,
            style="Dark.TCheckbutton",
        ).pack(side=tk.LEFT)

        # Primary One-Click Convert Button + Progress Bar
        self.convert_btn = self._make_btn(
            opt_card,
            tr("一键转换并安装到 Assetto Corsa EVO", "Convert & Install to Assetto Corsa EVO"),
            self._start_convert,
            primary=True,
        )
        self.convert_btn.pack(fill=tk.X, pady=(2, 8))

        prog_row = tk.Frame(opt_card, bg=BG_CARD)
        prog_row.pack(fill=tk.X)
        self.progress = ttk.Progressbar(prog_row, mode="determinate", maximum=100, style="Red.Horizontal.TProgressbar")
        self.progress.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
        self.prog_pct_var = tk.StringVar(value="0%")
        ttk.Label(prog_row, textvariable=self.prog_pct_var, style="Muted.TLabel", width=5).pack(side=tk.RIGHT)

        # Log & Report Card
        log_card = tk.Frame(right, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        log_card.pack(fill=tk.BOTH, expand=True)

        ttk.Label(log_card, text=tr("转换日志与报告", "Conversion Log & Report"), style="Section.TLabel").pack(anchor=tk.W, pady=(0, 6))
        log_wrap = tk.Frame(log_card, bg=BG_INPUT)
        log_wrap.pack(fill=tk.BOTH, expand=True)
        lsb = tk.Scrollbar(log_wrap)
        lsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text = tk.Text(
            log_wrap,
            bg="#0C0F14",
            fg="#CBD5E1",
            insertbackground=TEXT_MAIN,
            relief=tk.FLAT,
            bd=0,
            padx=10,
            pady=8,
            font=("Consolas", 9),
            wrap=tk.WORD,
            yscrollcommand=lsb.set,
        )
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        lsb.config(command=self.log_text.yview)
        self.log_text.tag_configure("ok", foreground=ACCENT_GREEN)
        self.log_text.tag_configure("warn", foreground=ACCENT_AMBER)
        self.log_text.tag_configure("err", foreground="#F87171")
        self.log_text.tag_configure("info", foreground="#93C5FD")

    def _log(self, msg: str, tag: str = "") -> None:
        def _append():
            self.log_text.insert(tk.END, msg + "\n", tag)
            self.log_text.see(tk.END)

        self.root.after(0, _append)

    def _init_async(self) -> None:
        def worker():
            env = self.env
            parts = []
            nf = tr("未检测到", "not found")
            parts.append(f"AC1: {'OK' if env.ac1_cars_dir else nf}")
            parts.append(f"AC EVO: {'OK' if env.evo_game_exe else nf}")
            parts.append(f"{tr('官方 SDK', 'Official SDK')}: {'OK' if env.sdk_editor_exe else nf}")
            parts.append(f"Mods: {env.mods_dir}")
            self.root.after(0, lambda: self.env_status_var.set("  |  ".join(parts)))

            if env.ac1_cars_dir:
                cars = sorted(d.name for d in env.ac1_cars_dir.iterdir() if d.is_dir())
                self.all_ac1_cars = cars
                self.root.after(0, self._refresh_car_list)

            try:
                self._log(
                    tr(
                        "正在加载 AC EVO 官方 Protobuf 协议与共享轮胎/声浪目录...",
                        "Loading official AC EVO Protobuf schemas and shared tyre/sound catalogs...",
                    ),
                    "info",
                )
                from .proto_loader import get_descriptor_pool

                get_descriptor_pool(env.sdk_editor_exe or env.evo_game_exe)
                cat = OfficialAssetCatalog(env)
                self.catalog = cat
                audio_opts = [
                    tr("(自动移植 AC1 原生声浪 · 推荐)", "(Native AC1 sound · recommended)"),
                    tr("(仅匹配 81 套官方声浪)", "(Match 81 official sound banks)"),
                ] + [f"{p.label} [{p.car_id}]" for p in cat.audio_presets]
                self.root.after(0, lambda: self.audio_combo.configure(values=audio_opts))
                self._log(
                    tr(
                        f"就绪！已载入官方协议、{len(cat.tyres)} 款官方共享轮胎、{len(cat.audio_presets)} 套官方引擎声浪。",
                        f"Ready! Loaded official schemas, {len(cat.tyres)} official shared tyres, and {len(cat.audio_presets)} official engine sound banks.",
                    ),
                    "ok",
                )
            except Exception as e:
                self._log(tr(f"初始化官方目录失败: {e}", f"Failed to initialize official catalog: {e}"), "err")

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_car_list(self) -> None:
        q = self.search_var.get().strip().lower()
        filtered = [c for c in self.all_ac1_cars if q in c.lower()] if q else self.all_ac1_cars
        self.car_listbox.delete(0, tk.END)
        for c in filtered:
            self.car_listbox.insert(tk.END, c)
        self.list_count_var.set(
            tr(f"显示 {len(filtered)} / 共 {len(self.all_ac1_cars)} 辆本地 AC1 车辆", f"{len(filtered)} / {len(self.all_ac1_cars)} AC1 cars")
        )

    def _select_source(self, path: Path) -> None:
        self.selected_source = path
        self.selected_sources = [path]
        auto_skin = tr("(自动默认)", "(Auto default)")
        if path.is_dir():
            name = path.name
            ui_json = path / "ui" / "ui_car.json"
            if ui_json.is_file():
                try:
                    raw = re.sub(r"[\x00-\x1f]", " ", ui_json.read_text(encoding="utf-8", errors="replace"))
                    raw = re.sub(r",\s*([}\]])", r"\1", raw)
                    ui = json.loads(raw)
                    if ui.get("name"):
                        name = f"{ui['name']}  ({path.name})"
                except Exception:
                    pass
            skins_dir = path / "skins"
            skins = [auto_skin]
            if skins_dir.is_dir():
                skins += sorted(d.name for d in skins_dir.iterdir() if d.is_dir())
            self.skin_combo.configure(values=skins)
            self.skin_var.set(skins[1] if len(skins) > 1 else skins[0])
            self.sel_title_var.set(tr(f"已选车辆: {name}", f"Selected car: {name}"))
        else:
            self.skin_combo.configure(values=[auto_skin])
            self.skin_var.set(auto_skin)
            self.sel_title_var.set(tr(f"已选压缩包: {path.name}", f"Selected archive: {path.name}"))
        if not self.is_converting:
            self.convert_btn.configure(text=tr("一键转换并安装到 Assetto Corsa EVO", "Convert & Install to Assetto Corsa EVO"))

    def _select_sources(self, paths: List[Path]) -> None:
        if not paths:
            self.selected_sources = []
            self.selected_source = None
            self.sel_title_var.set(
                tr("尚未选择车辆（请在左侧列表点击，或选择文件夹 / .zip）", "No car selected (pick one from the list, or choose a folder / .zip)")
            )
            if not self.is_converting:
                self.convert_btn.configure(text=tr("一键转换并安装到 Assetto Corsa EVO", "Convert & Install to Assetto Corsa EVO"))
            return
        if len(paths) == 1:
            self._select_source(paths[0])
            return
        self.selected_sources = list(paths)
        self.selected_source = paths[0]
        auto_skin = tr("(自动默认)", "(Auto default)")
        self.skin_combo.configure(values=[auto_skin])
        self.skin_var.set(auto_skin)
        preview = ", ".join(p.name for p in paths[:3])
        more = (
            tr(f" 等共 {len(paths)} 辆", f", ... ({len(paths)} cars total)")
            if len(paths) > 3
            else tr(f"（共 {len(paths)} 辆）", f" ({len(paths)} cars)")
        )
        self.sel_title_var.set(tr(f"已批量选择: {preview}{more}", f"Batch selection: {preview}{more}"))
        if not self.is_converting:
            self.convert_btn.configure(
                text=tr(
                    f"一键批量转换并安装 {len(paths)} 辆车到 Assetto Corsa EVO",
                    f"Convert & Install {len(paths)} Cars to Assetto Corsa EVO",
                )
            )

    def _on_car_selected(self, _evt=None) -> None:
        sel = self.car_listbox.curselection()
        if not sel or not self.env.ac1_cars_dir:
            return
        paths = [self.env.ac1_cars_dir / self.car_listbox.get(i) for i in sel]
        self._select_sources(paths)

    def _select_all_filtered(self) -> None:
        n = self.car_listbox.size()
        if n <= 0 or not self.env.ac1_cars_dir:
            return
        self.car_listbox.selection_set(0, tk.END)
        self._on_car_selected()

    def _clear_selection(self) -> None:
        self.car_listbox.selection_clear(0, tk.END)
        self._select_sources([])

    def _browse_folder(self) -> None:
        init_dir = str(self.env.ac1_cars_dir) if self.env.ac1_cars_dir else os.path.expanduser("~")
        d = filedialog.askdirectory(title=tr("选择 AC1 车辆目录（含 .kn5）", "Select AC1 car folder (containing .kn5)"), initialdir=init_dir)
        if d:
            self._select_source(Path(d))

    def _browse_zip(self) -> None:
        f = filedialog.askopenfilename(title=tr("选择 AC1 车辆 .zip 压缩包", "Select AC1 car .zip archive"), filetypes=[("ZIP archives", "*.zip")])
        if f:
            self._select_source(Path(f))

    def _start_convert(self) -> None:
        if self.is_converting:
            return
        sources = [p for p in self.selected_sources if p.exists()]
        if not sources:
            messagebox.showwarning(
                tr("未选择车辆", "No Car Selected"),
                tr("请先在左侧选择至少一辆 AC1 车辆，或浏览车辆文件夹 / .zip 压缩包。", "Select at least one AC1 car on the left, or browse for a car folder / .zip archive."),
            )
            return

        skin_val = self.skin_var.get()
        skin_name = None if (len(sources) > 1 or not skin_val or skin_val.startswith("(")) else skin_val

        audio_val = self.audio_var.get()
        audio_override = None
        audio_mode = "native"
        if "[" in audio_val and audio_val.endswith("]"):
            audio_override = audio_val.rsplit("[", 1)[1][:-1]
            audio_mode = "official"
        elif "官方声浪" in audio_val or "official sound" in audio_val.lower():
            audio_mode = "official"

        max_tex = int(self.tex_var.get().split()[0])
        tyre_mode = self.tyre_var.get().split()[0]

        opts = ConvertOptions(
            skin_name=skin_name,
            audio_mode=audio_mode,
            audio_override_car_id=audio_override,
            tyre_mesh_mode=tyre_mode,
            max_texture_size=max_tex,
            install_to_mods=self.install_var.get(),
            export_sdk_workspace=self.workspace_var.get(),
        )

        total = len(sources)
        self.is_converting = True
        self.convert_btn.configure(
            state=tk.DISABLED,
            text=(
                tr(f"正在批量转换 0/{total} 辆并打包官方 .kspkg ...", f"Converting 0/{total} cars and packing official .kspkg ...")
                if total > 1
                else tr("正在转换并打包官方 .kspkg ...", "Converting and packing official .kspkg ...")
            ),
        )
        self.progress["value"] = 0
        self.prog_pct_var.set("0%")
        self._log("\n" + "=" * 68, "info")
        if total > 1:
            self._log(
                tr(f"开始一键批量转换: 共 {total} 辆 AC1 车辆 -> {self.env.mods_dir}", f"Starting batch conversion: {total} AC1 cars -> {self.env.mods_dir}"),
                "info",
            )
        else:
            self._log(tr(f"开始转换: {sources[0]}", f"Starting conversion: {sources[0]}"), "info")

        def worker() -> None:
            ok_count = 0
            skip_enc = 0
            fail_count = 0
            total_mb = 0.0
            import time as _time
            t_batch = _time.perf_counter()
            try:
                for idx, src in enumerate(sources):
                    if total > 1:
                        self.root.after(
                            0,
                            lambda i=idx: self.convert_btn.configure(
                                text=tr(f"正在批量转换 ({i + 1}/{total}): {src.name} ...", f"Batch converting ({i + 1}/{total}): {src.name} ...")
                            ),
                        )
                        self._log(tr(f"\n[{idx + 1:2d}/{total}] 正在转换: {src.name}", f"\n[{idx + 1:2d}/{total}] Converting: {src.name}"), "info")

                    def on_progress(pct: int, msg: str, _i=idx) -> None:
                        overall = int((_i * 100 + pct) / total)
                        self.root.after(
                            0,
                            lambda ov=overall: (self.progress.configure(value=ov), self.prog_pct_var.set(f"{ov}%")),
                        )
                        if total == 1 or pct in (12, 52, 88, 100):
                            self._log(f"  [{pct:3d}%] {msg}")

                    try:
                        res: ConversionResult = convert_ac1_car_to_evo(
                            src,
                            options=opts,
                            env=self.env,
                            catalog=self.catalog,
                            progress_cb=on_progress,
                        )
                        ok_count += 1
                        total_mb += res.kspkg_size_mb
                        if total == 1:
                            self._log(tr(f"\n转换成功！耗时 {res.elapsed_sec} 秒", f"\nConversion succeeded in {res.elapsed_sec} s"), "ok")
                            self._log(tr(f"  车辆名称 : {res.display_name} ({res.brand}, {res.year})", f"  Car name    : {res.display_name} ({res.brand}, {res.year})"), "ok")
                            self._log(tr(f"  已安装包 : {res.kspkg_path} ({res.kspkg_size_mb} MB, {res.total_files_packed} 项)", f"  Package     : {res.kspkg_path} ({res.kspkg_size_mb} MB, {res.total_files_packed} files)"), "ok")
                            self._log(tr(f"  配套清单 : {res.json_path}", f"  Manifest    : {res.json_path}"), "ok")
                            if res.workspace_path:
                                self._log(tr(f"  SDK 工程 : {res.workspace_path}", f"  SDK project : {res.workspace_path}"), "info")
                            self._log(
                                f"  Stats : {res.traction_type} | {res.power_hp} HP | {res.mass_kg} kg | "
                                f"Ext {res.exterior_tris:,} tris | Int {res.interior_tris:,} tris | "
                                f"{res.materials_count} mats | {res.textures_count} tex"
                            )
                            self._log(f"  Matched : {res.front_tyre} / {res.rear_tyre} | Audio: {res.audio_bank}")
                            if res.warnings:
                                self._log(tr("  注意事项:", "  Warnings:"), "warn")
                                for w in res.warnings:
                                    self._log(f"    - {w}", "warn")
                            self._log(
                                tr(
                                    "现在可以直接启动 Assetto Corsa EVO，在车库中找到并驾驶该车！",
                                    "Launch Assetto Corsa EVO to find and drive this car in the garage!",
                                ),
                                "ok",
                            )
                        else:
                            self._log(
                                f"  ✓ {res.display_name} ({res.traction_type} {int(res.power_hp)}HP / {int(res.mass_kg)}kg) "
                                f"-> {res.kspkg_path.name} ({res.kspkg_size_mb} MB, {res.elapsed_sec}s)",
                                "ok",
                            )
                    except EncryptedModError as e:
                        skip_enc += 1
                        self._log(tr(f"  ⊘ 跳过加密 Mod ({src.name}): {e}", f"  ⊘ Skipped encrypted mod ({src.name}): {e}"), "warn")
                    except Exception as e:
                        fail_count += 1
                        self._log(tr(f"  ✗ 转换失败 ({src.name}): {type(e).__name__}: {e}", f"  ✗ Failed ({src.name}): {type(e).__name__}: {e}"), "err")

                if total > 1:
                    dt = _time.perf_counter() - t_batch
                    self.root.after(0, lambda: (self.progress.configure(value=100), self.prog_pct_var.set("100%")))
                    self._log("\n" + "=" * 68, "ok")
                    self._log(
                        tr(
                            f"批量转换全部完成！成功 {ok_count}/{total} 辆"
                            + (f" | 跳过加密 {skip_enc}" if skip_enc else "")
                            + (f" | 失败 {fail_count}" if fail_count else "")
                            + f" | 总体积 {total_mb / 1024:.2f} GB | 总耗时 {dt:.1f}s",
                            f"Batch complete! Succeeded {ok_count}/{total}"
                            + (f" | Skipped encrypted {skip_enc}" if skip_enc else "")
                            + (f" | Failed {fail_count}" if fail_count else "")
                            + f" | Total {total_mb / 1024:.2f} GB | {dt:.1f}s",
                        ),
                        "ok",
                    )
                    self._log(
                        tr(
                            f"全部官方 .kspkg + .json 已自动安装至: {self.env.mods_dir}",
                            f"All official .kspkg + .json files installed to: {self.env.mods_dir}",
                        ),
                        "ok",
                    )
                    self._log(
                        tr(
                            "直接启动 Assetto Corsa EVO，即可在车库中挑选并驾驶这批转换车型！",
                            "Launch Assetto Corsa EVO to pick and drive the converted cars from the garage!",
                        ),
                        "ok",
                    )
            finally:
                self.is_converting = False
                btn_lbl = (
                    tr(
                        f"一键批量转换并安装 {len(self.selected_sources)} 辆车到 Assetto Corsa EVO",
                        f"Convert & Install {len(self.selected_sources)} Cars to Assetto Corsa EVO",
                    )
                    if len(self.selected_sources) > 1
                    else tr("一键转换并安装到 Assetto Corsa EVO", "Convert & Install to Assetto Corsa EVO")
                )
                self.root.after(0, lambda: self.convert_btn.configure(state=tk.NORMAL, text=btn_lbl))

        threading.Thread(target=worker, daemon=True).start()

    def _open_mods_dir(self) -> None:
        self.env.mods_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(self.env.mods_dir))

    def _launch_sdk(self) -> None:
        if launch_sdk_editor(self.env):
            self._log(tr(f"已启动官方 SDK: {self.env.sdk_editor_exe}", f"Launched official SDK: {self.env.sdk_editor_exe}"), "info")
        else:
            messagebox.showerror(
                tr("未找到官方 SDK", "Official SDK Not Found"),
                tr("未检测到 Steam 里的 Assetto Corsa EVO SDK。", "The Assetto Corsa EVO SDK was not found in Steam."),
            )

    def _open_installed_mods_dialog(self) -> None:
        win = tk.Toplevel(self.root)
        win.title(tr("已安装的 AC EVO Mods (Saved Games\\ACE\\mods)", "Installed AC EVO Mods (Saved Games\\ACE\\mods)"))
        win.geometry("740x520")
        win.configure(bg=BG_ROOT)

        self.env.mods_dir.mkdir(parents=True, exist_ok=True)
        hdr_var = tk.StringVar(value=f"{tr('目录', 'Folder')}: {self.env.mods_dir}")
        ttk.Label(win, textvariable=hdr_var, style="Sub.TLabel").pack(anchor=tk.W, padx=14, pady=(10, 6))

        lb = tk.Listbox(win, bg=BG_INPUT, fg=TEXT_MAIN, selectbackground=ACCENT_RED, font=("Consolas", 10), relief=tk.FLAT)
        lb.pack(fill=tk.BOTH, expand=True, padx=14, pady=4)

        def reload_list():
            lb.delete(0, tk.END)
            pkgs = sorted(self.env.mods_dir.glob("*.kspkg"))
            tot_mb = 0.0
            for idx, p in enumerate(pkgs, 1):
                mb = p.stat().st_size / (1024 * 1024)
                tot_mb += mb
                has_json = "✓ .json" if (p.with_suffix(".json")).is_file() else tr("✗ 缺.json", "✗ no .json")
                lb.insert(tk.END, f"{idx:02d}. {p.stem:<38s} {mb:6.1f} MB   [{has_json}]")
            hdr_var.set(
                tr(
                    f"已安装 {len(pkgs)} 辆 Mod（共 {tot_mb / 1024:.2f} GB）  |  目录: {self.env.mods_dir}",
                    f"{len(pkgs)} mods installed ({tot_mb / 1024:.2f} GB total)  |  Folder: {self.env.mods_dir}",
                )
            )

        def delete_selected():
            sel = lb.curselection()
            if not sel:
                return
            parts = lb.get(sel[0]).split()
            cid = parts[1] if len(parts) > 1 and parts[0].endswith(".") else parts[0]
            if not messagebox.askyesno(
                tr("确认删除", "Confirm Delete"),
                tr(f"确定从 AC EVO mods 目录删除 {cid}.kspkg（及配套 .json）吗？", f"Delete {cid}.kspkg (and its .json) from the AC EVO mods folder?"),
                parent=win,
            ):
                return
            (self.env.mods_dir / f"{cid}.kspkg").unlink(missing_ok=True)
            (self.env.mods_dir / f"{cid}.json").unlink(missing_ok=True)
            reload_list()

        btn_row = tk.Frame(win, bg=BG_ROOT, padx=14, pady=10)
        btn_row.pack(fill=tk.X)
        self._make_btn(btn_row, tr("删除选中 Mod", "Delete Selected Mod"), delete_selected).pack(side=tk.LEFT)
        self._make_btn(btn_row, tr("刷新", "Refresh"), reload_list).pack(side=tk.LEFT, padx=8)
        self._make_btn(btn_row, tr("关闭", "Close"), win.destroy).pack(side=tk.RIGHT)
        reload_list()


def launch_gui(initial_sources: Optional[List[Path]] = None) -> None:
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ac2evo.converter.gui")
        except Exception:
            pass
    root = tk.Tk()
    Ac2EvoApp(root, initial_sources=initial_sources)
    root.mainloop()
