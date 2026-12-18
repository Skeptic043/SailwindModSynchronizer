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
        for view, locked in ((pack_view, {"On", "Mod", "Actions"}), (catalog_view, {"Name"})):
            menu = view.columns.fill_menu(QMenu())
            toggles = {action.text(): action for action in menu.actions() if action.isCheckable()}
            assert "" not in toggles
            assert {text for text, action in toggles.items() if not action.isEnabled()} == locked
            if view is pack_view:
                changed = toggles.pop("Last changed")
                assert not changed.isChecked()
                changed.trigger()
                assert not view.table.isColumnHidden(6)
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


def test_old_pack_layout_keeps_visible_headers_and_movable_last_changed():
    from PySide6.QtWidgets import QTableWidget

    app = _app()
    old = QTableWidget(0, 6)
    header = old.horizontalHeader()
    header.setSectionsMovable(True)
    header.hideSection(2)
    header.resizeSection(1, 231)
    header.moveSection(4, 1)
    view = PackView()
    view.columns.restore_state(header.saveState(), None)
    h = view.table.horizontalHeader()
    assert h.isSectionHidden(6)
    assert h.isSectionHidden(2) and h.sectionSize(1) == 231 and h.logicalIndex(1) == 4
    assert view.table.horizontalHeaderItem(5).text() == "Actions"
    view.columns.set_column_shown(6, True)
    assert h.sectionsMovable()
    h.moveSection(h.visualIndex(6), 1)
    again = PackView()
    again.columns.restore_state(*view.columns.save_state())
    restored = again.table.horizontalHeader()
    assert restored.logicalIndex(1) == 6
    position = 0
    for i in range(7):
        logical = restored.logicalIndex(i)
        if not restored.isSectionHidden(logical):
            assert restored.sectionPosition(logical) == position
            position += restored.sectionSize(logical)
    assert position == restored.length()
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
    for cell in (view.table.item(0, 1), view.table.item(0, 3), view.table.cellWidget(0, 3), view.table.item(0, 6)):
        assert "2026" in cell.toolTip() and "2027" in cell.toolTip()
    assert "github.com" in view.table.item(0, 1).toolTip()
    app.processEvents()
