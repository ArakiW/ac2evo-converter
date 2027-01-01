"""Standalone frozen-EXE entry point for AC2EVO_Converter.exe."""
from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path


def _show_fatal_error(msg: str) -> None:
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, "AC2EVO Converter Error", 0x10)
            return
        except Exception:
            pass
    print(msg, file=sys.stderr)


def main() -> int:
    # Guard against sys.stdout/sys.stderr being None in PyInstaller --windowed builds
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    try:
        args = sys.argv[1:]
        cli_cmds = {"convert", "convert-track", "track-hook", "doctor", "list-ac1", "list-tracks", "list-mods", "open-sdk", "studio", "-h", "--help"}
        if args and args[0].lower() in cli_cmds:
            from ac2evo.cli import main as cli_main

            return cli_main(args)

        use_legacy_tk = "--legacy-tk" in args
        filtered_args = []
        i = 0
        while i < len(args):
            if args[i] == "--legacy-tk":
                i += 1
                continue
            if args[i] == "--lang" and i + 1 < len(args):
                from ac2evo.i18n import set_lang
                set_lang(args[i + 1], persist=False)
                i += 2
                continue
            filtered_args.append(args[i])
            i += 1
        args = filtered_args
        if args and args[0].lower() == "gui":
            args = args[1:]

        init_sources = [Path(a) for a in args if Path(a).exists()]
        if use_legacy_tk:
            from ac2evo.gui import launch_gui
            launch_gui(initial_sources=init_sources or None)
            return 0

        from ac2evo.qt_studio import launch_qt_studio
        return launch_qt_studio(initial_sources=init_sources or None)
    except Exception:
        _show_fatal_error(f"AC2EVO Converter failed to start / 启动出错:\n\n{traceback.format_exc()}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
