"""Bilingual localization (Chinese / English) for ac2evo Studio & legacy GUI.

Automatically selects the OS UI language on first launch (`zh` on Chinese Windows,
`en` everywhere else) and persists user overrides to `%LOCALAPPDATA%\\ac2evo\\settings.json`.
"""
from __future__ import annotations

import json
import locale
import os
from pathlib import Path
from typing import Dict, Optional

SUPPORTED_LANGS = ("zh", "en")


def _settings_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ac2evo"
    return base / "settings.json"


def detect_system_lang() -> str:
    """Detect whether the current Windows/OS UI language is Chinese (`zh`) or default to English (`en`)."""
    env_override = (os.environ.get("AC2EVO_LANG") or "").strip().lower()
    if env_override.startswith("zh"):
        return "zh"
    if env_override.startswith("en"):
        return "en"

    if os.name == "nt":
        try:
            import ctypes

            lang_id = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
            # Primary language ID 0x04 = LANG_CHINESE (Simplified/Traditional)
            if (lang_id & 0x3FF) == 0x04:
                return "zh"
            return "en"
        except Exception:
            pass

    try:
        loc = (locale.getlocale()[0] or "").lower()
        if loc.startswith("zh") or "chinese" in loc:
            return "zh"
    except Exception:
        pass
    return "en"


def _load_saved_lang() -> Optional[str]:
    try:
        p = _settings_path()
        if p.is_file():
            obj = json.loads(p.read_text(encoding="utf-8"))
            lang = str(obj.get("lang") or "").strip().lower()
            if lang in SUPPORTED_LANGS:
                return lang
    except Exception:
        pass
    return None


def _save_lang(lang: str) -> None:
    try:
        p = _settings_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        obj: Dict = {}
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    obj = loaded
            except Exception:
                obj = {}
        obj["lang"] = lang
        p.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


_CURRENT_LANG: str = _load_saved_lang() or detect_system_lang()


def get_lang() -> str:
    return _CURRENT_LANG


def set_lang(lang: str, persist: bool = True) -> str:
    global _CURRENT_LANG
    norm = "zh" if str(lang).strip().lower().startswith("zh") else "en"
    _CURRENT_LANG = norm
    if persist:
        _save_lang(norm)
    return _CURRENT_LANG


def tr(zh: str, en: str) -> str:
    """Return the localized string for the active language."""
    return zh if _CURRENT_LANG == "zh" else en
