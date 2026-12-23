from __future__ import annotations

import shutil
import sys
from pathlib import Path

DOORSTOP_DLL = "winhttp.dll"
DOORSTOP_CONFIG = "doorstop_config.ini"
DOORSTOP_VERSION = ".doorstop_version"


def doorstop_installed(game_dir: Path) -> bool:
    return (game_dir / DOORSTOP_DLL).exists()


def install_doorstop(
    game_dir: Path,
    bepinex_extracted: Path,
    preloader: Path | None = None,
    dll_search_path: Path | None = None,
) -> None:
    src_dll = bepinex_extracted / DOORSTOP_DLL
    if not src_dll.exists():
        raise FileNotFoundError(f"{DOORSTOP_DLL} missing from BepInExPack at {bepinex_extracted}")
    shutil.copy2(src_dll, game_dir / DOORSTOP_DLL)
    version_src = bepinex_extracted / DOORSTOP_VERSION
    if version_src.exists():
        shutil.copy2(version_src, game_dir / DOORSTOP_VERSION)
    write_doorstop_config(game_dir, preloader, dll_search_path=dll_search_path)


def pack_preloader(instance_dir: Path) -> Path:
    """Where a pack's BepInEx preloader lives, matching ensure_instance_bepinex."""
    return instance_dir / "BepInEx" / "core" / "BepInEx.Preloader.dll"


def _path_for_game(path: Path, game_dir: Path | None) -> str:
    """The path as Doorstop reads it. On a Mac, Doorstop runs in a CrossOver bottle with Windows drives."""
    if sys.platform == "darwin" and game_dir is not None:
        from sailwind_mod_sync.game import crossover

        return crossover.path_for_game(path, game_dir)
    return str(path)


def doorstop_config_text(
    preloader: Path | None = None,
    dll_search_path: Path | None = None,
    enabled: bool = True,
    game_dir: Path | None = None,
) -> str:
    target = _path_for_game(preloader, game_dir) if preloader else r"BepInEx\core\BepInEx.Preloader.dll"
    override = _path_for_game(dll_search_path, game_dir) if dll_search_path is not None else ""
    return (
        "[General]\n"
        f"enabled = {'true' if enabled else 'false'}\n"
        f"target_assembly = {target}\n"
        "redirect_output_log = false\n"
        "ignore_disable_switch = false\n"
        "\n"
        "[UnityMono]\n"
        f"dll_search_path_override = {override}\n"
        "debug_enabled = false\n"
    )


def write_doorstop_config(
    game_dir: Path,
    preloader: Path | None = None,
    dll_search_path: Path | None = None,
    enabled: bool = True,
) -> None:
    content = doorstop_config_text(preloader, dll_search_path, enabled, game_dir)
    (game_dir / DOORSTOP_CONFIG).write_text(content, encoding="utf-8")


def read_doorstop_config(game_dir: Path) -> str:
    path = game_dir / DOORSTOP_CONFIG
    return path.read_text(encoding="utf-8") if path.exists() else ""
