from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMenu, QTableWidget

from sailwind_mod_sync.catalog.custom import load_custom_catalog, save_custom_catalog
from sailwind_mod_sync.catalog.github import cached_release_size, release_download_size
from sailwind_mod_sync.catalog.mvc import build_catalog
from sailwind_mod_sync.catalog.scanned import apply_scanned_versions, load_scanned_versions, store_scanned_versions
from sailwind_mod_sync.models import CatalogEntry, ModPack, ReleaseAsset, RemoteRelease
from sailwind_mod_sync.paths import AppPaths
from sailwind_mod_sync.ui.catalog_view import CatalogView, SIZE_COLUMN


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _entry(name: str, *, size: int = 0) -> CatalogEntry:
    return CatalogEntry(
        repo=f"https://github.com/example/{name}",
        guids=[f"com.example.{name}"],
        primary_guid=f"com.example.{name}",
        name=name.title(),
        latest_raw="v1.0.0",
        latest_version="1.0.0",
        available=True,
        download_size=size,
    )


def test_release_download_size_uses_asset_selection_and_hints() -> None:
    release = RemoteRelease(
        tag="v1.2.0",
        name="v1.2.0",
        assets=[
            ReleaseAsset(name="uuvr-il2cpp.zip", download_url="https://example.invalid/il2cpp.zip", size=900_000),
            ReleaseAsset(name="uuvr-mono-legacy.zip", download_url="https://example.invalid/mono.zip", size=450_000),
        ],
    )
    assert release_download_size(release, "raicuparta.uuvr-legacy", "https://github.com/Raicuparta/uuvr", ("uuvr-mono-legacy",)) == 450_000
    assert release_download_size(RemoteRelease(tag="v1.0.0", name="v1.0.0", assets=[]), "com.example.a", "https://github.com/a/b") == 0


def test_size_uses_the_file_picked_by_plugin_folder(tmp_path: Path) -> None:
    """Installing also picks a release file by plugin folder, so the size must be that file's."""
    paths = AppPaths(tmp_path)
    paths.ensure()
    paths.release_index_file.write_text(
        json.dumps({
            "schema_version": 1,
            "generated_at": "2026-12-20T00:00:00Z",
            "repos": {
                "https://github.com/example/bundle": {
                    "checked_at": "2026-12-20T00:00:00Z",
                    "stable": {
                        "tag": "v1.0.0",
                        "name": "v1.0.0",
                        "assets": [
                            {"name": "Other.zip", "download_url": "https://example.invalid/o.zip", "size": 100},
                            {"name": "Lantern.zip", "download_url": "https://example.invalid/l.zip", "size": 200},
                        ],
                    },
                    "prerelease": None,
                }
            },
        }),
        encoding="utf-8",
    )
    entry = _entry("bundle")
    entry.plugin_folders = ["Lantern"]

    assert build_catalog(paths, [entry], [])[0].download_size == 200


def test_scanned_and_custom_persist_download_size_and_build_catalog_falls_back_to_cache(tmp_path: Path) -> None:
    paths = AppPaths(tmp_path)
    paths.ensure()

    # Scanned versions round-trip download_size.
    entry = _entry("alpha", size=2_621_440)
    store_scanned_versions(paths, [entry])
    scanned = load_scanned_versions(paths)
    applied = apply_scanned_versions([_entry("alpha", size=0)], scanned)
    assert applied[0].download_size == 2_621_440

    # Custom catalog round-trips download_size.
    custom = _entry("beta", size=128_000)
    custom.custom = True
    save_custom_catalog(paths, [custom])
    loaded_custom = load_custom_catalog(paths)
    assert loaded_custom[0].download_size == 128_000

    # build_catalog recovers size from cached release_index.json when scanned_versions lacks it.
    paths.release_index_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "generated_at": "2026-12-20T00:00:00Z",
                "repos": {
                    "https://github.com/example/gamma": {
                        "checked_at": "2026-12-20T00:00:00Z",
                        "stable": {
                            "tag": "v1.0.0",
                            "name": "v1.0.0",
                            "html_url": "https://github.com/example/gamma/releases/tag/v1.0.0",
                            "prerelease": False,
                            "assets": [
                                {
                                    "name": "gamma.zip",
                                    "download_url": "https://github.com/example/gamma/releases/download/v1.0.0/gamma.zip",
                                    "size": 524_288,
                                }
                            ],
                        },
                        "prerelease": None,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    assert cached_release_size(paths, "https://github.com/example/gamma", "v1.0.0", "com.example.gamma") == 524_288
    built = build_catalog(paths, [_entry("gamma", size=0)], [])
    assert built[0].download_size == 524_288


def test_catalog_size_column_hidden_by_default_sorts_by_bytes_and_migrates_6_and_8_columns() -> None:
    app = _app()
    view = CatalogView()
    try:
        assert view.table.horizontalHeaderItem(SIZE_COLUMN).text() == "Size"
        assert view.table.isColumnHidden(SIZE_COLUMN)

        # Migrate from 6-column (0.11.0) layout: Size stays hidden and has valid position.
        old6 = QTableWidget(0, 6)
        old6.setColumnHidden(2, True)
        view.columns.restore_state(old6.horizontalHeader().saveState(), None)
        assert view.table.isColumnHidden(2)
        assert view.table.isColumnHidden(SIZE_COLUMN)
        assert view.table.horizontalHeader().sectionPosition(SIZE_COLUMN) >= 0

        # Migrate from 8-column (pr/catalog-dates) layout: Size stays hidden and preserves column 6 visibility.
        old8 = QTableWidget(0, 8)
        old8.setColumnHidden(6, True)
        view.columns.restore_state(old8.horizontalHeader().saveState(), None)
        assert view.table.isColumnHidden(6)
        assert view.table.isColumnHidden(SIZE_COLUMN)
        assert view.table.horizontalHeader().sectionPosition(SIZE_COLUMN) >= 0

        # Show Size via column menu and verify numeric sorting (not string sorting: 500 KB < 2.0 MB).
        menu = view.columns.fill_menu(QMenu())
        size_action = next(a for a in menu.actions() if a.text() == "Size")
        assert not size_action.isChecked()
        size_action.trigger()
        menu.deleteLater()
        assert not view.table.isColumnHidden(SIZE_COLUMN)

        entries = [
            _entry("unknown", size=0),
            _entry("medium", size=2 * 1024 * 1024),
            _entry("small", size=500 * 1024),
        ]
        view.set_data(entries, ModPack(id="p", name="P", mods=[]))
        header = view.table.horizontalHeader()
        header.setSortIndicator(SIZE_COLUMN, Qt.SortOrder.AscendingOrder)
        shown = [view.table.item(row, SIZE_COLUMN).text() for row in range(3)]
        assert shown == ["—", "500.0 KB", "2.0 MB"]

        header.setSortIndicator(SIZE_COLUMN, Qt.SortOrder.DescendingOrder)
        assert [view.table.item(row, SIZE_COLUMN).text() for row in range(3)] == ["2.0 MB", "500.0 KB", "—"]

        # Reset columns hides Size again.
        view.columns.reset()
        assert view.table.isColumnHidden(SIZE_COLUMN)
    finally:
        view.deleteLater()
    app.processEvents()
