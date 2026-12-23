from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from sailwind_mod_sync import autostart


@pytest.fixture
def installed(tmp_path, monkeypatch):
    folder = tmp_path / "My Apps" / "Mod Sync"
    folder.mkdir(parents=True)
    monkeypatch.setattr(autostart, "install_dir", lambda: folder)
    return folder


@pytest.fixture
def linux(tmp_path, monkeypatch):
    monkeypatch.setattr(autostart, "on_windows", lambda: False)
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path / "config" / "autostart" / autostart.DESKTOP_FILE


def test_linux_entry_round_trips_with_and_without_tray(installed, linux) -> None:
    assert autostart.read_startup() == (False, False)

    autostart.set_startup(True, tray=True)
    text = linux.read_text(encoding="utf-8")
    assert 'Mod Sync' in text
    assert 'sailwind-mod-sync" "--tray"' in text
    assert autostart.read_startup() == (True, True)

    autostart.set_startup(True, tray=False)
    assert autostart.read_startup() == (True, False)

    autostart.set_startup(False, tray=False)
    assert not linux.exists()
    assert autostart.read_startup() == (False, False)


@pytest.mark.skipif(os.name != "nt", reason="Windows registry")
def test_windows_run_value_round_trips(installed, monkeypatch) -> None:
    monkeypatch.setattr("sys.platform", "win32")
    import winreg

    test_key = r"Software\SailwindModSynchronizerTests\Run"
    monkeypatch.setattr(autostart, "RUN_KEY", test_key)
    monkeypatch.setattr(sys, "executable", str(installed / "Sailwind Mod Sync.exe"))
    try:
        assert autostart.read_startup() == (False, False)
        autostart.set_startup(True, tray=True)
        assert autostart.read_startup() == (True, True)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_key) as key:
            value, _ = winreg.QueryValueEx(key, autostart.APP_NAME)
        assert value.startswith(f'"{installed / "Sailwind Mod Sync.exe"}"')
        autostart.set_startup(True, tray=False)
        assert autostart.read_startup() == (True, False)
        autostart.set_startup(False, tray=False)
        assert autostart.read_startup() == (False, False)
        autostart.set_startup(False, tray=False)
    finally:
        for key in (test_key, r"Software\SailwindModSynchronizerTests"):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            except OSError:
                pass


def test_source_checkout_cannot_start_at_sign_in(monkeypatch) -> None:
    monkeypatch.setattr(autostart, "install_dir", lambda: None)
    assert autostart.supported() is False


def test_tray_flag_is_read_from_arguments() -> None:
    assert autostart.started_in_tray(["app.exe", "--tray"]) is True
    assert autostart.started_in_tray(["app.exe"]) is False
    assert autostart.started_in_tray(["--tray"]) is False


def test_settings_writes_the_entry_only_when_it_changes(installed, linux, paths, monkeypatch) -> None:
    from PySide6.QtWidgets import QApplication

    from sailwind_mod_sync.config import AppConfig
    from sailwind_mod_sync.ui.settings_dialog import SettingsDialog

    QApplication.instance() or QApplication([])
    monkeypatch.setattr("sailwind_mod_sync.ui.settings_dialog.tray_available", lambda: True)
    writes: list[tuple[bool, bool]] = []
    real_set = autostart.set_startup
    monkeypatch.setattr(
        autostart, "set_startup", lambda enabled, *, tray: (writes.append((enabled, tray)), real_set(enabled, tray=tray))
    )

    dialog = SettingsDialog(AppConfig(use_tray=True), paths)
    assert not dialog.start_in_tray.isEnabled()
    dialog.apply_startup()
    assert writes == []

    dialog.start_at_sign_in.setChecked(True)
    assert dialog.start_in_tray.isEnabled()
    dialog.start_in_tray.setChecked(True)
    dialog.apply_startup()
    assert autostart.read_startup() == (True, True)

    # Turning the tray off means a sign-in start must show the window.
    dialog.use_tray.setChecked(False)
    assert not dialog.start_in_tray.isEnabled()
    dialog.apply_startup()
    assert autostart.read_startup() == (True, False)
    assert writes == [(True, True), (True, False)]


def test_tray_start_keeps_window_hidden_only_with_tray(window, monkeypatch) -> None:
    app, win = window
    win.show_at_launch(tray=True)
    assert win.isVisible()
    win.hide()

    monkeypatch.setattr("sailwind_mod_sync.ui.main_window.tray_available", lambda: True)
    win.manager.config.use_tray = True
    win._apply_tray_setting()
    try:
        win.show_at_launch(tray=True)
        assert not win.isVisible()
    finally:
        win.manager.config.use_tray = False
        win._apply_tray_setting()


def test_entry_for_a_moved_folder_counts_as_off(installed, linux, tmp_path, monkeypatch) -> None:
    autostart.set_startup(True, tray=True)
    assert autostart.read_startup() == (True, True)
    moved = tmp_path / "Moved"
    moved.mkdir()
    monkeypatch.setattr(autostart, "install_dir", lambda: moved)
    assert autostart.read_startup() == (False, False)
    autostart.set_startup(True, tray=False)
    assert autostart.read_startup() == (True, False)


def test_desktop_hidden_entry_counts_as_off(installed, linux) -> None:
    autostart.set_startup(True, tray=False)
    linux.write_text(linux.read_text(encoding="utf-8") + "Hidden=true\n", encoding="utf-8")
    assert autostart.read_startup() == (False, False)


def test_desktop_exec_round_trips_awkward_paths() -> None:
    command = ['/home/deck/100% "odd" $dir\\it`s/sailwind-mod-sync', "--tray"]
    exec_value = autostart._desktop_exec(command)
    assert "%%" in exec_value
    assert autostart._parse_desktop_exec(exec_value) == command
    assert autostart._parse_desktop_exec('"unbalanced') == ["unbalanced"]


@pytest.mark.skipif(os.name != "nt", reason="Windows registry")
def test_task_manager_disable_counts_as_off_until_ticked_again(installed, monkeypatch) -> None:
    monkeypatch.setattr("sys.platform", "win32")
    import winreg

    root = r"Software\SailwindModSynchronizerTests"
    run_key = root + r"\Run"
    approved_key = root + r"\StartupApproved"
    monkeypatch.setattr(autostart, "RUN_KEY", run_key)
    monkeypatch.setattr(autostart, "STARTUP_APPROVED_KEY", approved_key)
    monkeypatch.setattr(sys, "executable", str(installed / "Sailwind Mod Sync.exe"))
    try:
        autostart.set_startup(True, tray=False)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, approved_key) as key:
            winreg.SetValueEx(key, autostart.APP_NAME, 0, winreg.REG_BINARY, b"\x03" + b"\x00" * 11)
        assert autostart.read_startup() == (False, False)
        autostart.set_startup(True, tray=False)
        assert autostart.read_startup() == (True, False)
    finally:
        for key in (run_key, approved_key, root):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            except OSError:
                pass
