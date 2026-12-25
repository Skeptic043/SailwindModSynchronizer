from __future__ import annotations

import json
import zipfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from sailwind_mod_sync.config import AppConfig
from sailwind_mod_sync.http_util import HttpClient
from sailwind_mod_sync.manager import Manager
from sailwind_mod_sync.models import ModDetails, ModPack, PinnedMod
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
        assert not view.history_button.isEnabled()
        view.set_pack(ModPack(id="v", name="Voyage", mods=[PinnedMod(guid="com.example.compass", version="1.1.0")]), [])
        assert view.history_button.isEnabled()
        history_signals: list[str] = []
        view.history_requested.connect(lambda: history_signals.append("pack"))
        view.history_button.click()
        assert history_signals == ["pack"]
    finally:
        view.deleteLater()
    app.processEvents()
