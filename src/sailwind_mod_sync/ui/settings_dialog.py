from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from sailwind_mod_sync import autostart
from sailwind_mod_sync.config import AppConfig
from sailwind_mod_sync.constants import GITHUB_NEW_TOKEN_URL
from sailwind_mod_sync.game import crossover, resolve_game_dir
from sailwind_mod_sync.game.proton import (
    PrefixChangeError,
    prefix_has_winhttp_override,
    remove_prefix_winhttp_override,
    sailwind_prefix_registry,
)
from sailwind_mod_sync.paths import AppPaths
from sailwind_mod_sync.ui.links import open_web_url
from sailwind_mod_sync.ui.progress_dialog import wait_for
from sailwind_mod_sync.ui.tray import tray_available


class SettingsDialog(QDialog):
    def __init__(self, config: AppConfig, paths: AppPaths, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self._config = config

        self.game_path = QLineEdit(config.game_path)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse_game)
        game_row = QWidget()
        game_layout = QHBoxLayout(game_row)
        game_layout.setContentsMargins(0, 0, 0, 0)
        game_layout.addWidget(self.game_path)
        game_layout.addWidget(browse)

        self.token = QLineEdit(config.github_token)
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.show_token = QCheckBox("Show")
        self.show_token.toggled.connect(self._toggle_token)
        self.create_token = QPushButton("Create…")
        self.create_token.setToolTip(
            "Open GitHub to create a personal access token. No scopes are needed for public repositories."
        )
        self.create_token.clicked.connect(self._open_github_token_page)
        token_row = QWidget()
        token_layout = QHBoxLayout(token_row)
        token_layout.setContentsMargins(0, 0, 0, 0)
        token_layout.addWidget(self.token)
        token_layout.addWidget(self.show_token)
        token_layout.addWidget(self.create_token)

        data_label = QLabel(str(paths.root))
        data_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        log_row = QWidget()
        log_layout = QHBoxLayout(log_row)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_label = QLabel(str(paths.log_file))
        log_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        open_log = QPushButton("Open")
        open_log.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.log_file))))
        log_layout.addWidget(log_label, 1)
        log_layout.addWidget(open_log)

        general = QFormLayout()
        updates = QFormLayout()
        advanced = QFormLayout()
        general.addRow("Sailwind folder", game_row)
        advanced.addRow("Data folder", data_label)
        advanced.addRow("Log file", log_row)

        self.warn_missing = QCheckBox("Warn when starting a pack with missing mods")
        self.warn_missing.setChecked(config.warn_missing_mods)
        general.addRow("Missing mods", self.warn_missing)
        self.warn_launch_option = QCheckBox("Remind me when Sailwind's Steam launch options can't load mods")
        self.warn_launch_option.setChecked(config.warn_proton_launch_option)
        self.remove_proton_setting = QPushButton("Remove Proton setting")
        self.remove_proton_setting.setToolTip("Undo the winhttp setting this app added to Sailwind's Proton files")
        self.remove_proton_setting.clicked.connect(self._remove_proton_setting)
        if sys.platform == "darwin":
            self._add_crossover_row(advanced, config)
        elif os.name != "nt":
            proton_row = QVBoxLayout()
            proton_row.addWidget(self.warn_launch_option)
            if prefix_has_winhttp_override():
                proton_row.addWidget(self.remove_proton_setting, 0, Qt.AlignmentFlag.AlignLeft)
            advanced.addRow("Proton", proton_row)
        self.check_updates = QCheckBox("Check GitHub for Sailwind Mod Synchronizer updates")
        self.check_updates.setChecked(config.check_for_updates)
        updates.addRow("App updates", self.check_updates)
        self.auto_scan = QCheckBox("Automatically check for mod updates")
        self.auto_scan.setToolTip(
            "Scans your catalog repositories for new releases after startup. "
            "Requires a GitHub token."
        )
        self.auto_scan.setChecked(config.auto_scan_mods)
        self.auto_scan.setEnabled(bool(config.token()))
        self.token.textChanged.connect(self._sync_auto_scan_enabled)
        updates.addRow("Mod updates", self.auto_scan)
        self.prerelease_updates = QCheckBox("Include prereleases in mod updates")
        self.prerelease_updates.setToolTip(
            "Offer a mod's newer GitHub prereleases as updates, including in Update all. "
            "When off, prereleases can still be chosen from the version list."
        )
        self.prerelease_updates.setChecked(config.prerelease_updates)
        updates.addRow("", self.prerelease_updates)
        self.update_all_packs = QCheckBox("Update all updates every pack")
        self.update_all_packs.setToolTip(
            "When on, Update all updates the mods in every pack, not just the selected one."
        )
        self.update_all_packs.setChecked(config.update_all_packs)
        updates.addRow("", self.update_all_packs)
        self.auto_refresh_catalog = QCheckBox("Refresh the catalog once a day")
        self.auto_refresh_catalog.setToolTip(
            "Downloads the ModVersionChecker and Sailwind Mod Synchronizer catalogs in the background "
            "at startup and while the app stays open."
        )
        self.auto_refresh_catalog.setChecked(config.auto_refresh_catalog)
        updates.addRow("Catalog", self.auto_refresh_catalog)
        updates.addRow("GitHub token", token_row)
        hint = QLabel(
            "A GitHub token is optional but recommended. Unauthenticated API calls are limited to 60/hour. "
            "Create a classic token; no scopes are required for public repositories."
        )
        hint.setWordWrap(True)
        updates.addRow("", hint)
        self.use_tray = QCheckBox("Close to tray (including when Sailwind is running)")
        if tray_available():
            self.use_tray.setChecked(config.use_tray)
            self.use_tray.setToolTip(
                "Closing the window keeps the app running in the system tray. Quit from the tray icon's menu."
            )
        else:
            self.use_tray.setEnabled(False)
            self.use_tray.setToolTip("This desktop has no system tray.")
        general.addRow("System tray", self.use_tray)

        self._startup = autostart.read_startup()
        self.start_at_sign_in = QCheckBox("Start when I sign in")
        self.start_at_sign_in.setChecked(self._startup[0])
        self.start_in_tray = QCheckBox("Start in the system tray")
        self.start_in_tray.setChecked(self._startup[1])
        if not autostart.supported():
            self.start_at_sign_in.setEnabled(False)
            self.start_at_sign_in.setToolTip(
                "Add the app under System Settings > General > Login Items instead."
                if sys.platform == "darwin" else "Only the installed app can start when you sign in."
            )
        self.start_at_sign_in.toggled.connect(self._sync_start_in_tray)
        self.use_tray.toggled.connect(self._sync_start_in_tray)
        self._sync_start_in_tray()
        startup_row = QVBoxLayout()
        startup_row.addWidget(self.start_at_sign_in)
        startup_row.addWidget(self.start_in_tray)
        general.addRow("Startup", startup_row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)


        self.tabs = QTabWidget()
        for title, form in (("General", general), ("Updates", updates), ("Advanced", advanced)):
            page = QWidget()
            page.setLayout(form)
            self.tabs.addTab(page, title)

        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        layout.addWidget(buttons)
        self.resize(640, 320)

    def _sync_start_in_tray(self, _checked: bool = False) -> None:
        self.start_in_tray.setEnabled(
            self.start_at_sign_in.isEnabled()
            and self.start_at_sign_in.isChecked()
            and self.use_tray.isChecked()
        )

    def apply_startup(self) -> None:
        """Write or remove the sign-in entry when it changed. Raises OSError when that fails."""
        enabled = self.start_at_sign_in.isChecked()
        tray = enabled and self.start_in_tray.isEnabled() and self.start_in_tray.isChecked()
        if not self.start_at_sign_in.isEnabled() or (enabled, tray) == self._startup:
            return
        autostart.set_startup(enabled, tray=tray)
        self._startup = (enabled, tray)

    def _toggle_token(self, checked: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        self.token.setEchoMode(mode)

    def _sync_auto_scan_enabled(self, text: str) -> None:
        self.auto_scan.setEnabled(bool(text.strip()))

    def _open_github_token_page(self) -> None:
        open_web_url(GITHUB_NEW_TOKEN_URL, self)

    def _add_crossover_row(self, advanced: QFormLayout, config: AppConfig) -> None:
        self.warn_launch_option.setText("Remind me when Sailwind's CrossOver bottle can't load mods")
        row = QVBoxLayout()
        row.addWidget(self.warn_launch_option)
        self._bottle = None
        game_dir = resolve_game_dir(config.game_path)
        try:
            bottle = crossover.bottle_for_game(game_dir) if game_dir else None
        except crossover.CrossOverError:
            bottle = None
        if bottle is not None and crossover.saved_winhttp_setting(bottle, sailwind_only=True):
            self._bottle = bottle
            self.remove_crossover_setting = QPushButton("Remove CrossOver setting")
            self.remove_crossover_setting.setToolTip("Stop CrossOver from loading mods into Sailwind")
            self.remove_crossover_setting.clicked.connect(self._remove_crossover_setting)
            row.addWidget(self.remove_crossover_setting, 0, Qt.AlignmentFlag.AlignLeft)
        advanced.addRow("CrossOver", row)

    def _remove_crossover_setting(self) -> None:
        box = QMessageBox(
            QMessageBox.Icon.Question,
            "Remove CrossOver setting",
            f"Remove the winhttp setting for Sailwind from the CrossOver bottle {self._bottle.name}? "
            "Mods may not load without it.",
            parent=self,
        )
        remove = box.addButton("Remove", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        if box.clickedButton() is not remove:
            return
        try:
            wait_for(
                self, "CrossOver", "Changing the CrossOver bottle…",
                lambda: crossover.remove_winhttp_setting(self._bottle),
            )
        except crossover.CrossOverError as exc:
            QMessageBox.warning(self, "Remove CrossOver setting", str(exc))
            return
        self.remove_crossover_setting.setEnabled(False)
        self.remove_crossover_setting.setText("CrossOver setting removed")

    def _browse_game(self) -> None:
        start = self.game_path.text() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Select Sailwind folder", start)
        if chosen:
            self.game_path.setText(chosen)

    def _remove_proton_setting(self) -> None:
        registry = sailwind_prefix_registry()
        if registry is None:
            return
        answer = QMessageBox.question(
            self,
            "Remove Proton setting",
            "Remove the winhttp setting from Sailwind's Proton files? Mods will need the Steam launch "
            "option again to load.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            remove_prefix_winhttp_override(registry)
        except (PrefixChangeError, OSError) as exc:
            QMessageBox.warning(self, "Remove Proton setting", str(exc))
            return
        self.remove_proton_setting.setEnabled(False)
        self.remove_proton_setting.setText("Proton setting removed")

    def apply_to(self, config: AppConfig) -> None:
        config.game_path = self.game_path.text().strip()
        config.github_token = self.token.text().strip()
        config.warn_missing_mods = self.warn_missing.isChecked()
        config.warn_proton_launch_option = self.warn_launch_option.isChecked()
        config.check_for_updates = self.check_updates.isChecked()
        config.auto_scan_mods = self.auto_scan.isChecked()
        config.prerelease_updates = self.prerelease_updates.isChecked()
        config.update_all_packs = self.update_all_packs.isChecked()
        config.auto_refresh_catalog = self.auto_refresh_catalog.isChecked()
        if self.use_tray.isEnabled():
            config.use_tray = self.use_tray.isChecked()
