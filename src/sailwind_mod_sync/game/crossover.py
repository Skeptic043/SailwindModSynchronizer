"""Sailwind on a Mac: the Windows game in a CrossOver bottle, managed from outside it.

A bottle is a Wine prefix: ``drive_c`` holds its Windows files, ``dosdevices`` maps its drive
letters to Mac folders and ``user.reg`` stores its settings.
"""
from __future__ import annotations

import logging
import os
import plistlib
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from sailwind_mod_sync.constants import GAME_EXE_NAME, STEAM_APP_ID

log = logging.getLogger(__name__)

STEAM_FOLDERS = ("Program Files (x86)/Steam", "Program Files/Steam")
OVERRIDES_KEY = rf"Software\Wine\AppDefaults\{GAME_EXE_NAME}\DllOverrides"
BOTTLE_OVERRIDES_KEY = r"Software\Wine\DllOverrides"
LAUNCH_WAIT_SECONDS = 15
QUERY_WAIT_SECONDS = 30
CHANGE_WAIT_SECONDS = 90


class CrossOverError(RuntimeError):
    pass


@dataclass(frozen=True)
class Bottle:
    path: Path

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def registry(self) -> Path:
        return self.path / "user.reg"

    def drives(self) -> dict[str, Path]:
        """The Mac folder behind each drive letter."""
        drives = {"C:": self.path / "drive_c"}
        try:
            links = list((self.path / "dosdevices").iterdir())
        except OSError:
            links = []
        for link in links:
            # "c:" is a drive; "c::" and "com1" are devices.
            if re.fullmatch(r"[a-z]:", link.name, re.IGNORECASE) and link.is_dir():
                drives[link.name.upper()] = link
        return {letter: folder.resolve() for letter, folder in drives.items()}

    def steam_root(self) -> Path | None:
        for relative in STEAM_FOLDERS:
            root = self.path / "drive_c" / relative
            if root.is_dir():
                return root
        return None

    def steam_libraries(self) -> list[Path]:
        """Every Steam library in this bottle, as Mac folders."""
        from sailwind_mod_sync.game.detect import parse_libraries_file

        root = self.steam_root()
        if root is None:
            return []
        drives = self.drives()
        libraries = [root]
        for folder in ("steamapps", "config"):
            for listed in parse_libraries_file(root / folder / "libraryfolders.vdf"):
                library = mac_path(str(listed), drives)
                if library is not None and library.resolve() not in {known.resolve() for known in libraries}:
                    libraries.append(library)
        return libraries

    def saves_dirs(self) -> list[Path]:
        from sailwind_mod_sync.game.saves import SAVES_COMPANY, SAVES_PRODUCT

        users = self.path / "drive_c" / "users"
        try:
            homes = sorted(users.iterdir())
        except OSError:
            return []
        return [
            home / "AppData" / "LocalLow" / SAVES_COMPANY / SAVES_PRODUCT
            for home in homes
            if home.is_dir() and home.name.lower() != "public"
        ]

    def holds(self, folder: Path) -> bool:
        """True when ``folder`` is inside the bottle or in one of its Steam libraries."""
        folder = folder.resolve()
        roots = [self.path / "drive_c", *self.steam_libraries()]
        return any(folder.is_relative_to(root.resolve()) for root in roots)


def mac_path(windows: str, drives: dict[str, Path]) -> Path | None:
    """The Mac folder for a bottle's ``C:\\...`` path, or None when its drive isn't mapped."""
    folder = drives.get(windows[:2].upper())
    if folder is None:
        return None
    return folder.joinpath(*(part for part in re.split(r"[\\/]+", windows[2:]) if part))


def windows_path(path: Path, drives: dict[str, Path]) -> str:
    """How programs in a bottle see a Mac path, through the drive that reaches it most directly."""
    path = path.resolve()
    reachable = [(letter, folder) for letter, folder in drives.items() if path.is_relative_to(folder)]
    if not reachable:
        raise CrossOverError(f"CrossOver can't reach {path}. Add a drive for that folder in the bottle's Wine Configuration.")
    letter, folder = max(reachable, key=lambda drive: len(drive[1].parts))
    return letter + "\\" + "\\".join(path.relative_to(folder).parts)


def bottles_dir(home: Path | None = None) -> Path:
    """CrossOver's bottle folder, including one moved with its BottleDir setting."""
    home = home or Path.home()
    try:
        with (home / "Library/Preferences/com.codeweavers.CrossOver.plist").open("rb") as handle:
            moved = plistlib.load(handle).get("BottleDir")
    except (OSError, ValueError, plistlib.InvalidFileException):
        moved = None
    if isinstance(moved, str) and moved.strip():
        return Path(moved).expanduser()
    return home / "Library/Application Support/CrossOver/Bottles"


def bottles(folder: Path | None = None) -> list[Bottle]:
    try:
        entries = sorted((folder or bottles_dir()).iterdir())
    except OSError:
        return []
    return [Bottle(entry) for entry in entries if (entry / "drive_c").is_dir()]


def steam_libraries() -> list[Path]:
    return [library for bottle in bottles() for library in bottle.steam_libraries()]


def bottle_for_game(game_dir: Path) -> Bottle:
    for bottle in bottles():
        if bottle.holds(game_dir):
            return bottle
    raise CrossOverError(f"{game_dir} isn't in a CrossOver bottle. Set the Sailwind folder in Settings.")


def path_for_game(path: Path, game_dir: Path) -> str:
    """A Mac path as Sailwind sees it, for files the game reads."""
    return windows_path(path, bottle_for_game(game_dir).drives())


def saves_dir(game_dir: Path | None = None) -> Path | None:
    """The save folder in the game's bottle, or the most recently used one when the game isn't known."""
    searched = bottles()
    if game_dir is not None:
        try:
            searched = [bottle_for_game(game_dir)]
        except CrossOverError:
            pass
    folders = [folder for bottle in searched for folder in bottle.saves_dirs()]
    found = [folder for folder in folders if folder.is_dir()]
    if found:
        return max(found, key=lambda folder: folder.stat().st_mtime)
    return folders[0] if folders else None


def crossover_tool(name: str) -> Path:
    for applications in (Path("/Applications"), Path.home() / "Applications"):
        tool = applications / "CrossOver.app/Contents/SharedSupport/CrossOver/bin" / name
        if tool.is_file():
            return tool
    raise CrossOverError("CrossOver wasn't found. Move it to your Applications folder and try again.")


def _environment(bottle: Bottle) -> dict[str, str]:
    """CrossOver's tools look for the bottle here, which matters when the bottle folder was moved."""
    return {**os.environ, "CX_BOTTLE_PATH": str(bottle.path.parent)}


def launch_command(bottle: Bottle) -> list[str]:
    root = bottle.steam_root()
    if root is None:
        raise CrossOverError(f"Steam wasn't found in the CrossOver bottle {bottle.name}.")
    steam = windows_path(root, bottle.drives()) + r"\steam.exe"
    return [
        str(crossover_tool("cxstart")), "--bottle", bottle.name, "--no-wait",
        steam, "-applaunch", STEAM_APP_ID,
    ]


def launch(game_dir: Path) -> None:
    """Start Sailwind through the Steam in its bottle."""
    bottle = bottle_for_game(game_dir)
    command = launch_command(bottle)
    log.info("Starting Sailwind in the CrossOver bottle %s", bottle.name)
    # A file rather than a pipe: Steam inherits the output and would hold a pipe open.
    with tempfile.TemporaryFile() as output:
        try:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=output, stderr=output, start_new_session=True,
                env=_environment(bottle),
            )
        except OSError as exc:
            raise CrossOverError(f"Could not start CrossOver: {exc}") from exc
        try:
            code = process.wait(timeout=LAUNCH_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            return  # still starting the bottle
        if code != 0:
            output.seek(0)
            detail = output.read().decode("utf-8", errors="replace").strip()
            raise CrossOverError(f"CrossOver could not start Sailwind (exit code {code}). {detail}".strip())


# --- winhttp setting ------------------------------------------------------------------
#
# Steam usually keeps the bottle running. Wine then holds the registry in memory and writes
# user.reg over any outside edit, so changes go through the bottle's own reg command.


def _run_reg(bottle: Bottle, *args: str, timeout: float) -> tuple[int, str]:
    """Run reg in the bottle and return its exit code and output."""
    command = [str(crossover_tool("wine")), "--bottle", bottle.name, "reg", *args]
    # A file rather than a pipe: a bottle that reg has to start keeps the output open after reg is done.
    with tempfile.TemporaryFile() as output:
        try:
            result = subprocess.run(
                command, stdin=subprocess.DEVNULL, stdout=output, stderr=output, timeout=timeout,
                env=_environment(bottle),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CrossOverError(f"Could not reach the CrossOver bottle {bottle.name}: {exc}") from exc
        output.seek(0)
        return result.returncode, output.read().decode("utf-8", errors="replace").strip()


def _change_setting(bottle: Bottle, *args: str) -> None:
    code, detail = _run_reg(bottle, *args, timeout=CHANGE_WAIT_SECONDS)
    if code != 0:
        raise CrossOverError(f"Could not change the CrossOver bottle {bottle.name}. {detail}".strip())


def saved_winhttp_setting(bottle: Bottle, *, sailwind_only: bool = False) -> bool:
    """True when user.reg tells Wine to load Doorstop's winhttp.dll, for Sailwind or the whole bottle."""
    from sailwind_mod_sync.game.proton import PREFIX_SECTION, registry_has_winhttp_override

    try:
        text = bottle.registry.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    sections = ["[" + OVERRIDES_KEY.replace("\\", "\\\\") + "]"]
    if not sailwind_only:
        sections.append(PREFIX_SECTION)
    return any(registry_has_winhttp_override(text, section) for section in sections)


def loads_mods(bottle: Bottle) -> bool:
    if saved_winhttp_setting(bottle):
        return True
    # A running bottle writes user.reg late, so ask it before saying the setting is missing.
    for key in (OVERRIDES_KEY, BOTTLE_OVERRIDES_KEY):
        code, output = _run_reg(bottle, "query", "HKCU\\" + key, "/v", "winhttp", timeout=QUERY_WAIT_SECONDS)
        if code == 0 and "native" in output.lower():
            return True
    return False


def set_winhttp_setting(bottle: Bottle) -> None:
    _change_setting(bottle, "add", "HKCU\\" + OVERRIDES_KEY, "/v", "winhttp", "/t", "REG_SZ", "/d", "native,builtin", "/f")


def remove_winhttp_setting(bottle: Bottle) -> None:
    _change_setting(bottle, "delete", "HKCU\\" + OVERRIDES_KEY, "/v", "winhttp", "/f")
