from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

from sailwind_mod_sync import updater
from sailwind_mod_sync.game import bepinex, crossover, detect, launch, saves, wait_window
from sailwind_mod_sync.models import ReleaseAsset

APP_SECTION = r"[Software\\Wine\\AppDefaults\\Sailwind.exe\\DllOverrides] 1780000000"


@pytest.fixture
def bottle(tmp_path: Path, monkeypatch) -> crossover.Bottle:
    """A bottle with Steam and Sailwind, whose Z: drive reaches everything under tmp_path."""
    folder = tmp_path / "Bottles"
    bottle = crossover.Bottle(folder / "Steam Games")
    steam = bottle.path / "drive_c/Program Files (x86)/Steam"
    game = steam / "steamapps/common/Sailwind"
    game.mkdir(parents=True)
    (game / "Sailwind.exe").write_bytes(b"MZ")
    drives = {"C:": (bottle.path / "drive_c").resolve(), "Z:": tmp_path.resolve()}
    monkeypatch.setattr(crossover, "bottles_dir", lambda home=None: folder)
    monkeypatch.setattr(crossover.Bottle, "drives", lambda self: drives)
    monkeypatch.setattr(crossover, "crossover_tool", lambda name: Path("/CrossOver/bin") / name)
    monkeypatch.setattr(sys, "platform", "darwin")
    return bottle


def game_dir(bottle: crossover.Bottle) -> Path:
    return bottle.path / "drive_c/Program Files (x86)/Steam/steamapps/common/Sailwind"


def test_finds_sailwind_in_a_bottle(bottle) -> None:
    assert detect.detect_game_path() == game_dir(bottle)
    assert crossover.bottle_for_game(game_dir(bottle)) == bottle


def test_finds_sailwind_in_a_second_library_on_another_drive(bottle, tmp_path: Path) -> None:
    (game_dir(bottle) / "Sailwind.exe").unlink()
    other = tmp_path / "External/SteamLibrary/steamapps/common/Sailwind"
    other.mkdir(parents=True)
    (other / "Sailwind.exe").write_bytes(b"MZ")
    (bottle.steam_root() / "steamapps/libraryfolders.vdf").write_text(
        '"libraryfolders" { "0" { "path" "C:\\\\Program Files (x86)\\\\Steam" } '
        '"1" { "path" "Z:\\\\External\\\\SteamLibrary" } "2" { "path" "Q:\\\\Gone" } }',
        encoding="utf-8",
    )
    assert detect.detect_game_path() == other
    assert crossover.bottle_for_game(other) == bottle


def test_a_game_outside_every_bottle_is_reported(bottle, tmp_path: Path) -> None:
    with pytest.raises(crossover.CrossOverError, match="isn't in a CrossOver bottle"):
        crossover.bottle_for_game(tmp_path / "Elsewhere/Sailwind")


def test_doorstop_config_uses_the_bottles_paths(bottle, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        crossover, "path_for_game",
        lambda path, game: crossover.windows_path(path, crossover.bottle_for_game(game).drives()),
    )
    preloader = tmp_path / "Application Support/packs/a/BepInEx.Preloader.dll"
    search = tmp_path / "Application Support/packs/a/plugins/Coop"
    bepinex.write_doorstop_config(game_dir(bottle), preloader, dll_search_path=search)
    text = bepinex.read_doorstop_config(game_dir(bottle))
    assert "target_assembly = Z:\\Application Support\\packs\\a\\BepInEx.Preloader.dll\n" in text
    assert "dll_search_path_override = Z:\\Application Support\\packs\\a\\plugins\\Coop\n" in text


def test_windows_path_prefers_the_closest_drive_and_rejects_unreachable_ones(tmp_path: Path) -> None:
    drives = {"Z:": tmp_path.resolve(), "C:": (tmp_path / "drive_c").resolve()}
    assert crossover.windows_path(tmp_path / "drive_c/Steam", drives) == "C:\\Steam"
    with pytest.raises(crossover.CrossOverError, match="can't reach"):
        crossover.windows_path(tmp_path / "packs", {"C:": drives["C:"]})


@pytest.mark.skipif(os.name == "nt", reason="Windows can't hold a folder named c:")
def test_drives_come_from_dosdevices(tmp_path: Path) -> None:
    bottle = crossover.Bottle(tmp_path / "Steam")
    (bottle.path / "drive_c").mkdir(parents=True)
    devices = bottle.path / "dosdevices"
    devices.mkdir()
    (devices / "c:").symlink_to("../drive_c")
    (devices / "z:").symlink_to("/")
    (devices / "d::").symlink_to("/dev/null")
    (devices / "e:").symlink_to(tmp_path / "unplugged")
    assert bottle.drives() == {"C:": (bottle.path / "drive_c").resolve(), "Z:": Path("/")}


def test_bottles_dir_follows_crossovers_setting(tmp_path: Path) -> None:
    assert crossover.bottles_dir(tmp_path) == tmp_path / "Library/Application Support/CrossOver/Bottles"
    preferences = tmp_path / "Library/Preferences"
    preferences.mkdir(parents=True)
    moved = tmp_path / "External/Bottles"
    with (preferences / "com.codeweavers.CrossOver.plist").open("wb") as handle:
        plistlib.dump({"BottleDir": str(moved)}, handle)
    assert crossover.bottles_dir(tmp_path) == moved


def test_saves_come_from_the_most_recently_used_bottle(bottle) -> None:
    tail = Path("AppData/LocalLow/Raw Lion Workshop/Sailwind")
    current = bottle.path / "drive_c/users/crossover" / tail
    older = bottle.path.parent / "Old/drive_c/users/crossover" / tail
    for folder in (current, older):
        folder.mkdir(parents=True)
    os.utime(older, (1, 1))
    assert saves.default_player_data_dir() == current
    # The configured game decides, even when another bottle was used later.
    os.utime(older, None)
    os.utime(current, (1, 1))
    assert saves.default_player_data_dir() == older
    assert saves.default_player_data_dir(game_dir(bottle)) == current


def test_launch_starts_the_bottles_steam(bottle, monkeypatch) -> None:
    commands: list[list[str]] = []

    class _Process:
        def __init__(self, command, **kwargs):
            commands.append(command)

        def wait(self, timeout):
            return 0

    monkeypatch.setattr(crossover.subprocess, "Popen", _Process)
    launch.launch_vanilla(game_dir(bottle))
    assert commands == [[
        str(Path("/CrossOver/bin/cxstart")), "--bottle", "Steam Games", "--no-wait",
        "C:\\Program Files (x86)\\Steam\\steam.exe", "-applaunch", "1764530",
    ]]


def test_launch_reports_a_crossover_failure(bottle, monkeypatch) -> None:
    class _Process:
        def __init__(self, command, stdout, **kwargs):
            stdout.write(b"licence expired")

        def wait(self, timeout):
            return 3

    monkeypatch.setattr(crossover.subprocess, "Popen", _Process)
    with pytest.raises(crossover.CrossOverError, match="licence expired"):
        launch.launch_vanilla(game_dir(bottle))


@pytest.mark.parametrize("section", [APP_SECTION, r"[Software\\Wine\\DllOverrides] 1780000000"])
def test_saved_winhttp_setting_counts_for_sailwind_or_the_whole_bottle(bottle, section, monkeypatch) -> None:
    monkeypatch.setattr(crossover, "_run_reg", lambda *args: pytest.fail("no need to ask the bottle"))
    bottle.registry.write_text(f'WINE REGISTRY Version 2\n\n{section}\n"winhttp"="native,builtin"\n', encoding="utf-8")
    assert crossover.loads_mods(bottle)
    assert crossover.saved_winhttp_setting(bottle, sailwind_only=True) is (section == APP_SECTION)


def test_setting_goes_through_the_bottles_reg_command(bottle, monkeypatch) -> None:
    commands: list[list[str]] = []

    def run(command, **kwargs):
        commands.append(command[3:])
        assert kwargs["env"]["CX_BOTTLE_PATH"] == str(bottle.path.parent)
        added = any(earlier[1] == "add" for earlier in commands)
        if command[4] == "query" and added:
            kwargs["stdout"].write(b"winhttp REG_SZ native,builtin")
        return subprocess.CompletedProcess(command, 0 if added else 1)

    monkeypatch.setattr(crossover.subprocess, "run", run)
    key = r"HKCU\Software\Wine\AppDefaults\Sailwind.exe\DllOverrides"
    assert not crossover.loads_mods(bottle)
    crossover.set_winhttp_setting(bottle)
    # user.reg has not been written yet, but the running bottle knows.
    assert crossover.loads_mods(bottle)
    crossover.remove_winhttp_setting(bottle)
    assert commands == [
        ["reg", "query", key, "/v", "winhttp"],
        ["reg", "query", r"HKCU\Software\Wine\DllOverrides", "/v", "winhttp"],
        ["reg", "add", key, "/v", "winhttp", "/t", "REG_SZ", "/d", "native,builtin", "/f"],
        ["reg", "query", key, "/v", "winhttp"],
        ["reg", "delete", key, "/v", "winhttp", "/f"],
    ]


@pytest.mark.parametrize(("listing", "running"), [
    ("   00:09 C:\\Program Files (x86)\\Steam\\steamapps\\common\\Sailwind\\Sailwind.exe\n", True),
    ("01-02:03:04 /x/wineloader Z:\\Games\\sailwind.exe -popupwindow\n", True),
    ("   00:02 C:\\Steam\\Sailwind.exe\n", False),
    ("   10:00 /Applications/SailwindModSynchronizer.app/Contents/MacOS/SailwindModSynchronizer\n", False),
    ("   10:00 C:\\Steam\\steam.exe -applaunch 1764530\n00:01 /bin/ps\n", False),
])
def test_mac_process_listing(listing: str, running: bool) -> None:
    assert wait_window.mac_game_process_running(min_age=5, listing=listing) is running


def test_play_offers_the_crossover_setting(window, manager, bottle, monkeypatch) -> None:
    from sailwind_mod_sync.ui import main_window as module

    _app, window = window
    manager.config.game_path = str(game_dir(bottle))
    added: list[str] = []
    shown: list[str] = []
    ready = False

    class _Dialog:
        accepted, chose_setting, stop_reminding = True, True, False

        def __init__(self, name, parent):
            assert name == "Steam Games"

        def exec(self):
            return self.accepted

    monkeypatch.setattr(module, "CrossOverSettingDialog", _Dialog)
    monkeypatch.setattr(crossover, "loads_mods", lambda bottle: ready)
    monkeypatch.setattr(crossover, "set_winhttp_setting", lambda bottle: added.append(bottle.name))
    assert window._confirm_proton_launch_option()
    assert added == ["Steam Games"]
    _Dialog.chose_setting = False
    assert window._confirm_proton_launch_option()  # Play anyway
    _Dialog.accepted = False
    assert not window._confirm_proton_launch_option()  # Cancel

    def unreachable(bottle):
        raise crossover.CrossOverError("no answer")

    _Dialog.chose_setting = _Dialog.accepted = True
    with monkeypatch.context() as patch:
        patch.setattr(module.QMessageBox, "warning", lambda *args: shown.append(args[2]))
        patch.setattr(crossover, "set_winhttp_setting", unreachable)
        assert not window._confirm_proton_launch_option()  # the setting could not be added
        assert shown == ["no answer"]
        patch.setattr(crossover, "loads_mods", unreachable)
        assert window._confirm_proton_launch_option()  # a failed check doesn't stop Play
    ready = True
    assert window._confirm_proton_launch_option()
    assert added == ["Steam Games"]


def test_crossover_dialog_buttons() -> None:
    from PySide6.QtWidgets import QApplication
    from sailwind_mod_sync.ui.launch_option_dialog import CrossOverSettingDialog

    _app = QApplication.instance() or QApplication([])
    dialog = CrossOverSettingDialog("Steam")
    dialog.add_button.click()
    assert dialog.chose_setting and dialog.result()


def test_settings_can_remove_only_the_setting_for_sailwind(bottle, manager, monkeypatch) -> None:
    from PySide6.QtWidgets import QApplication
    from sailwind_mod_sync.ui.settings_dialog import SettingsDialog

    _app = QApplication.instance() or QApplication([])
    manager.config.game_path = str(game_dir(bottle))
    assert not hasattr(SettingsDialog(manager.config, manager.paths), "remove_crossover_setting")
    bottle.registry.write_text(f'{APP_SECTION}\n"winhttp"="native,builtin"\n', encoding="utf-8")
    assert SettingsDialog(manager.config, manager.paths).remove_crossover_setting.isEnabled()


def test_updates_keep_mac_and_windows_downloads_apart(monkeypatch) -> None:
    mac = ReleaseAsset(
        name="SailwindModSynchronizer-1.0-macos-intel.zip",
        download_url="https://github.com/foxyv/SailwindModSynchronizer/releases/download/v1/mac.zip",
    )
    assert updater.pick_update_asset([mac], windows=True) is None
    monkeypatch.setattr(sys, "platform", "darwin")
    assert updater.pick_update_asset([mac]) is None
