from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field

from sailwind_mod_sync.fileutil import atomic_write_json
from sailwind_mod_sync.paths import AppPaths

TEXT_SCALES = (100, 115, 130, 150, 175, 200)
DEFAULT_TEXT_SCALE = 100
CONTRAST_MODES = ("standard", "alternating", "high")
DEFAULT_CONTRAST_MODE = "standard"


@dataclass
class AppConfig:
    game_path: str = ""
    github_token: str = ""
    last_pack_id: str = ""
    installed_pack_id: str = ""
    warn_missing_mods: bool = True
    warn_proton_launch_option: bool = True
    check_for_updates: bool = True
    auto_scan_mods: bool = True
    prerelease_updates: bool = False
    update_all_packs: bool = False
    auto_refresh_catalog: bool = True
    use_tray: bool = False
    show_readme: bool = True
    text_scale: int = DEFAULT_TEXT_SCALE
    contrast_mode: str = DEFAULT_CONTRAST_MODE
    last_update_check: str = ""
    last_catalog_refresh: str = ""
    skipped_update_version: str = ""
    hidden_catalog_mods: list[str] = field(default_factory=list)
    catalog_sources_restored: bool = False

    def token(self) -> str:
        return self.github_token.strip() or os.environ.get("GITHUB_TOKEN", "").strip()


def load_config(paths: AppPaths) -> AppConfig:
    path = paths.config_file
    if not path.exists():
        return AppConfig()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return AppConfig()
    if not isinstance(data, dict):
        return AppConfig()
    return AppConfig(
        game_path=str(data.get("game_path") or ""),
        github_token=str(data.get("github_token") or ""),
        last_pack_id=str(data.get("last_pack_id") or ""),
        installed_pack_id=str(data.get("installed_pack_id") or ""),
        warn_missing_mods=_as_bool(data.get("warn_missing_mods"), True),
        warn_proton_launch_option=_as_bool(data.get("warn_proton_launch_option"), True),
        check_for_updates=_as_bool(data.get("check_for_updates"), True),
        auto_scan_mods=_as_bool(data.get("auto_scan_mods"), True),
        prerelease_updates=_as_bool(data.get("prerelease_updates"), False),
        update_all_packs=_as_bool(data.get("update_all_packs"), False),
        auto_refresh_catalog=_as_bool(data.get("auto_refresh_catalog"), True),
        use_tray=_as_bool(data.get("use_tray"), False),
        show_readme=_as_bool(data.get("show_readme"), True),
        text_scale=normalize_text_scale(data.get("text_scale")),
        contrast_mode=normalize_contrast_mode(data.get("contrast_mode")),
        last_update_check=str(data.get("last_update_check") or ""),
        last_catalog_refresh=str(data.get("last_catalog_refresh") or ""),
        skipped_update_version=str(data.get("skipped_update_version") or ""),
        hidden_catalog_mods=_as_str_list(data.get("hidden_catalog_mods")),
        catalog_sources_restored=_as_bool(data.get("catalog_sources_restored"), False),
    )


def save_config(paths: AppPaths, config: AppConfig) -> None:
    paths.ensure()
    payload = asdict(config)
    atomic_write_json(paths.config_file, payload)


def _as_str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    items: list[str] = []
    seen: set[str] = set()
    for entry in value:
        text = str(entry).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        items.append(text)
    return items


def _as_bool(value: object, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def normalize_text_scale(value: object) -> int:
    if isinstance(value, bool) or value is None:
        return DEFAULT_TEXT_SCALE
    try:
        number = float(value)
    except (TypeError, ValueError):
        return DEFAULT_TEXT_SCALE
    if not (number > 0 and number < 1000):
        return DEFAULT_TEXT_SCALE
    return min(TEXT_SCALES, key=lambda preset: (abs(preset - number), preset))


def normalize_contrast_mode(value: object) -> str:
    if not isinstance(value, str):
        return DEFAULT_CONTRAST_MODE
    text = value.strip().lower()
    return text if text in CONTRAST_MODES else DEFAULT_CONTRAST_MODE
