from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, QRect, Qt
from PySide6.QtGui import QColor, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QPushButton,
    QScrollArea,
    QStyle,
    QStyleOptionButton,
    QToolButton,
)

from sailwind_mod_sync.config import AppConfig, load_config
from sailwind_mod_sync.http_util import HttpClient
from sailwind_mod_sync.manager import Manager
from sailwind_mod_sync.models import CatalogEntry, ModPack, PinnedMod
from sailwind_mod_sync.game.plugin_metadata import PluginMetadata
from sailwind_mod_sync.paths import AppPaths
from sailwind_mod_sync.ui.appearance import (
    _contrast_ratio,
    _relative_luminance,
    apply_appearance,
    build_palette,
    step_text_scale,
)
from sailwind_mod_sync.ui.main_window import MainWindow
from sailwind_mod_sync.ui.pack_history_dialog import PackHistoryDialog
from sailwind_mod_sync.ui.readme_panel import ReadmePanel
from sailwind_mod_sync.ui.readme_panel import ReadmePanel
from sailwind_mod_sync.ui.settings_dialog import SettingsDialog


class _NoHttp(HttpClient):
    def __init__(self) -> None:
        self.token = ""
        self._owns_client = False
        self._client = None

    def close(self) -> None:
        return None


def _palette(window: str, base: str, text: str, hi: str, hi_text: str) -> QPalette:
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(window))
    palette.setColor(QPalette.ColorRole.Base, QColor(base))
    palette.setColor(QPalette.ColorRole.Text, QColor(text))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(hi))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(hi_text))
    return palette


def test_step_text_scale_clamps_to_presets() -> None:
    assert step_text_scale(100, -1) == 100
    assert step_text_scale(100, 1) == 115
    assert step_text_scale(115, 1) == 130
    assert step_text_scale(130, 1) == 150
    assert step_text_scale(150, 1) == 175
    assert step_text_scale(175, 1) == 200
    assert step_text_scale(200, 1) == 200
    assert step_text_scale(200, -1) == 175


def test_build_palette_creates_distinct_stripes_for_light_and_dark() -> None:
    light = _palette("#f0f0f0", "#ffffff", "#202020", "#88c0ff", "#77b0ff")
    dark = _palette("#202020", "#1e1e1e", "#e6e6e6", "#2a5d9f", "#2c64ab")

    for base in (light, dark):
        assert build_palette(base, "standard").color(QPalette.ColorRole.AlternateBase) == base.color(
            QPalette.ColorRole.AlternateBase
        )

        alt = build_palette(base, "alternating")
        alt_base = alt.color(QPalette.ColorRole.Base)
        alt_row = alt.color(QPalette.ColorRole.AlternateBase)
        alt_diff = abs(_relative_luminance(alt_base) - _relative_luminance(alt_row))
        alt_channel_diff = max(
            abs(alt_base.red() - alt_row.red()),
            abs(alt_base.green() - alt_row.green()),
            abs(alt_base.blue() - alt_row.blue()),
        )
        assert alt_channel_diff >= 18
        assert alt_diff > 0.02

        high = build_palette(base, "high")
        high_diff = abs(
            _relative_luminance(high.color(QPalette.ColorRole.Base))
            - _relative_luminance(high.color(QPalette.ColorRole.AlternateBase))
        )
        assert high_diff > alt_diff
        assert _contrast_ratio(
            high.color(QPalette.ColorRole.Base),
            high.color(QPalette.ColorRole.Text),
        ) >= 12.0
        assert _contrast_ratio(
            high.color(QPalette.ColorRole.Highlight),
            high.color(QPalette.ColorRole.HighlightedText),
        ) >= 4.5


def test_apply_appearance_does_not_compound_font_scaling() -> None:
    app = QApplication.instance() or QApplication([])
    try:
        apply_appearance(app, 100, "standard")
        base_pt = app.font().pointSizeF()

        apply_appearance(app, 130, "alternating")
        assert abs(app.font().pointSizeF() - round(base_pt * 1.3, 2)) < 0.05

        apply_appearance(app, 150, "high")
        assert abs(app.font().pointSizeF() - round(base_pt * 1.5, 2)) < 0.05

        apply_appearance(app, 100, "standard")
        assert abs(app.font().pointSizeF() - base_pt) < 0.05
    finally:
        apply_appearance(app, 100, "standard")


def test_checkbox_border_contrast_is_legible_in_dark_and_light_modes() -> None:
    app = QApplication.instance() or QApplication([])
    try:
        for base_hex, alt_hex, window_hex, text_hex in (
            ("#1e1e1e", "#2a2a2a", "#1e1e1e", "#ffffff"),
            ("#ffffff", "#f5f5f5", "#f0f0f0", "#000000"),
        ):
            base_pal = _palette(window_hex, base_hex, text_hex, "#308cc6", "#ffffff")
            base_pal.setColor(QPalette.ColorRole.AlternateBase, QColor(alt_hex))
            for mode, min_ratio in (("alternating", 2.8), ("high", 8.0)):
                apply_appearance(app, 100, mode)
                pal = build_palette(base_pal, mode)
                for role in (QPalette.ColorRole.Base, QPalette.ColorRole.AlternateBase):
                    bg = pal.color(role)
                    pixmap = QPixmap(20, 20)
                    pixmap.fill(bg)
                    painter = QPainter(pixmap)
                    opt = QStyleOptionButton()
                    opt.rect = QRect(3, 3, 14, 14)
                    opt.palette = pal
                    opt.state = QStyle.StateFlag.State_Enabled | QStyle.StateFlag.State_Off
                    app.style().drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorCheckBox, opt, painter)
                    painter.end()
                    border = pixmap.toImage().pixelColor(10, 3)
                    assert _contrast_ratio(bg, border) >= min_ratio, (mode, base_hex, role, bg.name(), border.name())
    finally:
        apply_appearance(app, 100, "standard")


def test_view_menu_and_views_apply_appearance_live(paths: AppPaths, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    manager = Manager(paths=paths, config=AppConfig(check_for_updates=False), http=_NoHttp())
    entry = CatalogEntry(
        primary_guid="com.example.alpha",
        guids=("com.example.alpha",),
        repo="owner/alpha",
        name="Alpha",
        latest_raw="1.0.0",
        latest_version="1.0.0",
        available=True,
    )
    manager.catalog = [entry]
    pack = manager.packs.create("Test Pack")
    manager.packs.upsert_mod(pack.id, PinnedMod(guid="com.example.alpha", version="1.0.0", repo="owner/alpha"))
    monkeypatch.setattr(MainWindow, "_readme_fits", lambda self: True)

    window = MainWindow(manager)
    try:
        menus = {
            action.menu().title().replace("&", ""): action.menu()
            for action in window.menuBar().actions()
            if action.menu()
        }
        view_items = [action.text().replace("&", "") for action in menus["View"].actions()]
        assert view_items == ["README panel", "Columns", "", "Text size", "Contrast"]

        help_items = [action.text().replace("&", "") for action in menus["Help"].actions()]
        assert help_items == ["Check for updates…", "Change log", "", "Test splash screen", "", "About"]

        tools_items = [action.text().replace("&", "") for action in menus["Tools"].actions()]
        assert tools_items[:5] == [
            "Manage downloads…",
            "Check for mod updates",
            "",
            "Check dependencies",
            "Pack event history",
        ]

        text_menu = next(action.menu() for action in menus["View"].actions() if action.text() == "Text size")
        assert [action.text() for action in text_menu.actions()] == [
            "100% (Default)",
            "115%",
            "130%",
            "150%",
            "175%",
            "200%",
            "",
            "Larger",
            "Smaller",
            "Reset size",
        ]
        contrast_menu = next(action.menu() for action in menus["View"].actions() if action.text() == "Contrast")
        assert [action.text() for action in contrast_menu.actions()] == [
            "Standard",
            "Alternating rows",
            "High contrast",
        ]

        window._reload_packs(select_id=pack.id)
        window._reload_views()
        window.pack_view.set_bundles(
            {"com.example.alpha": [PluginMetadata("com.example.child", "Child", "1.0.0")]}
        )
        bundle_panel = window.pack_view.table.cellWidget(0, 1)
        assert bundle_panel is not None and not bundle_panel.autoFillBackground()
        toggle = bundle_panel.findChild(QToolButton)
        assert toggle is not None and not toggle.isCheckable()
        window.pack_view.reveal_bundle("com.example.alpha")
        app.processEvents()
        base_bundle_height = window.pack_view.table.rowHeight(0)
        base_in_pack_color = window.catalog_view.table.item(0, 0).background().color()
        base_play_w = window.play_button.sizeHint().width()
        base_install_w = window.install_button.sizeHint().width()
        base_readme_w = window.readme_panel.title.sizeHint().width()
        base_toggle_w = window.readme_toggle.width()
        assert window.statusBar().isAncestorOf(window.pack_view.update_all)

        title = window.config_view.mod_title
        base_title_pt = title.font().pointSizeF()

        window._text_scale_actions[200].trigger()
        window._contrast_actions["high"].trigger()
        app.processEvents()

        saved = load_config(paths)
        assert saved.text_scale == 200
        assert saved.contrast_mode == "high"
        assert window.pack_view.table.alternatingRowColors()
        assert window.catalog_view.table.alternatingRowColors()
        assert window.library_view.table.alternatingRowColors()
        assert window.pack_list.alternatingRowColors()
        assert window.config_view.mods.alternatingRowColors()
        assert window.pack_view.table.rowHeight(0) > base_bundle_height + 20
        assert window.play_button.sizeHint().width() > base_play_w
        assert window.install_button.sizeHint().width() > base_install_w
        assert window.readme_panel.title.sizeHint().width() > base_readme_w
        assert window.readme_toggle.width() > base_toggle_w
        assert window.readme_toggle.height() == max(23, window.readme_panel.expand_button.sizeHint().height())
        assert title.font().pointSizeF() > base_title_pt
        assert window.catalog_view.table.item(0, 0).background().color() != base_in_pack_color

        history = PackHistoryDialog("Test Pack", [])
        assert history.table.alternatingRowColors()
        history.deleteLater()

        accepted = []

        def accept(settings) -> bool:
            accepted.append(True)
            settings.text_scale.setCurrentIndex(settings.text_scale.findData(115))
            settings.contrast_mode.setCurrentIndex(settings.contrast_mode.findData("alternating"))
            return True

        settings = SettingsDialog(manager.config, paths, window)
        assert all(isinstance(settings.tabs.widget(i), QScrollArea) for i in range(settings.tabs.count()))
        assert settings.text_scale.currentData() == 200
        assert settings.contrast_mode.currentData() == "high"
        settings.deleteLater()
        monkeypatch.setattr(SettingsDialog, "exec", accept)
        monkeypatch.setattr(SettingsDialog, "apply_startup", lambda self: None)
        monkeypatch.setattr(manager, "reload_http", lambda: None)
        window._open_settings()
        assert accepted
        # Closing Settings reloads the pack, whose real downloads have no bundles.
        window.pack_view.set_bundles(
            {"com.example.alpha": [PluginMetadata("com.example.child", "Child", "1.0.0")]}
        )
        window.pack_view.reveal_bundle("com.example.alpha")

        assert window._text_scale_actions[115].isChecked()
        assert window._contrast_actions["alternating"].isChecked()

        window._reset_text_action.trigger()
        app.processEvents()
        assert manager.config.text_scale == 100
        assert window._text_scale_actions[100].isChecked()
        assert window.pack_view.table.rowHeight(0) == base_bundle_height
        assert window.readme_toggle.width() == base_toggle_w
        assert abs(title.font().pointSizeF() - base_title_pt) < 0.05
    finally:
        apply_appearance(app, 100, "standard")
        window.close()
        window.deleteLater()
        manager.close()
    app.processEvents()


def _bundle_window(paths: AppPaths, monkeypatch) -> tuple[Manager, MainWindow]:
    manager = Manager(paths=paths, config=AppConfig(check_for_updates=False), http=_NoHttp())
    names = ("alpha", "beta")
    # An empty catalog would start a download.
    manager.catalog = [
        CatalogEntry(
            primary_guid=f"com.example.{name}", guids=(f"com.example.{name}",), repo=f"owner/{name}",
            name=name.title(), latest_raw="1.0.0", latest_version="1.0.0", available=True,
        )
        for name in names
    ]
    pack = manager.packs.create("Test Pack")
    for name in names:
        manager.packs.upsert_mod(pack.id, PinnedMod(guid=f"com.example.{name}", version="1.0.0", repo=f"owner/{name}"))
    monkeypatch.setattr(MainWindow, "_readme_fits", lambda self: True)
    window = MainWindow(manager)
    window._reload_packs(select_id=pack.id)
    window._reload_views()
    window.pack_view.set_bundles(
        {"com.example.alpha": [PluginMetadata("com.example.child", "Child", "1.0.0")]}
    )
    return manager, window


def test_selected_bundle_row_draws_its_name_once_in_the_highlight_text_color(paths: AppPaths, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    manager, window = _bundle_window(paths, monkeypatch)
    try:
        view = window.pack_view
        view.reveal_bundle("com.example.alpha")
        row = view._row_for_guid("com.example.alpha")
        panel = view.table.cellWidget(row, 1)
        button = panel.findChild(QToolButton)
        role, group = QPalette.ColorRole, QPalette.ColorGroup.Active

        assert button.palette().color(group, role.ButtonText) == view.table.palette().color(group, role.HighlightedText)

        # Only the bundle's buttons may draw text here: without them, the selected cell is one flat color.
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        for child in panel.findChildren(QAbstractButton):
            child.hide()
        rect = view.table.visualItemRect(view.table.item(row, 1)).adjusted(4, 4, -4, -4)
        image = view.table.viewport().grab(rect).toImage()
        colors = {image.pixel(x, y) for x in range(image.width()) for y in range(image.height())}
        assert len(colors) == 1

        assert view.table.item(row, 1).text()
        view.reveal_mod("com.example.beta")
        assert button.palette().color(group, role.ButtonText) == view.table.palette().color(group, role.Text)
    finally:
        window.close()
        window.deleteLater()
        manager.close()
    app.processEvents()


@pytest.mark.skipif(sys.platform != "win32", reason="Needs a Qt platform that can switch color schemes")
def test_contrast_modes_follow_a_theme_change() -> None:
    script = textwrap.dedent(
        """
        from PySide6.QtCore import QEventLoop, Qt, QTimer
        from PySide6.QtGui import QPalette
        from PySide6.QtWidgets import QApplication
        from sailwind_mod_sync.ui.appearance import _contrast_ratio, apply_appearance, build_palette

        app = QApplication([])
        app.setStyle("Fusion")
        role = QPalette.ColorRole

        def switch(scheme):
            app.styleHints().setColorScheme(scheme)
            loop = QEventLoop()
            QTimer.singleShot(50, loop.quit)
            loop.exec()

        roles = (role.Window, role.Base, role.AlternateBase, role.Text, role.ButtonText, role.Highlight)
        native = {}
        for name in ("Light", "Dark"):
            switch(getattr(Qt.ColorScheme, name))
            native[name] = QPalette(app.palette())

        for first, second in (("Light", "Dark"), ("Dark", "Light")):
            for mode in ("alternating", "high", "standard"):
                switch(getattr(Qt.ColorScheme, first))
                apply_appearance(app, 100, mode)
                switch(getattr(Qt.ColorScheme, second))
                palette = app.palette()
                expected = build_palette(native[second], mode)
                for item in roles:
                    assert palette.color(item) == expected.color(item), (first, mode, item)
                if mode != "standard":
                    for row in (role.Base, role.AlternateBase):
                        ratio = _contrast_ratio(palette.color(row), palette.color(role.Text))
                        assert ratio >= 7, (first, mode, row, ratio)
        """
    )
    env = {**os.environ, "QT_QPA_PLATFORM": "windows", "PYTHONPATH": os.pathsep.join(sys.path)}
    result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_larger_text_closes_the_readme_when_it_no_longer_fits(paths: AppPaths, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    manager, window = _bundle_window(paths, monkeypatch)
    try:
        monkeypatch.undo()
        window.resize(900, 600)
        window.show()
        app.processEvents()
        assert not window.readme_panel.isHidden()
        limit = QRect(0, 0, window.minimumSizeHint().width() + 100, 900)
        monkeypatch.setattr(window, "screen", lambda: SimpleNamespace(availableGeometry=lambda: limit), raising=False)

        window._set_text_scale(200)
        assert window.readme_panel.isHidden()
        assert not window.readme_toggle.isChecked()
        assert not window._readme_action.isChecked()
        assert manager.config.show_readme
        assert load_config(paths).show_readme, "running out of room must not change the saved choice"

        window._set_text_scale(100)
        assert not window.readme_panel.isHidden()
        assert window.readme_toggle.isChecked()
        assert window._readme_action.isChecked()

        window.readme_panel.expand_button.setChecked(True)
        window._set_text_scale(200)
        assert not window.readme_panel.isHidden(), "an expanded README needs no room beside the tabs"
    finally:
        apply_appearance(app, 100, "standard")
        window.close()
        window.deleteLater()
        manager.close()
    app.processEvents()


def test_changing_contrast_keeps_the_selected_catalog_mod(paths: AppPaths, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    manager, window = _bundle_window(paths, monkeypatch)
    try:
        view = window.catalog_view
        view.table.sortItems(0, Qt.SortOrder.DescendingOrder)
        view.table.selectRow(0)
        selected = view.selected_mod()
        before = view.table.item(0, 0).background().color()

        window._set_contrast_mode("high")
        app.processEvents()

        assert view.selected_mod() == selected
        assert [index.row() for index in view.table.selectionModel().selectedRows()] == [0]
        assert view.table.item(0, 0).background().color() != before
    finally:
        apply_appearance(app, 100, "standard")
        window.close()
        window.deleteLater()
        manager.close()
    app.processEvents()


def test_readme_token_buttons_stack_when_they_do_not_fit() -> None:
    app = QApplication.instance() or QApplication([])
    panel = ReadmePanel(lambda repo: None, lambda: "")
    try:
        panel.token_row.show()
        buttons = panel.token_row.findChildren(QPushButton)
        panel.setMinimumWidth(0)
        for width in (700, max(button.sizeHint().width() for button in buttons) + 10):
            panel.resize(width, 400)
            panel.show()
            app.processEvents()
            assert (buttons[0].y() == buttons[1].y()) == (width == 700)
            assert all(button.width() >= button.sizeHint().width() for button in buttons)
    finally:
        panel.close()
        panel.deleteLater()
    app.processEvents()
