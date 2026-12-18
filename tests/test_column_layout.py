from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QLineEdit, QMenu

from sailwind_mod_sync.models import CatalogEntry, ModPack, PinnedMod
from sailwind_mod_sync.ui.catalog_view import CatalogView
from sailwind_mod_sync.ui.pack_view import PackView
from sailwind_mod_sync.ui.window_state import restore_table_columns, save_table_columns

NAMES = {"zebra": False, "apple": True, "mango": False, "kiwi": True, "banana": False}


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _pack(enabled: dict[str, bool]) -> ModPack:
    # Pack order is deliberately not alphabetical.
    return ModPack(
        id="crew",
        name="Crew",
        mods=[PinnedMod(guid=f"com.example.{name}", version="1.0.0", enabled=on) for name, on in enabled.items()],
    )


def _catalog() -> list[CatalogEntry]:
    return [
        CatalogEntry(
            repo=f"https://github.com/example/{name}",
            guids=[f"com.example.{name}"],
            primary_guid=f"com.example.{name}",
            name=name.title(),
            latest_raw="v1.0.0",
            latest_version="1.0.0",
            available=True,
        )
        for name in NAMES
    ]


def _click_header(view: PackView | CatalogView, column: int) -> None:
    # A view that was never shown drops its first click.
    view.show()
    QApplication.processEvents()
    header = view.table.horizontalHeader()
    x = header.sectionViewportPosition(column) + header.sectionSize(column) // 2
    QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(x, header.height() // 2))


def _rows(view: PackView) -> list[tuple[bool, str]]:
    table = view.table
    return [
        (table.cellWidget(row, 0).findChild(QCheckBox).isChecked(), table.item(row, 1).text())
        for row in range(table.rowCount())
    ]


def _expected(enabled: dict[str, bool]) -> list[tuple[bool, str]]:
    return sorted(((on, name.title()) for name, on in enabled.items()), key=lambda row: (row[0], row[1]))


def test_earlier_header_click_breaks_ties_through_toggles_and_refreshes() -> None:
    app = _app()
    view = PackView()
    try:
        enabled = dict(NAMES)
        view.set_pack(_pack(enabled), _catalog())
        assert [name for _on, name in _rows(view)] == sorted(name.title() for name in NAMES)  # Mod, A–Z
        _click_header(view, 0)  # then On
        assert _rows(view) == _expected(enabled)

        enabled["apple"] = False
        view.mod_enabled_changed("com.example.apple", False)
        assert _rows(view) == _expected(enabled)

        enabled["zebra"] = True
        view.set_pack(_pack(enabled), _catalog())
        assert _rows(view) == _expected(enabled)
    finally:
        view.deleteLater()
    app.processEvents()


def test_column_menu_never_hides_mod_on_or_row_buttons() -> None:
    app = _app()
    pack_view, catalog_view = PackView(), CatalogView()
    try:
        for view, locked in ((pack_view, {"On", "Mod", "Actions"}), (catalog_view, {"Name", "Pack"})):
            menu = view.columns.fill_menu(QMenu())
            toggles = {action.text(): action for action in menu.actions() if action.isCheckable()}
            assert "" not in toggles
            assert {text for text, action in toggles.items() if not action.isEnabled()} == locked
            assert "Last changed" not in toggles
            assert all(action.isChecked() for action in toggles.values())
            menu.deleteLater()
    finally:
        pack_view.deleteLater()
        catalog_view.deleteLater()
    app.processEvents()


def test_column_layout_and_sort_survive_restart(tmp_path: Path) -> None:
    app = _app()
    settings = QSettings(str(tmp_path / "geometry.ini"), QSettings.Format.IniFormat)
    first = PackView()
    try:
        first.set_pack(_pack(NAMES), _catalog())
        header = first.table.horizontalHeader()
        first.columns.set_column_shown(2, False)  # GUID
        header.moveSection(header.visualIndex(4), 0)  # Latest first
        header.resizeSection(1, 260)
        _click_header(first, 0)
        save_table_columns({"pack": first.columns}, settings=settings)
    finally:
        first.deleteLater()
    app.processEvents()
    settings = QSettings(str(tmp_path / "geometry.ini"), QSettings.Format.IniFormat)

    second = PackView()
    try:
        second.set_pack(_pack(NAMES), _catalog())
        restore_table_columns({"pack": second.columns}, settings=settings)
        header = second.table.horizontalHeader()
        assert header.isSectionHidden(2)
        assert header.logicalIndex(0) == 4
        assert header.sectionSize(1) == 260
        assert _rows(second) == _expected(NAMES)

        # The filter still finds mods by GUID while that column is hidden.
        search = second.findChild(QLineEdit)
        search.setText("com.example.kiwi")
        visible = [second.table.item(row, 1).text() for row in range(second.table.rowCount()) if not second.table.isRowHidden(row)]
        assert visible == ["Kiwi"]

        second.columns.reset()
        assert not header.isSectionHidden(2)
        assert [header.logicalIndex(visual) for visual in range(header.count())] == list(range(header.count()))
        assert header.sectionSize(1) == 180
    finally:
        second.deleteLater()
    app.processEvents()


def test_damaged_saved_columns_fall_back_safely(tmp_path: Path) -> None:
    app = _app()
    view = PackView()
    try:
        view.set_pack(_pack(NAMES), _catalog())
        header = view.table.horizontalHeader()

        # Saved header state that hides a locked column (Mod) must never leave it hidden.
        header.hideSection(1)
        hidden_locked = header.saveState()
        header.showSection(1)

        view.columns.restore_state(hidden_locked, "99:0,bad,1:99")
        assert not header.isSectionHidden(1)
        assert [name for _on, name in _rows(view)] == sorted(name.title() for name in NAMES)

        # Corrupted INI values (plain strings) must not crash startup.
        settings = QSettings(str(tmp_path / "geometry.ini"), QSettings.Format.IniFormat)
        settings.setValue("pack_columns", "not-bytes")
        settings.setValue("pack_sort", "garbage")
        restore_table_columns({"pack": view.columns}, settings=settings)
        assert [name for _on, name in _rows(view)] == sorted(name.title() for name in NAMES)
    finally:
        view.deleteLater()
    app.processEvents()


def test_pack_drops_last_changed_column_from_saved_layout():
    from PySide6.QtWidgets import QTableWidget

    app = _app()
    old = QTableWidget(0, 7)
    header = old.horizontalHeader()
    header.moveSection(6, 1)
    header.hideSection(2)
    header.resizeSection(1, 241)
    header.moveSection(header.visualIndex(5), 2)
    view = PackView()
    view.columns.restore_state(header.saveState(), "6:0")
    h = view.table.horizontalHeader()
    assert view.table.columnCount() == h.count() == 6
    assert h.isSectionHidden(2) and h.sectionSize(1) == 241 and h.logicalIndex(1) == 5
    assert sorted(h.logicalIndex(i) for i in range(6)) == list(range(6))
    assert view.table.horizontalHeaderItem(5).text() == "Actions"
    app.processEvents()


def test_pack_history_on_name_and_version():
    app = _app()
    view = PackView()
    pack = _pack({"apple": True})
    view.set_pack(pack, _catalog())
    assert "not recorded" in view.table.item(0, 1).toolTip().lower()
    pack.mods[0].added_at = "2026-07-10T12:00:00+00:00"
    pack.mods[0].updated_at = "2027-01-10T12:00:00+00:00"
    view.set_pack(pack, _catalog())
    for cell in (view.table.item(0, 1), view.table.item(0, 3), view.table.cellWidget(0, 3)):
        assert "2026" in cell.toolTip() and "2027" in cell.toolTip()
    assert "github.com" in view.table.item(0, 1).toolTip()
    app.processEvents()


def test_catalog_repository_toggle_and_dates_survive_sort_and_restart():
    from PySide6.QtWidgets import QTableWidget, QPushButton

    app = _app()
    old = QTableWidget(0, 6)
    old.setColumnHidden(2, True)
    old.horizontalHeader().moveSection(4, 1)
    first = CatalogView()
    first.columns.restore_state(old.horizontalHeader().saveState(), None)
    table = first.table
    h = table.horizontalHeader()
    assert h.logicalIndex(1) == 4 and h.isSectionHidden(2)
    assert table.horizontalHeaderItem(5).text() == "Pack"
    assert table.horizontalHeaderItem(6).text() == "Repository"
    assert table.horizontalHeaderItem(7).text() == "Last updated"
    assert h.sectionPosition(7) >= 0
    menu = first.columns.fill_menu(QMenu())
    next(a for a in menu.actions() if a.text() == "Repository").trigger()
    view = CatalogView()
    view.columns.restore_state(*first.columns.save_state())
    assert view.table.isColumnHidden(6) and not view.table.isColumnHidden(5)
    entries = _catalog()[:3]
    entries[0].published_at = "2025-09-29T12:00:00Z"
    entries[1].published_at = "2026-01-10T12:00:00Z"
    view.set_data(entries, _pack({}))
    h = view.table.horizontalHeader()
    h.setSortIndicator(7, Qt.SortOrder.AscendingOrder)
    dates = [view.table.item(row, 7).text() for row in range(3)]
    assert dates == ["—", "2025/09/29", "2026/01/10"]
    clicked = []
    view.install_requested.connect(lambda guid, repo: clicked.append(guid))
    view.table.cellWidget(2, 5).findChild(QPushButton).click()
    assert clicked == [entries[1].primary_guid]
    view.columns.set_column_shown(6, True)
    assert "GitHub" in view.table.cellWidget(2, 6).findChild(QPushButton).text()
    h.setSortIndicator(7, Qt.SortOrder.DescendingOrder)
    assert [view.table.item(row, 7).text() for row in range(3)] == dates[::-1]
    app.processEvents()
