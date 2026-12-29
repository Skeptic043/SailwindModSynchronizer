from __future__ import annotations

import json
import zipfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from sailwind_mod_sync.config import AppConfig
from sailwind_mod_sync.http_util import HttpClient
from sailwind_mod_sync.manager import Manager
from sailwind_mod_sync.models import CatalogEntry, ModDetails, ModPack, PinnedMod
from sailwind_mod_sync.packs.history import (
    MAX_PACK_HISTORY_ENTRIES,
    PackHistoryEntry,
    format_history_action,
    history_path,
    load_pack_history,
    record_pack_history,
)
from sailwind_mod_sync.paths import AppPaths
from sailwind_mod_sync.ui.mod_details_dialog import ModDetailsDialog
from sailwind_mod_sync.ui.pack_history_dialog import PackHistoryDialog
from sailwind_mod_sync.ui.pack_view import PackView


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _make_mod_zip(path: Path, folder: str, dll_name: str, payload: bytes = b"MZtest") -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"{folder}/{dll_name}", payload)
    return path


def test_pack_history_records_add_update_toggle_remove_and_stays_out_of_exports(tmp_path: Path) -> None:
    paths = AppPaths(tmp_path / "home")
    paths.ensure()
    manager = Manager(paths=paths, config=AppConfig(), http=HttpClient(token=""))
    pack = manager.packs.create("Voyage")

    zip1 = _make_mod_zip(tmp_path / "mod1.zip", "Compass", "Compass.dll", b"MZ1")
    zip2 = _make_mod_zip(tmp_path / "mod2.zip", "Compass", "Compass.dll", b"MZ2")
    manager.library.ingest_mod_zip("com.example.compass", "1.0.0", zip1, repo="", source_url="", version_raw="v1.0.0")
    manager.library.ingest_mod_zip("com.example.compass", "1.1.0", zip2, repo="", source_url="", version_raw="v1.1.0")

    manager.add_library_mod_to_pack(pack.id, "com.example.compass", "1.0.0")
    manager.set_mod_enabled(pack.id, "com.example.compass", False)
    manager.set_mod_enabled(pack.id, "com.example.compass", True)
    manager.add_library_mod_to_pack(pack.id, "com.example.compass", "1.1.0")
    manager.packs.remove_mod(pack.id, "com.example.compass", names={"com.example.compass": "Compass"})

    entries = manager.pack_history(pack.id)
    assert [entry.action for entry in entries] == ["removed", "updated", "enabled", "disabled", "added"]
    assert entries[0].from_version == "v1.1.0"
    assert entries[1].from_version == "v1.0.0" and entries[1].to_version == "v1.1.0"
    assert entries[4].to_version == "v1.0.0"
    assert format_history_action(entries[1]) == "Changed v1.0.0 → v1.1.0"

    # Filtering by GUID returns only that mod's events in this pack.
    other = manager.packs.create("Other")
    assert manager.pack_history(other.id) == []
    assert len(manager.pack_history(pack.id, guid="com.example.compass")) == 5
    assert manager.pack_history(pack.id, guid="com.example.other") == []

    # Shared JSON and bundle exports do not include history.json.
    exported_json = manager.packs.export_json(pack.id, tmp_path / "pack.json")
    assert "history" not in json.loads(exported_json.read_text(encoding="utf-8"))
    bundle = manager.packs.export_bundle(pack.id, tmp_path / "pack.zip", manager.library)
    with zipfile.ZipFile(bundle, "r") as zf:
        assert "history.json" not in zf.namelist()


def _manager_with_compass(tmp_path: Path) -> tuple[Manager, str]:
    paths = AppPaths(tmp_path / "home")
    paths.ensure()
    manager = Manager(paths=paths, config=AppConfig(), http=HttpClient(token=""))
    archive = _make_mod_zip(tmp_path / "mod.zip", "Compass", "Compass.dll")
    manager.library.ingest_mod_zip("local.compass", "1.0.0", archive, repo="", source_url="", version_raw="v1.0.0")
    pack = manager.packs.create("Voyage")
    manager.add_library_mod_to_pack(pack.id, "local.compass", "1.0.0")
    return manager, pack.id


def test_damaged_history_does_not_block_mod_changes(tmp_path: Path) -> None:
    manager, pack_id = _manager_with_compass(tmp_path)
    history_path(manager.packs.pack_dir(pack_id)).write_bytes(b"[\xff\xfe]")

    manager.set_mod_enabled(pack_id, "local.compass", False)

    assert manager.packs.get(pack_id).find_mod("local.compass").enabled is False
    assert [entry.action for entry in manager.pack_history(pack_id)] == ["disabled"]


def test_history_failure_does_not_roll_back_a_mod_change(tmp_path: Path, monkeypatch) -> None:
    manager, pack_id = _manager_with_compass(tmp_path)
    seen: list[bool] = []

    def fail(*_args) -> None:
        seen.append(manager.packs.get(pack_id).find_mod("local.compass").enabled)
        raise RuntimeError("history failed")

    monkeypatch.setattr(manager, "_record_pin_change_history", fail)
    try:
        manager.set_mod_enabled(pack_id, "local.compass", False)
    except RuntimeError:
        pass

    assert seen == [False]
    assert manager.packs.get(pack_id).find_mod("local.compass").enabled is False
    assert manager.packs.recovery_path(pack_id) is None


def test_removal_is_recorded_when_its_files_are_locked(tmp_path: Path, monkeypatch) -> None:
    manager, pack_id = _manager_with_compass(tmp_path)

    def locked(*_args) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr("sailwind_mod_sync.packs.instance.remove_plugin_folders", locked)
    try:
        manager.packs.remove_mod(pack_id, "local.compass")
    except PermissionError:
        pass

    assert manager.packs.get(pack_id).find_mod("local.compass") is None
    assert manager.pack_history(pack_id)[0].action == "removed"


def test_history_follows_a_mod_to_its_catalog_guid(tmp_path: Path) -> None:
    manager, pack_id = _manager_with_compass(tmp_path)
    entry = CatalogEntry(
        repo="https://github.com/example/compass", guids=["com.example.compass"],
        primary_guid="com.example.compass", name="Compass",
        latest_raw="v1.0.0", latest_version="1.0.0", available=True,
    )

    guid = manager.associate_mod("local.compass", "1.0.0", catalog_entry=entry, pack_id=pack_id)

    assert guid == "com.example.compass"
    assert [item.action for item in manager.pack_history(pack_id, guid=guid)] == ["added"]
    assert manager.pack_history(pack_id, guid="local.compass") == []


def test_pack_history_caps_entries(tmp_path: Path) -> None:
    pack_dir = tmp_path / "pack"
    pack_dir.mkdir()
    for index in range(MAX_PACK_HISTORY_ENTRIES + 25):
        record_pack_history(
            pack_dir,
            PackHistoryEntry(
                timestamp=f"2026-12-20T00:{index // 60:02d}:{index % 60:02d}+00:00",
                action="added",
                guid=f"com.example.mod{index}",
                mod_name=f"Mod {index}",
                to_version="1.0.0",
            ),
        )
    loaded = load_pack_history(pack_dir)
    assert len(loaded) == MAX_PACK_HISTORY_ENTRIES
    assert loaded[0].guid == f"com.example.mod{MAX_PACK_HISTORY_ENTRIES + 24}"
    assert history_path(pack_dir).is_file()


def test_pack_history_dialog_pack_view_and_mod_details_history_button() -> None:
    app = _app()
    entries = [
        PackHistoryEntry(
            timestamp="2026-12-20T12:30:00+00:00",
            action="updated",
            guid="com.example.compass",
            mod_name="Compass",
            from_version="1.0.0",
            to_version="1.1.0",
        ),
        PackHistoryEntry(
            timestamp="2026-12-19T10:00:00+00:00",
            action="disabled",
            guid="com.example.lantern",
            mod_name="Lantern",
            to_version="2.0.0",
        ),
    ]

    pack_dialog = PackHistoryDialog("Voyage", entries)
    try:
        assert pack_dialog.table.columnCount() == 4
        assert pack_dialog.table.rowCount() == 2
        assert pack_dialog.table.columnWidth(0) >= 165
        assert pack_dialog.width() >= 840
        assert pack_dialog.table.item(0, 1).text() == "Compass"
        assert pack_dialog.table.item(0, 2).text() == "Changed version"
        assert pack_dialog.table.item(0, 3).text() == "1.0.0 → 1.1.0"
        assert pack_dialog.table.item(1, 2).text() == "Disabled"
        assert pack_dialog.table.item(1, 3).text() == "2.0.0"

        # Clicking headers sorts by the chosen column.
        header = pack_dialog.table.horizontalHeader()
        assert header.sectionsClickable()
        header.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        assert pack_dialog.table.item(0, 1).text() == "Lantern"
        header.setSortIndicator(1, Qt.SortOrder.AscendingOrder)
        assert pack_dialog.table.item(0, 1).text() == "Compass"
        header.setSortIndicator(3, Qt.SortOrder.DescendingOrder)
        assert pack_dialog.table.item(0, 1).text() == "Lantern"

        pack_dialog._filter.setText("lantern")
        assert pack_dialog.table.rowCount() == 1
        assert pack_dialog.table.item(0, 1).text() == "Lantern"

        pack_dialog._filter.setText("sextant")
        assert pack_dialog.table.isHidden()
        assert pack_dialog.empty_label.text() == "No history matches the filter."
        pack_dialog._filter.clear()
        assert pack_dialog.table.rowCount() == 2
        assert pack_dialog.empty_label.isHidden()
    finally:
        pack_dialog.deleteLater()

    single_dialog = PackHistoryDialog("Voyage", entries[:1], mod_name="Compass")
    try:
        assert single_dialog.table.columnCount() == 3
        assert single_dialog.table.item(0, 1).text() == "Changed version"
        assert single_dialog.table.item(0, 2).text() == "1.0.0 → 1.1.0"
    finally:
        single_dialog.deleteLater()

    empty_dialog = PackHistoryDialog("Voyage", [], mod_name="Compass")
    try:
        assert empty_dialog.table.rowCount() == 0
        assert not empty_dialog.empty_label.isHidden()
    finally:
        empty_dialog.deleteLater()

    clicked: list[str] = []
    details = ModDetails(
        guid="com.example.compass",
        version="1.1.0",
        name="Compass",
        repo="",
        source_url="",
        filename="Compass.zip",
        sha256="",
        downloaded_at="",
        plugin_folders=["Compass"],
        size_bytes=0,
        installed_versions=["1.1.0"],
        catalog_latest=None,
        pack_pins=[("Voyage", "1.1.0")],
    )
    details_dialog = ModDetailsDialog(details, on_history=lambda: clicked.append("opened"))
    try:
        assert details_dialog.history_button is not None
        details_dialog.history_button.click()
        assert clicked == ["opened"]
    finally:
        details_dialog.deleteLater()

    view = PackView()
    try:
        view.set_pack(ModPack(id="v", name="Voyage", mods=[PinnedMod(guid="com.example.compass", version="1.1.0")]), [])

        # The row menu opens the history of its own mod.
        mod_signals: list[str] = []
        view.mod_history_requested.connect(mod_signals.append)
        menu = view._menu_for_guid("com.example.compass")
        next(action for action in menu.actions() if action.text() == "History").trigger()
        assert mod_signals == ["com.example.compass"]
    finally:
        view.deleteLater()
    app.processEvents()

def test_tools_actions_use_current_pack(window, monkeypatch):
    from sailwind_mod_sync.ui import main_window

    _, win = window
    calls = []
    monkeypatch.setattr(win, "_add_imported_dependencies", lambda pid, name, guids: calls.append((pid, guids)))
    monkeypatch.setattr(main_window.PackHistoryDialog, "exec", lambda dlg: calls.append(dlg.windowTitle()))
    pack = win.manager.packs.create("My Test Pack")
    win._reload_packs(select_id=pack.id)
    win._reload_views()
    tools = next(a.menu() for a in win.menuBar().actions() if a.text() == "Tools")
    actions = {a.text(): a for a in tools.actions()}
    check = actions["Check dependencies"]
    history = actions["Pack event history"]
    assert not check.isEnabled()
    history.trigger()
    assert "My Test Pack" in calls[0] and "Pack event history" in calls[0]
    win.manager.packs.upsert_mod(pack.id, PinnedMod("local", "1.0"))
    win._reload_views()
    check.trigger()
    assert calls[-1] == (pack.id, None)
    win._busy = True
    win._update_bulk_actions_availability()
    assert not history.isEnabled() and not check.isEnabled()
    win._busy = False
