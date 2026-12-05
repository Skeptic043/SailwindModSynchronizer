from __future__ import annotations

from pathlib import Path

import pytest

from sailwind_mod_sync.config import AppConfig, load_config, save_config
from sailwind_mod_sync.game.bepinex import (
    DOORSTOP_CONFIG,
    doorstop_config_text,
    pack_preloader,
    write_doorstop_config,
)
from sailwind_mod_sync.manager import Manager
from sailwind_mod_sync.paths import AppPaths


def _game(tmp_path: Path, *, doorstop: bool = True) -> Path:
    game = tmp_path / "Sailwind"
    game.mkdir()
    (game / "Sailwind.exe").write_bytes(b"exe")
    if doorstop:
        (game / "winhttp.dll").write_bytes(b"dll")
    return game


def _manager(tmp_path: Path, game: Path) -> Manager:
    paths = AppPaths(tmp_path / "data")
    return Manager(paths=paths, config=AppConfig(game_path=str(game)))


def _prepared_pack(manager: Manager, name: str) -> str:
    """A pack whose BepInEx preloader exists, as prepare_pack would leave it."""
    pack = manager.packs.create(name)
    preloader = pack_preloader(manager.packs.instance_dir(pack.id))
    preloader.parent.mkdir(parents=True, exist_ok=True)
    preloader.write_bytes(b"preloader")
    return pack.id


def _config_text(game: Path) -> str:
    return (game / DOORSTOP_CONFIG).read_text(encoding="utf-8")


def test_doorstop_text_is_what_gets_written(tmp_path: Path) -> None:
    preloader = tmp_path / "BepInEx.Preloader.dll"
    search = tmp_path / "coop"
    write_doorstop_config(tmp_path, preloader, dll_search_path=search)
    assert _config_text(tmp_path) == doorstop_config_text(preloader, search)


def test_config_round_trips_installed_pack(tmp_path: Path) -> None:
    paths = AppPaths(tmp_path / "data")
    save_config(paths, AppConfig(installed_pack_id="my-pack"))
    assert load_config(paths).installed_pack_id == "my-pack"


def test_install_refuses_while_sailwind_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    game = _game(tmp_path)
    manager = _manager(tmp_path, game)
    pack_id = _prepared_pack(manager, "Dizzy")
    monkeypatch.setattr(manager, "_sailwind_running", lambda: True)
    with pytest.raises(RuntimeError, match="Close Sailwind"):
        manager.install_pack(pack_id)
    assert manager.config.installed_pack_id == ""


def test_install_points_game_at_pack_without_launching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    game = _game(tmp_path)
    manager = _manager(tmp_path, game)
    pack_id = _prepared_pack(manager, "Dizzy")
    monkeypatch.setattr(manager, "_sailwind_running", lambda: False)
    monkeypatch.setattr(manager, "prepare_pack", lambda pid, **kw: pack_preloader(manager.packs.instance_dir(pid)))
    monkeypatch.setattr(manager, "missing_mods", lambda pack: [])
    launched = []
    monkeypatch.setattr(manager, "play", lambda *a, **kw: launched.append(a))
    manager.install_pack(pack_id)
    assert manager.config.installed_pack_id == pack_id
    text = _config_text(game)
    assert "enabled = true" in text
    assert str(pack_preloader(manager.packs.instance_dir(pack_id))) in text
    assert launched == []


def test_install_names_missing_mods(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    game = _game(tmp_path)
    manager = _manager(tmp_path, game)
    pack_id = _prepared_pack(manager, "Dizzy")
    monkeypatch.setattr(manager, "_sailwind_running", lambda: False)
    monkeypatch.setattr(manager, "prepare_pack", lambda pid, **kw: pack_preloader(manager.packs.instance_dir(pid)))
    gone = type("Mod", (), {"guid": "com.example.gone"})()
    monkeypatch.setattr(manager, "missing_mods", lambda pack: [gone])
    with pytest.raises(RuntimeError, match="com.example.gone"):
        manager.install_pack(pack_id)
    assert manager.config.installed_pack_id == ""


def test_uninstall_turns_mods_off_and_keeps_files(tmp_path: Path) -> None:
    game = _game(tmp_path)
    manager = _manager(tmp_path, game)
    pack_id = _prepared_pack(manager, "Dizzy")
    manager.config.installed_pack_id = pack_id
    write_doorstop_config(game, pack_preloader(manager.packs.instance_dir(pack_id)))
    manager.uninstall_pack()
    assert "enabled = false" in _config_text(game)
    assert manager.config.installed_pack_id == ""
    assert manager.packs.exists(pack_id)


def test_restore_puts_installed_pack_back_after_another_play(tmp_path: Path) -> None:
    game = _game(tmp_path)
    manager = _manager(tmp_path, game)
    installed = _prepared_pack(manager, "Installed")
    played = _prepared_pack(manager, "Played")
    manager.config.installed_pack_id = installed
    write_doorstop_config(game, pack_preloader(manager.packs.instance_dir(played)))
    assert manager.restore_installed_config() is True
    assert str(pack_preloader(manager.packs.instance_dir(installed))) in _config_text(game)
    assert manager.config.installed_pack_id == installed


def test_restore_does_nothing_without_install(tmp_path: Path) -> None:
    game = _game(tmp_path)
    manager = _manager(tmp_path, game)
    assert manager.restore_installed_config() is False
    assert not (game / DOORSTOP_CONFIG).exists()


def test_deleting_installed_pack_uninstalls_it(tmp_path: Path) -> None:
    game = _game(tmp_path)
    manager = _manager(tmp_path, game)
    pack_id = _prepared_pack(manager, "Dizzy")
    manager.config.installed_pack_id = pack_id
    manager.on_pack_deleted(pack_id)
    assert manager.config.installed_pack_id == ""
    assert "enabled = false" in _config_text(game)


def test_deleting_other_pack_keeps_install(tmp_path: Path) -> None:
    game = _game(tmp_path)
    manager = _manager(tmp_path, game)
    installed = _prepared_pack(manager, "Installed")
    other = _prepared_pack(manager, "Other")
    manager.config.installed_pack_id = installed
    manager.on_pack_deleted(other)
    assert manager.config.installed_pack_id == installed


def test_startup_check_repairs_changed_config(tmp_path: Path) -> None:
    game = _game(tmp_path)
    manager = _manager(tmp_path, game)
    pack_id = _prepared_pack(manager, "Dizzy")
    manager.config.installed_pack_id = pack_id
    write_doorstop_config(game, pack_preloader(manager.packs.instance_dir(pack_id)))
    assert manager.check_installed_config() is None
    write_doorstop_config(game, enabled=False)
    message = manager.check_installed_config()
    assert message and "Restored Dizzy" in message
    assert str(pack_preloader(manager.packs.instance_dir(pack_id))) in _config_text(game)


def test_startup_check_reports_missing_doorstop(tmp_path: Path) -> None:
    game = _game(tmp_path, doorstop=False)
    manager = _manager(tmp_path, game)
    pack_id = _prepared_pack(manager, "Dizzy")
    manager.config.installed_pack_id = pack_id
    assert "Doorstop is missing" in (manager.check_installed_config() or "")


def test_startup_check_clears_install_for_deleted_pack(tmp_path: Path) -> None:
    game = _game(tmp_path)
    manager = _manager(tmp_path, game)
    manager.config.installed_pack_id = "gone-pack"
    assert "was deleted" in (manager.check_installed_config() or "")
    assert manager.config.installed_pack_id == ""


def test_launch_installed_requires_an_install(tmp_path: Path) -> None:
    game = _game(tmp_path)
    manager = _manager(tmp_path, game)
    with pytest.raises(RuntimeError, match="No modpack is installed"):
        manager.launch_installed_pack()
