from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from functools import wraps
import logging
from pathlib import Path
import subprocess
import threading
import time

from PySide6.QtCore import Qt, QTimer, QUrl, Slot
from PySide6.QtGui import QActionGroup, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import QEvent, Signal
from shiboken6 import isValid

from sailwind_mod_sync.catalog.custom import same_repo, source_key
from sailwind_mod_sync.catalog.github import GitHubDownloadError, repo_short_name
from sailwind_mod_sync.catalog.mvc import find_entry
from sailwind_mod_sync.config import DEFAULT_TEXT_SCALE, TEXT_SCALES
from sailwind_mod_sync.constants import APP_NAME, APP_REPO, APP_VERSION, CATALOG_REFRESH_HOURS, RAR_HELP_URL, REPLACED_FOLDERS_DIR
from sailwind_mod_sync.game.backup import BackupError, inspect_bepinex_zip
from sailwind_mod_sync.game.proton import (
    PrefixChangeError,
    needs_winhttp_override,
    sailwind_prefix_registry,
    set_prefix_winhttp_override,
)
from sailwind_mod_sync.game.saves import inspect_saves_zip
from sailwind_mod_sync.game.wait_window import game_process_running
from sailwind_mod_sync.library.special_mods import tied_guids
from sailwind_mod_sync.library.store import artifact_source
from sailwind_mod_sync.log_export import export_logs
from sailwind_mod_sync.manager import ChangeCancelled, Manager
from sailwind_mod_sync.models import Companion, PinnedMod, version_id
from sailwind_mod_sync.packs.config_files import copy_settings, plan_copy
from sailwind_mod_sync.packs.dependencies import DependencyPlan
from sailwind_mod_sync.packs.modpack import BulkRollbackError
from sailwind_mod_sync.packs.plugin_files import FileConflict
from sailwind_mod_sync.packs.share import DISCORD_MESSAGE_LIMIT, parse_share_text
from sailwind_mod_sync.readme import fetch_readme_page
from sailwind_mod_sync.ui.appearance import (
    CONTRAST_OPTIONS,
    apply_appearance,
    apply_view_contrast,
    current_text_scale,
    step_text_scale,
    text_scale_label,
)
from sailwind_mod_sync.ui.associate_dialog import AssociateCatalogDialog, AssociateTarget
from sailwind_mod_sync.ui.catalog_view import CatalogView, shares_package_folder
from sailwind_mod_sync.ui.config_view import ConfigView, file_guid
from sailwind_mod_sync.ui.copy_settings_dialog import CopySettingsDialog, CopyTarget
from sailwind_mod_sync.ui.downloads_window import DownloadsWindow
from sailwind_mod_sync.ui.hidden_mods_dialog import HiddenModsDialog
from sailwind_mod_sync.ui.background_indicator import BackgroundIndicator
from sailwind_mod_sync.ui.launch_option_dialog import LaunchOptionDialog, ProtonPrefixConsentDialog
from sailwind_mod_sync.ui.changelog_dialog import ChangelogDialog
from sailwind_mod_sync.ui.export_dialog import ExportDialog, ExportKind
from sailwind_mod_sync.ui.dependency_dialog import ask_dependencies, ask_dependents, ask_enable_required
from sailwind_mod_sync.ui.file_conflict_dialog import ask_file_conflicts
from sailwind_mod_sync.ui.import_plugins_dialog import ImportPluginsDialog
from sailwind_mod_sync.ui.launch_splash import LaunchSplash
from sailwind_mod_sync.ui.library_view import format_size
from sailwind_mod_sync.ui.links import help_text_to_html, open_web_url
from sailwind_mod_sync.ui.mod_details_dialog import ModDetailsDialog
from sailwind_mod_sync.ui.pack_history_dialog import PackHistoryDialog
from sailwind_mod_sync.ui.missing_mods_dialog import MissingModsWarningDialog
from sailwind_mod_sync.ui.pack_view import PackView
from sailwind_mod_sync.ui.primary_plugin_dialog import ask_primary_plugin
from sailwind_mod_sync.ui.progress_dialog import BusyDialog
from sailwind_mod_sync.ui.readme_panel import (
    ReadmePanel,
    panel_toggle_button,
    pin_panel_button,
    scale_panel_button,
)
from sailwind_mod_sync.ui.repo_dialog import RepoUrlDialog
from sailwind_mod_sync.ui.settings_dialog import SettingsDialog
from sailwind_mod_sync.ui.tray import GameExitWatcher, tray_available
from sailwind_mod_sync.ui.update_dialog import OPEN, SKIP, UPDATE, UpdateDialog
from sailwind_mod_sync.ui.version_dialog import SelectVersionDialog
from sailwind_mod_sync.ui.window_state import (
    restore_table_columns,
    restore_window_state,
    save_table_columns,
    save_window_state,
)
from sailwind_mod_sync.ui.workers import GuiCall, TaskBridge, run_background
from sailwind_mod_sync.updater import (
    AppUpdate,
    download_and_stage_update,
    find_app_update,
    launch_apply_and_exit,
    restarts_after_update,
    update_check_due,
    utc_now_iso,
)

log = logging.getLogger(__name__)


def _short_label(prefix: str, name: str, limit: int = 32) -> str:
    """'Play <name>', with the name cut to fit a button; the full name stays in the tooltip."""
    room = limit - len(prefix)
    return prefix + (name if len(name) <= room else name[: room - 1].rstrip() + "…")

PROGRESS_DIALOG_DELAY_MS = 250

# Delay after startup before the catalog is scanned in the background for
# updates, so the window can appear and stay responsive.
AUTO_SCAN_START_DELAY_MS = 2000
# If an automatic scan cannot start because another task is busy, retry after
# this delay instead of dropping the scan.
AUTO_SCAN_RETRY_DELAY_MS = 10000
# A manual "scan updates" click within this window after a scan (automatic or
# manual) just finished asks the user whether they really want to rerun it.
MOD_SCAN_RECENT_SECONDS = 300.0
# Delay after startup before a due catalog refresh starts in the background.
CATALOG_REFRESH_START_DELAY_MS = 1000
# How often an open window checks whether the daily catalog refresh or the app
# update check is due.
PERIODIC_CHECK_INTERVAL_MS = 60 * 60 * 1000

INSTALL_BUTTON_STYLE = """
QPushButton {
    background-color: #1565c0;
    color: white;
    font-weight: 600;
    border: none;
    border-radius: 4px;
    padding: 4px 8px;
}
QPushButton:hover {
    background-color: #1976d2;
}
QPushButton:pressed {
    background-color: #0d47a1;
}
QPushButton:disabled {
    background-color: #90a4ae;
    color: #eceff1;
}
"""
PLAY_BUTTON_STYLE = """
QPushButton {
    background-color: #2e7d32;
    color: white;
    font-weight: 600;
    border: none;
    border-radius: 4px;
    padding: 8px 12px;
}
QPushButton:hover {
    background-color: #388e3c;
}
QPushButton:pressed {
    background-color: #1b5e20;
}
QPushButton:disabled {
    background-color: #81c784;
    color: #e8f5e9;
}
"""

UPDATES_HINT_STYLE = """
QLabel {
    color: #ffffff;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 4px;
    background-color: #2e7d32;
    margin-right: 2px;
    margin-bottom: 1px;
}
"""


def _import_summary(pinned: PinnedMod, previous: str | None) -> str:
    """Say what an import did to the pack, with the exact versions."""
    name = f"{pinned.guid} {pinned.version_raw or pinned.version}"
    if previous is None:
        return f"Added {name}"
    if version_id(previous) == pinned.version:
        return f"Reinstalled {name}"
    return f"Replaced {pinned.guid} {previous} with {pinned.version_raw or pinned.version}"


def _unless_bulk_running(method):
    """Guard alternate entry points as well as disabled widgets."""
    @wraps(method)
    def guarded(self, *args, **kwargs):
        if self._bulk_pack_id is not None:
            self.statusBar().showMessage("Wait for the mod changes to finish.")
            return
        return method(self, *args, **kwargs)
    return guarded


class _ModChangeBridge(TaskBridge):
    enabled_changed = Signal(str, bool)


class MainWindow(QMainWindow):
    _plugins_read = Signal(str, object)

    def __init__(self, manager: Manager) -> None:
        super().__init__()
        self.manager = manager
        self.setWindowTitle(f"{APP_NAME} {APP_VERSION} — Unofficial preview")
        self.setAcceptDrops(True)
        self.resize(1200, 760)
        self._single_input_filter_installed = False
        self._bulk_pack_id: str | None = None
        self._bulk_disabled = []
        self._busy = False
        self._bridge: TaskBridge | None = None
        self._update_bridge: TaskBridge | None = None
        self._on_ok: Callable | None = None
        self._progress_dialog: BusyDialog | None = None
        self._progress_timer = QTimer(self)
        self._progress_timer.setSingleShot(True)
        self._progress_timer.timeout.connect(self._show_progress_dialog)
        self._launch_splash: LaunchSplash | None = None
        self._tray: QSystemTrayIcon | None = None
        self._quitting = False
        self._game_watcher = GameExitWatcher(self)
        self._game_watcher.exited.connect(self._return_from_tray)
        self._shown_pack_id: str | None = None
        self._mod_scan_running = False
        self._mod_scan_done_at = float("-inf")
        self._mod_scan_bridge: TaskBridge | None = None
        self._catalog_bridge: TaskBridge | None = None
        self._pending_catalog: list | None = None
        self._library_view_dirty = True
        self._pending_prefetch_pack_id: str | None = None
        self._reading_plugins = set()
        self._plugin_generation = 0
        self._inventory = None
        self._plugins_read.connect(self._pack_plugins_read, Qt.ConnectionType.QueuedConnection)
        self._prefetch_timer = QTimer(self)
        self._prefetch_timer.setSingleShot(True)
        self._prefetch_timer.timeout.connect(self._run_pending_plugin_prefetch)
        self._reading_plugins: set[str] = set()
        self._edit_when_ready = ""
        self._plugins_read.connect(self._pack_plugins_read, Qt.ConnectionType.QueuedConnection)
        self._gui_call = GuiCall(self)
        self.manager.confirm_deferred = lambda *args: bool(self._gui_call(self._ask_deferred_update, *args))

        self._updates_hint = QLabel(self.statusBar())
        self._updates_hint.setStyleSheet(UPDATES_HINT_STYLE)
        self._updates_hint.hide()
        self.statusBar().addPermanentWidget(self._updates_hint)
        self._background_indicator = BackgroundIndicator(self.statusBar())
        self.statusBar().addPermanentWidget(self._background_indicator)

        self.pack_list = QListWidget()
        self.pack_list.currentItemChanged.connect(self._on_pack_selected)
        self.pack_list.itemDoubleClicked.connect(lambda _item: self._rename_pack())
        self.pack_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.pack_list.customContextMenuRequested.connect(self._pack_context_menu)

        self.play_button = QPushButton("Play")
        self.play_button.setMinimumHeight(48)
        self.play_button.setStyleSheet(PLAY_BUTTON_STYLE)
        self.play_button.setToolTip("Launch Sailwind with the selected ModPack")
        self.play_button.clicked.connect(self._play)
        self.vanilla_button = QPushButton("Launch Vanilla")
        self.vanilla_button.setToolTip("Start Sailwind without mods (Doorstop disabled)")
        self.vanilla_button.clicked.connect(self._vanilla_clicked)
        self.install_button = QPushButton("Install to Basegame")
        self.install_button.setStyleSheet(INSTALL_BUTTON_STYLE)
        self.install_button.setToolTip("Make the selected ModPack load on every Steam launch")
        self.install_button.clicked.connect(self._install_to_basegame)

        new_btn = QPushButton("New")
        new_btn.clicked.connect(self._new_pack)
        dup_btn = QPushButton("Duplicate")
        dup_btn.clicked.connect(self._duplicate_pack)
        rename_btn = QPushButton("Rename")
        rename_btn.clicked.connect(self._rename_pack)
        del_btn = QPushButton("Delete")
        del_btn.clicked.connect(self._delete_pack)
        export_btn = QPushButton("Export")
        export_btn.clicked.connect(self._export_pack)
        import_btn = QPushButton("Import")
        import_btn.clicked.connect(self._import_pack)
        copy_btn = QPushButton("Copy")
        copy_btn.setToolTip("Copy ModPack to clipboard for Discord or chat")
        copy_btn.clicked.connect(self._copy_pack)
        paste_btn = QPushButton("Paste")
        paste_btn.setToolTip("Paste a ModPack from clipboard")
        paste_btn.clicked.connect(self._paste_pack)

        pack_buttons = QHBoxLayout()
        pack_buttons.addWidget(new_btn)
        pack_buttons.addWidget(dup_btn)
        pack_buttons.addWidget(rename_btn)
        pack_buttons.addWidget(del_btn)

        io_buttons = QHBoxLayout()
        io_buttons.addWidget(export_btn)
        io_buttons.addWidget(import_btn)

        share_buttons = QHBoxLayout()
        share_buttons.addWidget(copy_btn)
        share_buttons.addWidget(paste_btn)

        left = QWidget()
        self._pack_panel = left
        left_layout = QVBoxLayout(left)
        left_layout.addWidget(QLabel("ModPacks"))
        left_layout.addWidget(self.pack_list, 1)
        left_layout.addLayout(pack_buttons)
        left_layout.addLayout(io_buttons)
        left_layout.addLayout(share_buttons)
        left_layout.addWidget(self.play_button)
        left_layout.addWidget(self.vanilla_button)
        left_layout.addWidget(self.install_button)

        self.pack_view = PackView()
        self.pack_view.update_all.setStyleSheet("QPushButton { padding: 1px 8px; margin-right: 2px; margin-bottom: 1px; }")
        self.statusBar().insertPermanentWidget(1, self.pack_view.update_all)
        self.catalog_view = CatalogView()
        self.config_view = ConfigView()
        self.config_view.message.connect(self.statusBar().showMessage)
        self.config_view.copy_requested.connect(self._choose_settings_to_copy)
        self.pack_view.edit_config_requested.connect(self._edit_mod_config)
        self.catalog_view._filter.textChanged.connect(self._disable_bulk_catalog_buttons)
        self.catalog_view.hide_in_pack.toggled.connect(self._disable_bulk_catalog_buttons)
        self._downloads = DownloadsWindow(self)
        self.library_view = self._downloads.view
        self.pack_view.bulk_enabled.connect(self._set_all_mods_enabled)
        self.pack_view.toggle_enabled.connect(self._toggle_mod)
        self.pack_view.update_requested.connect(self._update_mod)
        self.pack_view.preference_requested.connect(self._set_update_preference)
        self.pack_view.update_all_requested.connect(self._update_all_mods)
        self.pack_view.download_requested.connect(self._download_mod)
        self.pack_view.import_requested.connect(self._import_missing_mod)
        self.pack_view.import_file_clicked.connect(self._import_local_mod)
        self.pack_view.find_repo_requested.connect(self._find_pack_repo)
        self.pack_view.show_in_catalog_requested.connect(self._find_library_in_catalog)
        self.pack_view.remove_requested.connect(self._remove_mod)
        self.pack_view.version_requested.connect(self._set_pack_mod_version)
        self.pack_view.browse_versions_requested.connect(self._browse_pack_mod_versions)
        self.pack_view.mod_history_requested.connect(self._show_mod_history)
        self.catalog_view.install_requested.connect(self._install_from_catalog)
        self.catalog_view.bundle_requested.connect(self._view_bundle)
        self.pack_view.bundled_details_requested.connect(self._bundled_details)
        self.catalog_view.refresh_clicked.connect(self._refresh_catalog)
        self.catalog_view.add_repo_clicked.connect(self._add_catalog_repo)
        self.catalog_view.remove_custom_requested.connect(self._remove_custom_catalog)
        self.catalog_view.hide_requested.connect(self._hide_catalog_mod)
        self.catalog_view.details_requested.connect(self._show_catalog_details)
        self.library_view.add_to_pack_requested.connect(self._add_library_mod)
        self.library_view.find_repo_requested.connect(self._find_library_repo)
        self.library_view.details_requested.connect(self._show_mod_details)
        self.library_view.delete_requested.connect(self._delete_artifact)
        self.library_view.rename_requested.connect(self._rename_library_mod)
        self.library_view.prune_requested.connect(self._prune_library)
        self.library_view.import_clicked.connect(self._import_local_mod)
        self.library_view.find_in_catalog_requested.connect(self._find_library_in_catalog)

        self.tabs = QTabWidget()
        self.tabs.addTab(self.pack_view, "Pack")
        self.tabs.addTab(self.config_view, "Config")
        self.tabs.addTab(self.catalog_view, "Catalog")

        self.readme_panel = ReadmePanel(
            lambda repo: fetch_readme_page(self.manager.http, repo),
            lambda: self.manager.config.token(),
        )
        self.readme_toggle = panel_toggle_button()
        self.readme_panel.settings_requested.connect(self._open_settings)
        for table in (self.catalog_view.table, self.pack_view.table):
            table.currentCellChanged.connect(self._sync_readme)
            # Filtering or switching packs refills rows in place without moving the current cell.
            table.model().dataChanged.connect(self._sync_readme)
        self.tabs.currentChanged.connect(self._sync_readme)

        self.splitter = QSplitter()
        self.splitter.addWidget(left)
        self.splitter.addWidget(self.tabs)
        self.splitter.addWidget(self.readme_panel)
        self.splitter.setCollapsible(2, False)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([260, 600, 340])
        self.setCentralWidget(self.splitter)
        pin_panel_button(self.readme_toggle, self, self.tabs)

        file_menu = self.menuBar().addMenu("File")
        settings_action = file_menu.addAction("Settings…")
        settings_action.setShortcut("Ctrl+,")
        settings_action.triggered.connect(self._open_settings)
        file_menu.addSeparator()
        import_mod_action = file_menu.addAction("Import mod file…")
        import_mod_action.triggered.connect(self._import_local_mod)
        import_game_action = file_menu.addAction("Import game plugins")
        import_game_action.setStatusTip("Create a ModPack from plugins currently in the game BepInEx folder")
        import_game_action.triggered.connect(self._import_game_plugins)
        self.export_logs_action = file_menu.addAction("Export logs…")
        self.export_logs_action.setStatusTip("Save available BepInEx, Unity Player and manager logs as a ZIP")
        self.export_logs_action.triggered.connect(self._export_logs)
        file_menu.addSeparator()
        quit_action = file_menu.addAction("Quit")
        quit_action.setShortcut("Ctrl+Q")
        quit_action.triggered.connect(self._quit)
        view_menu = self.menuBar().addMenu("View")
        self._readme_action = view_menu.addAction("README panel")
        self._readme_action.setCheckable(True)
        self._readme_action.toggled.connect(self.readme_toggle.setChecked)
        self.readme_toggle.toggled.connect(self._readme_action.setChecked)
        columns_menu = view_menu.addMenu("Columns")
        for title, view in (("Pack", self.pack_view), ("Catalog", self.catalog_view)):
            submenu = columns_menu.addMenu(title)
            submenu.aboutToShow.connect(lambda menu=submenu, layout=view.columns: (menu.clear(), layout.fill_menu(menu)))
        view_menu.addSeparator()
        text_size_menu = view_menu.addMenu("Text size")
        self._text_scale_actions = {}
        text_scale_group = QActionGroup(self)
        text_scale_group.setExclusive(True)
        for scale in TEXT_SCALES:
            action = text_size_menu.addAction(text_scale_label(scale))
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, value=scale: self._set_text_scale(value))
            text_scale_group.addAction(action)
            self._text_scale_actions[scale] = action
        text_size_menu.addSeparator()
        self._larger_text_action = text_size_menu.addAction("Larger")
        self._larger_text_action.setShortcuts([QKeySequence.StandardKey.ZoomIn, QKeySequence("Ctrl+=")])
        self._larger_text_action.triggered.connect(lambda: self._step_text_scale(1))
        self._smaller_text_action = text_size_menu.addAction("Smaller")
        self._smaller_text_action.setShortcut(QKeySequence.StandardKey.ZoomOut)
        self._smaller_text_action.triggered.connect(lambda: self._step_text_scale(-1))
        self._reset_text_action = text_size_menu.addAction("Reset size")
        self._reset_text_action.setShortcut("Ctrl+0")
        self._reset_text_action.triggered.connect(lambda: self._set_text_scale(DEFAULT_TEXT_SCALE))
        contrast_menu = view_menu.addMenu("Contrast")
        self._contrast_actions = {}
        contrast_group = QActionGroup(self)
        contrast_group.setExclusive(True)
        for mode, label in CONTRAST_OPTIONS:
            action = contrast_menu.addAction(label)
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, value=mode: self._set_contrast_mode(value))
            contrast_group.addAction(action)
            self._contrast_actions[mode] = action
        backup_menu = self.menuBar().addMenu("Backup")
        self.backup_action = backup_menu.addAction("Backup BepInEx")
        self.backup_action.setStatusTip(
            "Zip the current BepInEx folder (game install, or this pack if the game has none)"
        )
        self.backup_action.triggered.connect(self._backup_bepinex)
        self.restore_action = backup_menu.addAction("Restore BepInEx")
        self.restore_action.setStatusTip("Replace the current BepInEx folder from a backup zip")
        self.restore_action.triggered.connect(self._restore_bepinex)
        backup_menu.addSeparator()
        self.backup_saves_action = backup_menu.addAction("Backup saves")
        self.backup_saves_action.setStatusTip(
            "Zip Sailwind save slots from AppData (skips Unity logs)"
        )
        self.backup_saves_action.triggered.connect(self._backup_saves)
        self.restore_saves_action = backup_menu.addAction("Restore saves")
        self.restore_saves_action.setStatusTip(
            "Replace current Sailwind saves from a backup zip (backs up existing saves first)"
        )
        self.restore_saves_action.triggered.connect(self._restore_saves)
        downloads_menu = self.menuBar().addMenu("Tools")
        manage_downloads = downloads_menu.addAction("Manage downloads…")
        manage_downloads.setStatusTip("Open cached mod downloads")
        manage_downloads.triggered.connect(self._open_downloads)
        scan_action = downloads_menu.addAction("Check for mod updates")
        scan_action.setStatusTip("Check GitHub and GitLab for newer catalog versions")
        scan_action.triggered.connect(self._scan_updates)
        downloads_menu.addSeparator()
        self.dependencies_action = downloads_menu.addAction("Check dependencies")
        self.dependencies_action.triggered.connect(self._check_dependencies)
        self.pack_history_action = downloads_menu.addAction("Pack event history")
        self.pack_history_action.triggered.connect(self._show_pack_history)
        downloads_menu.addSeparator()
        open_appdata = downloads_menu.addAction("Open AppData")
        open_appdata.setStatusTip("Open the Sailwind Mod Synchronizer data folder in File Explorer")
        open_appdata.triggered.connect(self._open_appdata)
        self.open_profile_plugins_action = downloads_menu.addAction("Open plugins folder")
        self.open_profile_plugins_action.triggered.connect(self._open_profile_plugins)
        self.open_profile_plugins_action.setStatusTip("Open the selected ModPack's BepInEx plugins folder")
        self.open_profile_config_action = downloads_menu.addAction("Open config folder")
        self.open_profile_config_action.triggered.connect(self._open_profile_config)
        self.open_profile_config_action.setStatusTip("Open the selected ModPack's BepInEx config folder")
        self.open_profile_log_action = downloads_menu.addAction("Open latest log")
        self.open_profile_log_action.triggered.connect(self._open_profile_log)
        self.open_profile_log_action.setStatusTip("Open the selected ModPack's BepInEx log in your default application")
        self._profile_open_actions = [
            self.open_profile_plugins_action, self.open_profile_config_action, self.open_profile_log_action,
        ]
        downloads_menu.addSeparator()
        hidden_mods = downloads_menu.addAction("Hidden mods")
        hidden_mods.setStatusTip("Show catalog mods you hid, and unhide them")
        hidden_mods.triggered.connect(self._manage_hidden_mods)
        downloads_menu.addSeparator()
        clear_cache = downloads_menu.addAction("Clear cache…")
        clear_cache.setStatusTip("Delete downloaded catalogs, mods, BepInEx packs and app updates")
        clear_cache.triggered.connect(self._clear_cache)
        help_menu = self.menuBar().addMenu("Help")
        check_updates = help_menu.addAction("Check for updates…")
        check_updates.triggered.connect(self._check_for_updates)
        changelog = help_menu.addAction("Change log")
        changelog.setStatusTip("See what changed in each version")
        changelog.triggered.connect(self._show_changelog)
        help_menu.addSeparator()
        test_splash = help_menu.addAction("Test splash screen")
        test_splash.setStatusTip("Show the Play splash without launching Sailwind")
        test_splash.triggered.connect(self._test_splash)
        help_menu.addSeparator()
        about = help_menu.addAction("About")
        about.triggered.connect(self._about)
        self._bulk_actions = [
            settings_action, self.backup_action, self.restore_action,
            self.backup_saves_action, self.restore_saves_action, import_game_action,
            import_mod_action, scan_action, check_updates, hidden_mods, clear_cache, self.export_logs_action,
        ]
        self._pack_buttons = [
            layout.itemAt(index).widget()
            for layout in (pack_buttons, io_buttons, share_buttons)
            for index in range(layout.count())
        ]
        self.statusBar().showMessage("Ready")

        self._reload_packs()
        if not self.pack_list.count():
            self._reload_views()
        restore_window_state(self, self.splitter, paths=self.manager.paths)
        self._columns = {"pack": self.pack_view.columns, "catalog": self.catalog_view.columns}
        restore_table_columns(self._columns, paths=self.manager.paths)
        # Save column changes soon after they happen, not only on close: with
        # the tray on, signing out of Windows can end the app without a close.
        self._save_columns_timer = QTimer(self)
        self._save_columns_timer.setSingleShot(True)
        self._save_columns_timer.setInterval(500)
        self._save_columns_timer.timeout.connect(self._save_columns)
        for layout in self._columns.values():
            layout.changed.connect(self._save_columns_timer.start)
        # On a screen too narrow for the README beside the tabs, start with the tabs; the README
        # opens expanded from its button.
        show_readme = self.manager.config.show_readme and self._readme_fits()
        self.readme_toggle.setChecked(show_readme)
        self.readme_panel.setVisible(show_readme)
        self.readme_toggle.toggled.connect(self._set_readme_visible)
        self.readme_panel.expand_button.toggled.connect(self._set_readme_expanded)
        if not self.manager.catalog:
            self._refresh_catalog()
        else:
            QTimer.singleShot(CATALOG_REFRESH_START_DELAY_MS, self._maybe_refresh_catalog)
        QTimer.singleShot(4000, self._maybe_check_updates)
        QTimer.singleShot(4500, self._check_installed_base_game)
        QTimer.singleShot(AUTO_SCAN_START_DELAY_MS, self._maybe_auto_scan_mods)
        self._periodic_checks = QTimer(self)
        self._periodic_checks.setInterval(PERIODIC_CHECK_INTERVAL_MS)
        self._periodic_checks.timeout.connect(self._run_periodic_checks)
        self._periodic_checks.start()
        self._apply_tray_setting()
        self._apply_appearance()

    def current_pack_id(self) -> str | None:
        item = self.pack_list.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._tray is not None and not self._quitting:
            event.ignore()
            self.hide()
            return
        if self._bulk_pack_id is not None:
            event.ignore()
            self.statusBar().showMessage("Wait for the mod changes to finish before closing.")
            return
        if not self.config_view.leave():
            event.ignore()
            return
        self._downloads._allow_close = True
        self._downloads.close()
        save_window_state(self, self.splitter, paths=self.manager.paths)
        self._save_columns()
        if self._tray is not None:
            self._tray.hide()
        super().closeEvent(event)

    def _save_columns(self) -> None:
        self._save_columns_timer.stop()
        save_table_columns(self._columns, paths=self.manager.paths)

    def show_at_launch(self, *, tray: bool) -> None:
        """Show the window, or leave it in the tray for a sign-in start when the tray is on."""
        if tray and self._tray is not None:
            return
        self.show()

    def _tray_enabled(self) -> bool:
        return self.manager.config.use_tray and tray_available()

    def _apply_tray_setting(self) -> None:
        enabled = self._tray_enabled()
        QApplication.setQuitOnLastWindowClosed(not enabled)
        if enabled and self._tray is None:
            tray = QSystemTrayIcon(self.windowIcon(), self)
            tray.setToolTip(APP_NAME)
            menu = QMenu(self)
            menu.addAction("Show").triggered.connect(self._show_from_tray)
            menu.addAction("Quit").triggered.connect(self._quit)
            tray.setContextMenu(menu)
            tray.activated.connect(self._on_tray_activated)
            tray.show()
            self._tray = tray
        elif not enabled and self._tray is not None:
            self._tray.hide()
            self._tray.deleteLater()
            self._tray = None
            self._game_watcher.stop()
            if not self.isVisible():
                self._show_from_tray()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._show_from_tray()

    def _show_from_tray(self) -> None:
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def _return_from_tray(self) -> None:
        """Bring the window back after Sailwind closes, without taking focus."""
        if self.isVisible():
            return
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.show()
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)

    def _quit(self) -> None:
        self._quitting = True
        if self.close():
            QApplication.quit()
            return
        self._quitting = False
        self._show_from_tray()

    def _reload_packs(self, select_id: str | None = None) -> None:
        current = select_id or self.current_pack_id() or self.manager.config.last_pack_id
        self.pack_list.blockSignals(True)
        self.pack_list.clear()
        selected = None
        for pack in self.manager.packs.list_packs():
            label = pack.name + ("  ·  Installed to Basegame" if pack.id == self.manager.config.installed_pack_id else "")
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, pack.id)
            self.pack_list.addItem(item)
            if pack.id == current:
                selected = item
        self.pack_list.blockSignals(False)
        self._refresh_launch_buttons()
        if selected:
            self.pack_list.setCurrentItem(selected)
            self.pack_list.scrollToItem(selected)
        elif self.pack_list.count():
            self.pack_list.setCurrentRow(0)

    def _reload_views(self) -> None:
        pack_id = self.current_pack_id()
        if self._bulk_pack_id is not None:
            return
        pack = self.manager.packs.get(pack_id) if pack_id else None
        missing = {mod.guid for mod in self.manager.missing_mods(pack)}
        library = self.manager.library.list_mods()
        library_version_rows = {
            pinned.guid: self.manager.library_versions(pinned.guid, pinned.repo, library)
            for pinned in (pack.mods if pack else [])
        }
        all_packs = self.manager.packs.list_packs()
        display_names = {
            item.guid: self.manager.mod_display_name(
                item.guid,
                plugin_folders=list(item.meta.plugin_folders),
                repo=item.meta.repo,
                library_entries=library,
                packs=all_packs,
            )
            for item in library
        }
        if pack:
            for pinned in pack.mods:
                if pinned.guid in display_names:
                    continue
                display_names[pinned.guid] = self.manager.mod_display_name(
                    pinned.guid,
                    plugin_folders=list(pinned.plugin_folders),
                    repo=pinned.repo,
                    library_entries=library,
                    packs=all_packs,
                )
        prereleases = self.manager.config.prerelease_updates
        self._inventory = None
        self._package_names = display_names
        if pack:
            self._schedule_pack_plugin_prefetch(pack_id)
        self.pack_view.set_pack(
            pack, self.manager.catalog, missing, library_version_rows, display_names, prereleases=prereleases
        )
        self.catalog_view.set_data(
            self.manager.catalog, pack, self.manager.config.hidden_catalog_mods, prereleases=prereleases
        )
        self.config_view.set_pack(
            pack.name if pack else "", self._config_dir(pack_id) if pack else None
        )
        if pack:
            self._schedule_pack_plugin_prefetch(pack_id)
        self.pack_view.set_other_pack_updates(
            sum(len(guids) for guids in self._other_pack_updates(pack_id).values())
        )
        self._library_view_dirty = True
        if self._downloads.isVisible():
            pinned_keys = {pinned.guid: self.manager.library.pinned_key(pinned) for pinned in (pack.mods if pack else [])}
            self.library_view.set_entries(library, pack, display_names, pinned_keys)
            self._library_view_dirty = False
        game = self.manager.game_dir()
        if game:
            installed = self._installed_pack_name()
            suffix = f"  ·  Base game: {installed}" if installed else ""
            self.statusBar().showMessage(f"Game: {game}{suffix}")
        else:
            self.statusBar().showMessage("Set the Sailwind folder in Settings")
        self._update_pack_updates_hint()
        self._update_bulk_actions_availability()
        recovery = self.manager.bulk_recovery_path(pack_id) if pack_id else None
        self.play_button.setEnabled(pack is not None and recovery is None and not self._busy)
        self.play_button.setToolTip(
            f"Profile recovery required: {recovery}" if recovery else "Launch Sailwind with the selected ModPack"
        )

    def _update_bulk_actions_availability(self) -> None:
        self._refresh_launch_buttons()
        for action in self._profile_open_actions:
            action.setEnabled(bool(self.current_pack_id()))
        selected = bool(self.current_pack_id()) and not self._busy
        self.export_logs_action.setEnabled(selected)
        self.pack_history_action.setEnabled(selected)
        self.dependencies_action.setEnabled(selected and not self._mod_scan_running and self.pack_view.table.rowCount() > 0)
        self.pack_view.set_actions_blocked(
            self._busy or self._mod_scan_running,
            "Checking for updates…" if self._mod_scan_running else "",
        )

    def _update_pack_updates_hint(self) -> None:
        count = self.pack_view.available_updates()
        if count:
            label = "1 mod update available" if count == 1 else f"{count} mod updates available"
            self._updates_hint.setText(label)
            self._updates_hint.show()
        else:
            self._updates_hint.hide()

    def _on_pack_selected(self) -> None:
        if self._bulk_pack_id is not None:
            # Also reject programmatic/accessibility changes; do not save the
            # rejected selection or show a pack different from the active task.
            self._select_pack_quietly(self._bulk_pack_id)
            return
        pack_id = self.current_pack_id()
        shown = self._shown_pack_id
        if pack_id != shown and self.config_view.has_changes():
            # Background tasks can reload the views while the question is open; keep them on the pack it is about.
            self._select_pack_quietly(shown)
            if not self.config_view.leave():
                # A click finishes selecting its row after this returns.
                QTimer.singleShot(0, lambda: self._select_pack_quietly(shown))
                return
            self._select_pack_quietly(pack_id)
        if pack_id != shown:
            self._edit_when_ready = ""
        self._shown_pack_id = pack_id
        if pack_id:
            self.manager.config.last_pack_id = pack_id
            self.manager.save_config()
        self._reload_views()

    def _select_pack_quietly(self, pack_id: str | None) -> None:
        blocked = self.pack_list.blockSignals(True)
        for row in range(self.pack_list.count()):
            item = self.pack_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == pack_id:
                self.pack_list.setCurrentItem(item)
                break
        self.pack_list.blockSignals(blocked)

    def _edit_mod_config(self, guid: str) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            return
        reading = self._prefetch_timer.isActive() or pack_id in self._reading_plugins
        if reading or not self.config_view.is_ready():
            self._edit_when_ready = guid
            self.tabs.setCurrentWidget(self.config_view)
            return
        if self.config_view.show_mod(guid):
            self.tabs.setCurrentWidget(self.config_view)
            return
        QMessageBox.information(
            self, "No settings yet",
            f"{self.manager.mod_display_name(guid)} has no settings file in this pack. "
            "Mods that have settings create the file the first time you play.",
        )

    @_unless_bulk_running
    def _choose_settings_to_copy(self, settings: list, checked: bool) -> None:
        source_id = self.current_pack_id()
        others = [pack for pack in self.manager.packs.list_packs() if pack.id != source_id]
        if not source_id or not others:
            QMessageBox.information(self, "Copy settings", "Create another pack to copy settings to.")
            return
        source = self.manager.packs.get(source_id).name
        files = {file.path.name: file for file in self.config_view.files()}
        guids = {name: file_guid(file).casefold() for name, file in files.items()}

        def has_mod(pack_id: str):
            owners = self.manager.plugin_owners(pack_id)
            return lambda name: guids[name] == "bepinex" or guids[name] in owners

        def compare(progress):
            targets = []
            for pack in others:
                writes, without = plan_copy(self._config_dir(pack.id), settings, has_mod(pack.id))
                differing = {(setting.file, *setting.key) for group in writes.values() for setting in group}
                targets.append(CopyTarget(pack.id, pack.name, differing, set(without)))
            return targets

        def choose(targets):
            self.statusBar().clearMessage()
            dialog = CopySettingsDialog(
                source, settings, {name: file.name for name, file in files.items()}, targets, self, checked=checked,
            )
            if not dialog.exec():
                return
            if game_process_running():
                QMessageBox.warning(
                    self, "Close Sailwind first",
                    "Sailwind is open and could overwrite these settings. Close it, then copy again.",
                )
                return
            chosen, pack_ids = dialog.settings(), dialog.pack_ids()
            names = {pack.id: pack.name for pack in others}

            def copy(progress):
                return [(names[pack_id], copy_settings(self._config_dir(pack_id), chosen, has_mod(pack_id)))
                        for pack_id in pack_ids]

            self._run(copy, self._settings_copied, "Copying settings…")

        self._run(compare, choose, "Comparing settings…")

    def _settings_copied(self, results) -> None:
        changed = [(name, result.changed) for name, result in results if result.changed]
        summary = (
            "Copied settings: " + ", ".join(f"{count} changed in {name}" for name, count in changed)
            if changed else "No settings needed to change"
        )
        failed = [f"{name}: {line}" for name, result in results for line in result.failed]
        if failed:
            QMessageBox.warning(self, "Could not copy every setting", "\n".join(failed))
        self.statusBar().showMessage(summary)

    def _config_dir(self, pack_id: str) -> Path:
        return self.manager.packs.plugins_dir(pack_id).parent / "config"

    def _schedule_pack_plugin_prefetch(self, pack_id: str) -> None:
        self._plugin_generation += 1
        self._pending_prefetch_pack_id = pack_id
        self._prefetch_timer.start(250)

    def _run_pending_plugin_prefetch(self) -> None:
        pack_id = self._pending_prefetch_pack_id
        self._pending_prefetch_pack_id = None
        if self._quitting or not pack_id:
            return
        if pack_id in self._reading_plugins:
            self._schedule_pack_plugin_prefetch(pack_id)
            return
        self._reading_plugins.add(pack_id)
        generation = self._plugin_generation

        def read() -> None:
            try:
                owners = self.manager.plugin_inventory(self.manager.packs.get(pack_id))
            except Exception:
                log.exception("Could not read the plugins of %s", pack_id)
                owners = None
            if isValid(self):
                self._plugins_read.emit(pack_id, (generation, owners))

        # Reading every mod's DLLs takes seconds in a large pack; do it after the UI paints so removing/disabling doesn't wait.
        threading.Thread(target=read, name="sailwind-mod-sync-plugins", daemon=True).start()

    def _pack_plugins_read(self, pack_id: str, result) -> None:
        self._reading_plugins.discard(pack_id)
        generation, inventory = result if isinstance(result, tuple) else (self._plugin_generation, result)
        if pack_id != self.current_pack_id() or generation != self._plugin_generation:
            return
        if inventory is not None:
            self._inventory = inventory
            self.config_view.set_owners(inventory.owners())
            bundles = inventory.children()
            self.pack_view.set_bundles(bundles)
            self.catalog_view.set_bundles(inventory, self._package_names)
        elif not self.config_view.is_ready():
            self.config_view.set_owners({mod.guid.casefold(): mod.guid for mod in self.manager.packs.get(pack_id).mods})
        wanted, self._edit_when_ready = self._edit_when_ready, ""
        if wanted and self.tabs.currentWidget() is self.config_view:
            self._edit_mod_config(wanted)

    @_unless_bulk_running
    def _open_settings(self) -> None:
        dialog = SettingsDialog(self.manager.config, self.manager.paths, self)
        if dialog.exec():
            dialog.apply_to(self.manager.config)
            self.manager.save_config()
            try:
                dialog.apply_startup()
            except OSError as exc:
                QMessageBox.warning(self, "Start when I sign in", f"Could not change the startup setting: {exc}")
            self.manager.reload_http()
            self._apply_appearance()
            self._reload_views()
            self._apply_tray_setting()
            self.readme_panel.refresh()

    def _set_text_scale(self, scale: int) -> None:
        if self.manager.config.text_scale == scale:
            return
        self.manager.config.text_scale = scale
        self.manager.save_config()
        self._apply_appearance()

    def _step_text_scale(self, delta: int) -> None:
        target = step_text_scale(self.manager.config.text_scale, delta)
        self._set_text_scale(target)

    def _set_contrast_mode(self, mode: str) -> None:
        if self.manager.config.contrast_mode == mode:
            return
        self.manager.config.contrast_mode = mode
        self.manager.save_config()
        self._apply_appearance()

    def _apply_appearance(self) -> None:
        app = QApplication.instance()
        scale, mode = self.manager.config.text_scale, self.manager.config.contrast_mode
        resized = False
        if isinstance(app, QApplication):
            resized = current_text_scale(app) != scale
            scale, mode = apply_appearance(app, scale, mode)
            self.manager.config.text_scale = scale
            self.manager.config.contrast_mode = mode
        for value, action in self._text_scale_actions.items():
            action.setChecked(value == scale)
        self._larger_text_action.setEnabled(scale < TEXT_SCALES[-1])
        self._smaller_text_action.setEnabled(scale > TEXT_SCALES[0])
        self._reset_text_action.setEnabled(scale != DEFAULT_TEXT_SCALE)
        for value, action in self._contrast_actions.items():
            action.setChecked(value == mode)
        apply_view_contrast(self.pack_list, mode)
        self.play_button.setMinimumHeight(int(round(48 * (scale / 100.0))))
        self.pack_view.apply_appearance(mode, scale)
        self.catalog_view.apply_appearance(mode, scale)
        self.library_view.apply_appearance(mode, scale)
        self.config_view.apply_appearance(mode)
        toggle_size = self.readme_panel.apply_appearance(scale)
        scale_panel_button(self.readme_toggle, scale, match_height=toggle_size)
        if resized:
            self._fit_readme()

    def _fit_readme(self) -> None:
        """Close the README when larger text leaves it no room beside the tabs, and reopen it when it fits."""
        if self.readme_panel.expand_button.isChecked():
            return
        was_shown = self.readme_toggle.isChecked()
        self.setUpdatesEnabled(False)
        try:
            # Widths stay at the old text size until the layouts settle. Hide the README first, so settling
            # them can't widen the window to make room for it.
            self.readme_panel.hide()
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            show = self.manager.config.show_readme and self._readme_fits()
            self.readme_toggle.blockSignals(True)
            self.readme_toggle.setChecked(show)
            self.readme_toggle.blockSignals(False)
            self._readme_action.setChecked(show)
            self.readme_panel.setVisible(show)
        finally:
            self.setUpdatesEnabled(True)
        if show and not was_shown:
            self._sync_readme()

    def _readme_fits(self) -> bool:
        """True when the screen has room for the README panel beside the Pack and Catalog tabs."""

        def least(widget: QWidget) -> int:
            return max(widget.minimumSizeHint().width(), widget.minimumWidth())

        frame = max(0, self.width() - self.splitter.width())
        needed = (least(self._pack_panel) + least(self.tabs) + least(self.readme_panel)
                  + 2 * self.splitter.handleWidth() + frame)
        screen = self.screen()
        return screen is None or needed <= screen.availableGeometry().width()

    def _set_readme_expanded(self, expanded: bool) -> None:
        """Show the README in place of the tabs, or beside them again."""
        if not expanded and self.readme_panel.isVisible() and not self._readme_fits():
            # No room beside the tabs: collapsing closes the README instead of widening the window.
            self.readme_toggle.setChecked(False)
            return
        self.tabs.setVisible(not expanded)

    def _show_readme_expanded(self, expanded: bool) -> None:
        button = self.readme_panel.expand_button
        button.blockSignals(True)
        button.setChecked(expanded)
        button.setText("Collapse" if expanded else "Expand")
        button.blockSignals(False)
        self.tabs.setVisible(not expanded)

    def _set_readme_visible(self, visible: bool) -> None:
        # On a screen too narrow for both, the README opens expanded rather than widening the window.
        self._show_readme_expanded(visible and not self._readme_fits())
        self.readme_panel.setVisible(visible)
        self.manager.config.show_readme = visible
        self.manager.save_config()
        if visible:
            self._sync_readme()

    def _sync_readme(self, *_args) -> None:
        if self.readme_panel.isHidden():
            return
        view = self.tabs.currentWidget()
        selected = view.selected_mod() if view in (self.catalog_view, self.pack_view) else None
        name, repo = selected or ("", "")
        self.readme_panel.show_mod(name, repo)

    def _show_changelog(self) -> None:
        ChangelogDialog(self).exec()

    def _about(self) -> None:
        QMessageBox.about(
            self,
            "About",
            (
                f"{APP_NAME} {APP_VERSION} — Unofficial preview by Skeptic043\n"
                "https://github.com/Skeptic043/SailwindModSynchronizer\n\n"
                "Keeps Sailwind vanilla and launches isolated Doorstop ModPacks.\n\n"
                "MIT License — copy, modify, redistribute, or sell freely.\n\n"
                f"{APP_REPO}"
            ),
        )

    def _maybe_check_updates(self) -> None:
        config = self.manager.config
        if not config.check_for_updates:
            return
        if not update_check_due(config.last_update_check):
            return
        if self._busy:
            QTimer.singleShot(4000, self._maybe_check_updates)
            return
        self._start_silent_update_check()

    def _start_silent_update_check(self) -> None:
        if self._update_bridge is not None:
            return
        log.info("Checking GitHub for app updates")
        bridge = TaskBridge(self)
        self._update_bridge = bridge
        queued = Qt.ConnectionType.QueuedConnection
        bridge.finished.connect(self._silent_update_found, queued)
        bridge.failed.connect(self._silent_update_failed, queued)
        run_background(lambda progress: self._lookup_app_update(False, progress), bridge)

    def _lookup_app_update(self, ignore_skipped: bool, progress) -> object:
        return find_app_update(
            self.manager.http,
            current_version=APP_VERSION,
            skipped_version=self.manager.config.skipped_update_version,
            ignore_skipped=ignore_skipped,
            paths=self.manager.paths,
            progress=progress,
        )

    @Slot(object)
    def _silent_update_found(self, result: object) -> None:
        self._update_bridge = None
        self.manager.config.last_update_check = utc_now_iso()
        self.manager.save_config()
        if isinstance(result, AppUpdate):
            self._offer_app_update(result)

    @Slot(str)
    def _silent_update_failed(self, message: str) -> None:
        self._update_bridge = None
        log.warning("App update check failed: %s", message)

    def _check_for_updates(self) -> None:
        self._run(
            lambda progress: self._lookup_app_update(True, progress),
            self._manual_update_checked,
            "Checking for updates…",
        )

    def _manual_update_checked(self, result: object) -> None:
        self.manager.config.last_update_check = utc_now_iso()
        self.manager.save_config()
        if isinstance(result, AppUpdate):
            self._offer_app_update(result)
            return
        QMessageBox.information(
            self,
            "Up to date",
            f"No newer official release was found for {APP_NAME} {APP_VERSION}.",
        )

    def _offer_app_update(self, update) -> None:
        if self._bulk_pack_id is not None:
            QTimer.singleShot(1000, lambda: self._offer_app_update(update))
            return
        dialog = UpdateDialog(update, self)
        dialog.exec()
        choice = dialog.choice()
        if choice == SKIP:
            self.manager.config.skipped_update_version = update.version
            self.manager.save_config()
            self.statusBar().showMessage(f"Skipping {update.version_raw}")
            return
        if choice == OPEN:
            open_web_url(update.html_url, self)
            return
        if choice != UPDATE:
            return
        self._run(
            lambda progress: download_and_stage_update(
                self.manager.http, update, self.manager.paths, progress=progress
            ),
            self._install_app_update,
            f"Downloading {update.version_raw}…",
        )

    def _install_app_update(self, payload: object) -> None:
        if not isinstance(payload, Path):
            QMessageBox.warning(self, "Update failed", "The update payload was not a folder.")
            return
        if not self.config_view.leave():
            self.statusBar().showMessage("Update cancelled")
            return
        if not restarts_after_update():
            QMessageBox.information(
                self,
                "Update ready",
                "Sailwind Mod Synchronizer will close now and finish updating. "
                "Start it again from your Steam library whenever you like: if the update "
                "is still finishing, it opens as soon as it's done.",
            )
        try:
            launch_apply_and_exit(payload)
        except Exception as exc:
            QMessageBox.critical(self, "Update failed", str(exc))
            return
        self.statusBar().showMessage("Installing update…")
        app = QApplication.instance()
        if app is not None:
            self._quitting = True
            QTimer.singleShot(300, app.quit)

    @_unless_bulk_running
    def _new_pack(self) -> None:
        name, ok = QInputDialog.getText(self, "New ModPack", "Name:")
        if not ok or not name.strip():
            return
        pack = self.manager.packs.create(name.strip())
        self.manager.config.last_pack_id = pack.id
        self.manager.save_config()
        self._reload_packs(select_id=pack.id)
        self._reload_views()

    @_unless_bulk_running
    def _duplicate_pack(self) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            return
        if not self.config_view.leave():
            return
        source = self.manager.packs.get(pack_id)
        name, ok = QInputDialog.getText(self, "Duplicate ModPack", "Name:", text=f"{source.name} copy")
        if not ok or not name.strip():
            return
        try:
            pack = self.manager.packs.duplicate(pack_id, name.strip())
        except Exception as exc:
            QMessageBox.warning(self, "Could not duplicate ModPack", str(exc))
            self._reload_packs()
            self._reload_views()
            return
        self.manager.config.last_pack_id = pack.id
        self.manager.save_config()
        self._reload_packs(select_id=pack.id)
        self._reload_views()
        self.statusBar().showMessage(f"Duplicated as {pack.name}")

    def _rename_pack(self) -> None:
        pack_id = self.current_pack_id()
        if self._bulk_pack_id is not None:
            self.statusBar().showMessage("Wait for the mod changes to finish.")
            return
        if not pack_id:
            return
        pack = self.manager.packs.get(pack_id)
        name, ok = QInputDialog.getText(self, "Rename ModPack", "Name:", text=pack.name)
        if not ok:
            return
        new_name = name.strip()
        if not new_name or new_name == pack.name:
            return
        try:
            self.manager.packs.rename(pack_id, new_name)
        except BulkRollbackError as exc:
            QMessageBox.warning(self, "Could not rename ModPack", str(exc))
            return
        self._reload_packs()
        if not self.pack_list.count():
            self._reload_views()
        self.statusBar().showMessage(f"Renamed to {new_name}")

    @_unless_bulk_running
    def _delete_pack(self) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            return
        pack = self.manager.packs.get(pack_id)
        if QMessageBox.question(self, "Delete ModPack", f"Delete {pack.name}?") != QMessageBox.StandardButton.Yes:
            return
        try:
            self.manager.on_pack_deleted(pack_id)
            self.manager.packs.delete(pack_id)
        except BulkRollbackError as exc:
            QMessageBox.warning(self, "Could not delete ModPack", str(exc))
            return
        if not self.manager.packs.list_packs():
            created = self.manager.packs.ensure_default()
            self.manager.config.last_pack_id = created.id
        self.manager.save_config()
        self._reload_packs()
        if not self.pack_list.count():
            self._reload_views()

    @_unless_bulk_running
    def _pack_context_menu(self, pos) -> None:
        item = self.pack_list.itemAt(pos)
        if item is not None:
            self.pack_list.setCurrentItem(item)
        menu = QMenu(self)
        pack_id = self.current_pack_id()
        installed_id = self.manager.config.installed_pack_id
        copy_action = menu.addAction("Copy ModPack to clipboard")
        paste_action = menu.addAction("Paste ModPack from clipboard")
        copy_action.setEnabled(pack_id is not None)
        menu.addSeparator()
        install_action = menu.addAction("Install Modpack to Basegame")
        install_action.setEnabled(pack_id is not None and pack_id != installed_id and not self._busy)
        uninstall_action = menu.addAction("Uninstall from Basegame")
        uninstall_action.setEnabled(pack_id is not None and pack_id == installed_id and not self._busy)
        vanilla_action = menu.addAction("Launch vanilla")
        vanilla_action.setVisible(bool(installed_id))
        chosen = menu.exec(self.pack_list.mapToGlobal(pos))
        if chosen == copy_action:
            self._copy_pack()
        elif chosen == paste_action:
            self._paste_pack()
        elif chosen == install_action:
            self._install_to_basegame()
        elif chosen == uninstall_action:
            self._uninstall_from_basegame()
        elif chosen == vanilla_action:
            self._play_vanilla()

    @_unless_bulk_running
    def _copy_pack(self) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            QMessageBox.warning(self, "No pack", "Select a ModPack to copy.")
            return
        pack = self.manager.packs.get(pack_id)
        try:
            text = self.manager.share_pack_text(pack_id)
        except Exception as exc:
            QMessageBox.critical(self, "Copy failed", str(exc))
            return
        QApplication.clipboard().setText(text)
        chars = len(text)
        self.statusBar().showMessage(f"Copied {pack.name} to clipboard ({chars} characters)")
        if chars > DISCORD_MESSAGE_LIMIT:
            QMessageBox.information(
                self,
                "Copied ModPack",
                (
                    f"{pack.name} is on the clipboard ({chars} characters).\n\n"
                    "That is over Discord's usual 2000-character message limit. "
                    "Paste into a Discord code snippet, or use Export for a file."
                ),
            )

    @_unless_bulk_running
    def _paste_pack(self) -> None:
        text = QApplication.clipboard().text()
        try:
            parse_share_text(text)
        except ValueError as exc:
            QMessageBox.warning(self, "Paste ModPack", str(exc))
            return

        def work(progress):
            return self.manager.import_pack_text(text, progress=progress)

        self._run(work, self._imported, "Importing ModPack…")

    @_unless_bulk_running
    def _export_pack(self) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            return
        if not self.config_view.leave():
            return
        pack = self.manager.packs.get(pack_id)
        dialog = ExportDialog(pack.name, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        kind = dialog.kind()
        if kind is ExportKind.MOD_LIST and not pack.mods:
            self.statusBar().showMessage("Pack has no mods to export")
            return
        if kind is ExportKind.RECIPE:
            file_filter = "ModPack JSON (*.json)"
        elif kind is ExportKind.MOD_LIST:
            file_filter = "Text file (*.txt)"
        else:
            file_filter = "ModPack bundle (*.zip)"
        path, _ = QFileDialog.getSaveFileName(self, "Export ModPack", f"{pack.id}{kind.suffix}", file_filter)
        if not path:
            return
        dest = Path(path)
        if dest.suffix.lower() != kind.suffix:
            dest = dest.with_suffix(kind.suffix)
        if kind is ExportKind.MOD_LIST:
            try:
                self.manager.export_mod_list(pack_id, dest)
            except Exception as exc:
                QMessageBox.critical(self, "Export failed", str(exc))
                return
            self.statusBar().showMessage(f"Exported {dest}")
            return
        if kind is ExportKind.RECIPE:
            try:
                self.manager.export_pack(pack_id, dest)
            except Exception as exc:
                QMessageBox.critical(self, "Export failed", str(exc))
                return
            self.statusBar().showMessage(f"Exported {dest}")
            return

        def work(progress):
            return self.manager.export_pack(
                pack_id, dest, bundle=True, include_context=kind is ExportKind.FULL, progress=progress
            )

        self._run(work, lambda path: self.statusBar().showMessage(f"Exported {path}"), "Exporting ModPack bundle…")

    @_unless_bulk_running
    def _import_pack(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import ModPack",
            "",
            "ModPack (*.json *.zip)",
        )
        if not path:
            return
        log.info("User chose pack import %s", path)

        def work(progress):
            return self.manager.import_pack(Path(path), progress=progress)

        self._run(work, self._imported, "Importing ModPack…")

    def _imported(self, pack, *, check: bool = True) -> None:
        self.manager.config.last_pack_id = pack.id
        self.manager.save_config()
        self._reload_packs(select_id=pack.id)
        self._reload_views()
        missing = self.manager.missing_mods(pack)
        if missing:
            self.statusBar().showMessage(
                f"Imported {pack.name} · {len(missing)} missing mod(s) — use Import on the Pack tab"
            )
        else:
            self.statusBar().showMessage(f"Imported {pack.name}")
        self._warn_unmatched_folders()

        if check:
            self._add_imported_dependencies(pack.id, pack.name, [pin.guid for pin in pack.mods])

    @_unless_bulk_running
    def _check_dependencies(self) -> None:
        if pack_id := self.current_pack_id():
            self._add_imported_dependencies(pack_id, self.manager.packs.get(pack_id).name, None)

    def _add_imported_dependencies(self, pack_id: str, name: str, guids: list[str] | None) -> None:
        def check(progress):
            plan = self.manager.imported_dependency_plan(pack_id, guids)
            if not plan:
                return True
            self.manager.review_dependencies(
                pack_id, plan, lambda p: self._gui_call(self._ask_dependencies, p, name, True),
                progress=progress, resolve_conflicts=self._resolve_file_conflicts,
                resolve_unowned_folders=self._resolve_unowned_folders,
            )
            return not self.manager.imported_dependency_plan(pack_id, guids)

        def finished(clean):
            self._reload_views()
            if guids is None or not clean:
                message = "No missing dependencies found" if clean else "Some dependencies are unresolved"
                self.statusBar().showMessage(f"{name} · {message}")

        self._run(check, finished, f"Checking dependencies for {name}…")

    @_unless_bulk_running
    def _import_game_plugins(self) -> None:
        game = self.manager.game_dir()
        default_path = str(game / "BepInEx" / "plugins") if game is not None else ""
        dialog = ImportPluginsDialog(default_path, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        name = dialog.pack_name()
        plugins_dir = dialog.plugins_dir()

        def work(progress):
            return self.manager.import_game_plugins(
                pack_name=name,
                plugins_dir=plugins_dir,
                progress=progress,
            )

        self._run(work, self._game_plugins_imported, "Importing installed plugins…")

    def _game_plugins_imported(self, result) -> None:
        pack = result.pack
        self._imported(pack, check=False)
        if result.skipped_plugins:
            QMessageBox.warning(
                self,
                "Some plugins were skipped",
                f"Imported {pack.name}. These files or folders could not be imported:\n\n"
                + "\n\n".join(result.skipped_plugins),
            )
        pack = self.manager.packs.get(pack.id)
        self._offer_catalog_association(list(pack.mods), pack_id=pack.id)
        pack = self.manager.packs.get(pack.id)
        self._add_imported_dependencies(pack.id, pack.name, [pin.guid for pin in pack.mods])

    @_unless_bulk_running
    def _backup_bepinex(self) -> None:
        pack_id = self.current_pack_id()
        try:
            source, kind = self.manager.resolve_bepinex_folder(pack_id)
        except FileNotFoundError as exc:
            QMessageBox.warning(self, "No BepInEx folder", str(exc))
            return
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        label = "game" if kind == "game" else "pack"
        default = self.manager.paths.backups_dir / f"BepInEx-{label}-{stamp}.zip"
        self.manager.paths.backups_dir.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Backup BepInEx folder",
            str(default),
            "Zip archive (*.zip)",
        )
        if not path:
            return
        dest = Path(path)
        if dest.suffix.lower() != ".zip":
            dest = dest.with_suffix(".zip")

        def work(progress):
            return self.manager.backup_bepinex(dest, pack_id=pack_id, source=source, progress=progress)

        self._run(work, self._bepinex_backed_up, f"Backing up {source}…")

    def _bepinex_backed_up(self, result) -> None:
        extra = f" ({result.skipped} skipped)" if result.skipped else ""
        self.statusBar().showMessage(f"Backed up {result.file_count} files{extra} to {result.dest}")
        QMessageBox.information(
            self,
            "Backup complete",
            f"Saved {result.file_count} files from\n{result.source}\n\nto\n{result.dest}{extra}",
        )

    @_unless_bulk_running
    def _restore_bepinex(self) -> None:
        start = str(self.manager.paths.backups_dir)
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Restore BepInEx backup",
            start,
            "Zip archive (*.zip)",
        )
        if not path:
            return
        archive = Path(path)
        try:
            inspect_bepinex_zip(archive)
        except BackupError as exc:
            QMessageBox.critical(self, "Not a BepInEx backup", str(exc))
            return
        pack_id = self.current_pack_id()
        try:
            dest, kind = self.manager.resolve_bepinex_restore_target(pack_id)
        except FileNotFoundError as exc:
            QMessageBox.warning(self, "No restore location", str(exc))
            return
        where = "the Sailwind BepInEx folder" if kind == "game" else "this ModPack's BepInEx folder"
        if (
            QMessageBox.question(
                self,
                "Restore BepInEx",
                f"Replace {where}?\n\n{dest}\n\nClose Sailwind first. This cannot be undone except by restoring another backup.",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return

        def work(progress):
            return self.manager.restore_bepinex(archive, pack_id=pack_id, dest=dest, progress=progress)

        self._run(work, self._bepinex_restored, f"Restoring {archive.name}…")

    def _bepinex_restored(self, result) -> None:
        self.config_view.refresh()
        self.statusBar().showMessage(f"Restored {result.file_count} files to {result.dest}")
        QMessageBox.information(
            self,
            "Restore complete",
            f"Restored {result.file_count} files to\n{result.dest}",
        )

    @_unless_bulk_running
    def _backup_saves(self) -> None:
        source = self.manager.saves_dir()
        if not source.is_dir():
            QMessageBox.warning(
                self,
                "No save folder",
                f"Sailwind save folder not found:\n{source}",
            )
            return
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        default = self.manager.paths.backups_dir / f"Saves-{stamp}.zip"
        self.manager.paths.backups_dir.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Backup Sailwind saves",
            str(default),
            "Zip archive (*.zip)",
        )
        if not path:
            return
        dest = Path(path)
        if dest.suffix.lower() != ".zip":
            dest = dest.with_suffix(".zip")

        def work(progress):
            return self.manager.backup_saves(dest, source=source, progress=progress)

        self._run(work, self._saves_backed_up, f"Backing up {source}…")

    def _saves_backed_up(self, result) -> None:
        extra = f" ({result.skipped} skipped)" if result.skipped else ""
        self.statusBar().showMessage(f"Backed up {result.file_count} save files{extra} to {result.dest}")
        QMessageBox.information(
            self,
            "Backup complete",
            f"Saved {result.file_count} files from\n{result.source}\n\nto\n{result.dest}{extra}",
        )

    @_unless_bulk_running
    def _restore_saves(self) -> None:
        start = str(self.manager.paths.backups_dir)
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Restore Sailwind saves",
            start,
            "Zip archive (*.zip)",
        )
        if not path:
            return
        archive = Path(path)
        try:
            inspect_saves_zip(archive)
        except BackupError as exc:
            QMessageBox.critical(self, "Not a save backup", str(exc))
            return
        dest = self.manager.saves_dir()
        if (
            QMessageBox.question(
                self,
                "Restore saves",
                (
                    "Replace the current Sailwind saves?\n\n"
                    f"{dest}\n\n"
                    "Existing saves will be backed up automatically first. "
                    "Close Sailwind first."
                ),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return

        def work(progress):
            return self.manager.restore_saves(archive, dest=dest, progress=progress)

        self._run(work, self._saves_restored, f"Restoring {archive.name}…")

    def _saves_restored(self, result) -> None:
        safety = ""
        if result.safety_backup is not None:
            safety = f"\n\nPrevious saves were backed up to\n{result.safety_backup}"
        self.statusBar().showMessage(f"Restored {result.file_count} save files to {result.dest}")
        QMessageBox.information(
            self,
            "Restore complete",
            f"Restored {result.file_count} files to\n{result.dest}{safety}",
        )

    def _refresh_catalog(self) -> None:
        self._run(lambda progress: self.manager.refresh_catalog(progress=progress), self._catalog_loaded, "Refreshing catalog…")

    def _catalog_loaded(self, _result) -> None:
        self._mark_catalog_refreshed()
        self._reload_views()
        self.statusBar().showMessage(f"Catalog: {len(self.manager.catalog)} mods")

    def _mark_catalog_refreshed(self) -> None:
        self.manager.config.last_catalog_refresh = utc_now_iso()
        self.manager.save_config()

    def _run_periodic_checks(self) -> None:
        self._maybe_refresh_catalog()
        self._maybe_check_updates()

    def _update_background_indicator(self) -> None:
        tasks = []
        if self._mod_scan_running:
            tasks.append("Checking for mod updates…")
        if self._catalog_bridge is not None:
            tasks.append("Refreshing catalog…")
        self._background_indicator.set_tasks(tasks)

    def _catalog_refresh_running(self) -> bool:
        return self._catalog_bridge is not None or self._pending_catalog is not None

    def _catalog_refresh_blocked(self) -> bool:
        return self._busy or self._mod_scan_running or self._bulk_pack_id is not None

    def _maybe_refresh_catalog(self) -> None:
        """Start a quiet background catalog refresh when the daily one is due."""
        config = self.manager.config
        if not config.auto_refresh_catalog or self._catalog_refresh_running():
            return
        if not update_check_due(config.last_catalog_refresh, CATALOG_REFRESH_HOURS):
            return
        if self._catalog_refresh_blocked():
            QTimer.singleShot(AUTO_SCAN_RETRY_DELAY_MS, self._maybe_refresh_catalog)
            return
        log.info("Refreshing the catalog in the background")
        bridge = TaskBridge(self)
        self._catalog_bridge = bridge
        self._update_background_indicator()
        queued = Qt.ConnectionType.QueuedConnection
        bridge.finished.connect(self._background_catalog_fetched, queued)
        bridge.failed.connect(self._background_catalog_failed, queued)
        run_background(lambda progress: self.manager.fetch_catalog(progress=progress), bridge)

    def _clear_catalog_bridge(self) -> None:
        if self._catalog_bridge is not None:
            self._catalog_bridge.deleteLater()
            self._catalog_bridge = None
        self._update_background_indicator()

    @Slot(object)
    def _background_catalog_fetched(self, entries: object) -> None:
        self._clear_catalog_bridge()
        self._pending_catalog = entries if isinstance(entries, list) else None
        self._apply_pending_catalog()

    @Slot(str)
    def _background_catalog_failed(self, message: str) -> None:
        self._clear_catalog_bridge()
        log.warning("Background catalog refresh failed: %s", message)

    def _apply_pending_catalog(self) -> None:
        """Apply a background refresh once no task that reads or changes the catalog is running."""
        entries = self._pending_catalog
        if entries is None:
            return
        if self._catalog_refresh_blocked():
            QTimer.singleShot(AUTO_SCAN_RETRY_DELAY_MS, self._apply_pending_catalog)
            return
        self._pending_catalog = None
        previous = self.manager.catalog
        self.manager.catalog = entries
        self._mark_catalog_refreshed()
        log.info("Background catalog refresh applied: %s mods", len(self.manager.catalog))
        if self.manager.catalog != previous:
            self._reload_views()
            self.statusBar().showMessage(f"Catalog refreshed: {len(self.manager.catalog)} mods")

    @_unless_bulk_running
    def _add_catalog_repo(self) -> None:
        dialog = RepoUrlDialog(
            "",
            self,
            title="Add repository",
            hint=(
                "Paste a GitHub or GitLab repository URL. owner/repo also works. "
                "Mods in separate folders get separate entries. Plugins bundled in one folder stay together."
            ),
        )
        if not dialog.exec():
            return
        url = dialog.repo_url()

        def work(progress):
            return self.manager.add_catalog_repo(
                url, progress=progress, resolve_ambiguous_plugin=self._resolve_ambiguous_plugin,
            )

        self._run(work, self._catalog_repo_added, "Adding repository…")

    def _catalog_repo_added(self, result) -> None:
        if result is None:
            return
        entries = result if isinstance(result, list) else [result]
        if any(entry.custom for entry in entries):
            self._reload_views()
        names = [getattr(entry, "name", None) or getattr(entry, "primary_guid", "") for entry in entries if entry]
        if not names:
            self.statusBar().showMessage("Catalog: repository added")
            return
        self.tabs.setCurrentWidget(self.catalog_view)
        self.raise_()
        self.activateWindow()
        for entry in entries:
            if entry is None:
                continue
            if self.catalog_view.reveal_mod(
                getattr(entry, "primary_guid", ""), getattr(entry, "repo", "")
            ):
                break
        if all(not entry.custom for entry in entries):
            self.statusBar().showMessage(f"Already in the catalog · {', '.join(names)}")
            return
        if len(names) == 1:
            guid = getattr(entries[0], "primary_guid", "")
            extra = f" ({guid})" if guid else ""
            self.statusBar().showMessage(f"Catalog: added {names[0]}{extra}")
            return
        self.statusBar().showMessage(f"Catalog: added {len(names)} mods ({', '.join(names)})")

    @_unless_bulk_running
    def _remove_custom_catalog(self, guid: str, repo: str = "") -> None:
        self.manager.remove_catalog_repo(guid, repo)
        self._reload_views()
        self.statusBar().showMessage(f"Removed {guid} from the catalog")

    @_unless_bulk_running
    def _hide_catalog_mod(self, guid: str, repo: str = "") -> None:
        self.manager.hide_catalog_mod(guid, repo)
        self._reload_views()
        source = f" from {repo_short_name(repo)}" if repo else ""
        self.statusBar().showMessage(f"Hidden {guid}{source} from the catalog")

    @_unless_bulk_running
    def _unhide_catalog_mod(self, key: str) -> None:
        self.manager.unhide_catalog_mod(key)
        self._reload_views()
        guid = key.partition("|")[0]
        self.statusBar().showMessage(f"Showing {guid} in the catalog")

    @_unless_bulk_running
    def _manage_hidden_mods(self) -> None:
        rows: list[tuple[str, str]] = []
        for key in self.manager.config.hidden_catalog_mods:
            guid, _, repo = key.partition("|")
            entry = find_entry(self.manager.catalog, guid, repo) or find_entry(self.manager.catalog, guid)
            source = repo_short_name(repo) if repo else "all sources"
            rows.append((key, f"{entry.name if entry else guid}  ({guid}, {source})"))
        dialog = HiddenModsDialog(rows, self)
        dialog.unhide_requested.connect(self._unhide_catalog_mod)
        dialog.exec()

    @_unless_bulk_running
    def _scan_updates(self) -> None:
        if self._mod_scan_running:
            QMessageBox.information(
                self,
                "Scan in progress",
                "A mod update scan is already running. Please wait for it to finish.",
            )
            return
        if time.monotonic() - self._mod_scan_done_at < MOD_SCAN_RECENT_SECONDS:
            answer = QMessageBox.question(
                self,
                "Scan again?",
                "A mod update scan just finished. Do you still want to run it again?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        # Without a token, GitHub's hourly limit is lower than the number of repositories, so start from the shared index.
        use_index = not self.manager.http.token
        self._run(
            lambda progress: self.manager.scan_updates(
                live=True, use_index=use_index, check_all=True, progress=progress,
            ),
            self._updates_scanned, "Scanning repositories…",
        )

    def _maybe_auto_scan_mods(self) -> None:
        """Kick off a quiet background mod-update scan after startup using the shared release index."""
        if not self.manager.config.auto_scan_mods:
            return
        if self._busy or self._mod_scan_running or self._catalog_refresh_running():
            log.info("Deferring automatic mod update scan: another task is running")
            QTimer.singleShot(AUTO_SCAN_RETRY_DELAY_MS, self._maybe_auto_scan_mods)
            return
        log.info("Starting background mod update scan")
        self._start_background_mod_scan()

    def _start_background_mod_scan(self) -> None:
        if self._mod_scan_running or self._busy:
            return
        self._mod_scan_running = True
        self._update_bulk_actions_availability()
        self._update_background_indicator()
        self.statusBar().showMessage("Scanning repositories for updates…")
        bridge = TaskBridge(self)
        self._mod_scan_bridge = bridge
        queued = Qt.ConnectionType.QueuedConnection
        bridge.finished.connect(self._mod_scan_finished, queued)
        bridge.failed.connect(self._mod_scan_failed, queued)
        work = lambda progress: self.manager.scan_updates(live=True, use_index=True, progress=progress)
        QTimer.singleShot(0, lambda: run_background(work, bridge))

    def _clear_mod_scan(self) -> None:
        self._mod_scan_running = False
        self._update_bulk_actions_availability()
        self._update_background_indicator()
        self._mod_scan_done_at = time.monotonic()
        if self._mod_scan_bridge is not None:
            self._mod_scan_bridge.deleteLater()
            self._mod_scan_bridge = None

    def _mod_scan_finished(self, _result) -> None:
        self._clear_mod_scan()
        self._updates_scanned(_result)

    def _mod_scan_failed(self, message: str) -> None:
        self._clear_mod_scan()
        # Reload first: it rewrites the status bar, which would hide the failure.
        self._reload_views()
        text = (message or "").strip() or "The task failed."
        if text.startswith("TokenAuthError: "):
            detail = text.removeprefix("TokenAuthError: ")
            log.error("Mod update scan rejected token: %s", detail)
            QMessageBox.warning(self, "Invalid GitHub token", detail)
            self.statusBar().showMessage("Update scan skipped: invalid GitHub token")
        else:
            log.error("Background mod scan failed: %s", text)
            self.statusBar().showMessage(text)

    def _updates_scanned(self, _result) -> None:
        self._reload_views()
        self.statusBar().showMessage(self._update_scan_summary())

    def _update_scan_summary(self) -> str:
        checked = self.manager.last_update_scan_checked
        skipped = self.manager.last_update_scan_skipped
        if self.manager.last_update_scan_rate_limited:
            text = f"Update scan stopped by GitHub's rate limit after {checked} of {checked + skipped} repositories."
            return text if self.manager.http.token else f"{text} A GitHub token in Settings raises the limit."
        if skipped and not checked:
            return "Update scan skipped: release index unavailable"
        if skipped:
            return "Update scan partially complete"
        return "Update scan complete"

    @_unless_bulk_running
    def _install_from_catalog(self, guid: str, repo: str = "") -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            QMessageBox.warning(self, "No pack", "Create or select a ModPack first.")
            return
        pack = self.manager.packs.get(pack_id)
        entry = find_entry(self.manager.catalog, guid, repo)
        pinned = None
        if pack is not None:
            search = list(entry.guids) if entry else [guid]
            if guid not in search:
                search.insert(0, guid)
            for candidate in search:
                pinned = pack.find_mod(candidate)
                if pinned is not None:
                    break
            # A click can arrive before the background inventory has changed Add to View.
            if entry and not pinned and entry.plugin_folders:
                wanted = {g.casefold() for g in search}
                for pin in pack.mods:
                    if shares_package_folder(entry, pin) and any(
                        p.guid.casefold() in wanted for p in self.manager.pin_plugins(pack_id, pin)
                    ):
                        self._view_bundle(pin.guid)
                        return
        source = (entry.repo if entry else "") or repo or (pinned.repo if pinned else "")
        name = (entry.name if entry else "") or guid
        switching = pinned is not None and bool(pinned.repo) and not same_repo(pinned.repo, source)
        current = pinned.version if pinned else ((entry.latest_version if entry else "") or "")
        target_guid = pinned.guid if pinned is not None else (entry.primary_guid if entry else guid)
        chosen = self._choose_mod_version(
            target_guid,
            name=name,
            current_version="" if switching else current,
            repo=source,
            adding=pinned is None,
            switching=switching,
        )
        if chosen is None:
            return
        self._set_pack_mod_version(target_guid, chosen[0], chosen[1], repo=source)

    def _ask_deferred_update(self, pack: str, guid: str, version: str) -> bool:
        answer = QMessageBox.question(
            QApplication.activeModalWidget() or self, "Deferred dependency",
            f"Another mod wants to update {self.manager.mod_display_name(guid)} to {version} in {pack}. "
            "You deferred this update. Allow it this time?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    @_unless_bulk_running
    def _set_update_preference(self, guid: str, skipped: str, paused: bool) -> None:
        pack_id = self.current_pack_id()
        if not pack_id or self._busy:
            return
        try:
            self.manager.set_update_preference(pack_id, guid, skipped, paused)
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.critical(self, "Could not save update preference", str(exc))
        self._reload_views()

    @_unless_bulk_running
    def _update_mod(self, guid: str) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            return
        self._run(
            lambda progress: self.manager.update_mod(
                pack_id, guid, progress=progress, resolve_dependencies=self._resolve_dependencies, resolve_conflicts=self._resolve_file_conflicts,
                resolve_companions=self._resolve_companion, resolve_unowned_folders=self._resolve_unowned_folders,
            ),
            lambda _r: QTimer.singleShot(0, self._reload_views),
            f"Updating {guid}…",
        )

    @_unless_bulk_running
    def _download_mod(self, guid: str) -> None:
        pack_id = self.current_pack_id()
        pack = self.manager.packs.get(pack_id) if pack_id else None
        pinned = pack.find_mod(guid) if pack else None
        if pinned is None:
            return
        version_raw = pinned.version_raw or pinned.version
        self._run(
            lambda progress: self.manager.set_pack_mod_version(
                pack_id, guid, pinned.version, version_raw, progress=progress, resolve_dependencies=self._resolve_dependencies,
                resolve_companions=self._resolve_companion,
                resolve_conflicts=self._resolve_file_conflicts,
                resolve_unowned_folders=self._resolve_unowned_folders,
            ),
            lambda _r: self._reload_views(),
            f"Downloading {guid} {version_raw}…",
        )

    def _other_pack_updates(self, pack_id: str | None) -> dict[str, list[str]]:
        """With Update all set to every pack, the mods it would update in packs other than ``pack_id``."""
        if not self.manager.config.update_all_packs:
            return {}
        updates = {
            pack.id: self.manager.updatable_guids(pack)
            for pack in self.manager.packs.list_packs()
            if pack.id != pack_id and self.manager.bulk_recovery_path(pack.id) is None
        }
        return {other: guids for other, guids in updates.items() if guids}

    @_unless_bulk_running
    def _update_all_mods(self, guids: list[str]) -> None:
        pack_id = self.current_pack_id()
        targets = {pack_id: guids} if pack_id and guids else {}
        targets.update(self._other_pack_updates(pack_id))
        if not targets:
            return
        total = sum(len(items) for items in targets.values())
        # Name the pack in failures and file questions once more than the shown pack is involved.
        names = (
            {pack.id: pack.name for pack in self.manager.packs.list_packs()}
            if list(targets) != [pack_id] else {}
        )

        def update_packs(progress):
            updated: list[PinnedMod] = []
            failures: list[str] = []
            for target, items in targets.items():
                pack_name = names.get(target, "")
                done, failed = self.manager.update_mods(
                    target, items, progress=progress, resolve_dependencies=self._resolve_dependencies,
                    resolve_companions=self._resolve_companion,
                    resolve_unowned_folders=lambda guid, folders, name=pack_name: bool(self._gui_call(
                        self._ask_unowned_folders, guid, folders, name,
                    )),
                    resolve_conflicts=lambda conflicts, name=pack_name: self._gui_call(
                        self._ask_file_conflicts, conflicts, name,
                    ) or set(),
                )
                updated.extend(done)
                failures.extend(f"{pack_name}: {line}" if pack_name else line for line in failed)
            return updated, failures

        where = f" in {len(targets)} pack(s)" if names else ""
        self._run(update_packs, self._mods_updated, f"Updating {total} mods{where}…")

    def _mods_updated(self, result) -> None:
        updated, failures = result
        self._reload_views()
        summary = f"Updated {len(updated)} mod(s)"
        if failures:
            summary = f"{summary}, {len(failures)} could not be updated"
            box = QMessageBox(
                QMessageBox.Icon.Warning,
                "Some mods could not be updated",
                f"{summary}.",
                QMessageBox.StandardButton.Ok,
                self,
            )
            box.setDetailedText("\n\n".join(failures))
            box.exec()
        self.statusBar().showMessage(summary)

    def _resolve_file_conflicts(self, conflicts: list[FileConflict]) -> set[FileConflict]:
        """Ask on the GUI thread which version to keep of files both the player and a mod update changed."""
        return self._gui_call(self._ask_file_conflicts, conflicts) or set()

    def _resolve_dependencies(self, plan: DependencyPlan) -> bool | None:
        """Ask on the GUI thread whether to add what ``plan`` needs: True adds it, False skips it, None cancels."""
        return self._gui_call(self._ask_dependencies, plan)

    def _dependency_name(self, guid: str) -> str:
        # The current view already resolved library names. New requirements may only be in the catalog.
        return self._package_names.get(guid) or self.manager.mod_display_name(guid, library_entries=(), packs=())

    def _ask_dependencies(self, plan: DependencyPlan, name: str = "", imported: bool = False) -> bool | None:
        waiting = self._progress_timer.isActive()
        self._progress_timer.stop()
        try:
            return ask_dependencies(
                plan, name or self._dependency_name(plan.mod), self._dependency_name,
                QApplication.activeModalWidget() or self, imported=imported,
            )
        finally:
            if waiting:
                self._progress_timer.start(PROGRESS_DIALOG_DELAY_MS)

    def _resolve_unowned_folders(self, guid: str, folders: list[str]) -> bool:
        """Ask on the GUI thread whether to move plugin folders no mod owns out of the way of ``guid``."""
        return bool(self._gui_call(self._ask_unowned_folders, guid, folders))

    def _resolve_companion(self, pack_id: str, guid: str, companion: Companion) -> bool:
        """Ask on the GUI thread whether to add another mod that the download of ``guid`` includes."""
        return bool(self._gui_call(self._ask_companion, pack_id, guid, companion))

    def _ask_companion(self, pack_id: str, guid: str, companion: Companion) -> bool:
        waiting = self._progress_timer.isActive()
        self._progress_timer.stop()
        try:
            box = QMessageBox(QApplication.activeModalWidget() or self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("Another mod included")
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(
                f"The {self._dependency_name(guid)} download also includes {companion.name}, a separate mod.\n\n"
                f"Add {companion.name} to {self.manager.packs.get(pack_id).name}?"
            )
            add = box.addButton("Add", QMessageBox.ButtonRole.AcceptRole)
            skip = box.addButton("Skip", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(add)
            box.setEscapeButton(skip)
            box.exec()
            return box.clickedButton() is add
        finally:
            if waiting:
                self._progress_timer.start(PROGRESS_DIALOG_DELAY_MS)

    def _resolve_ambiguous_plugin(self, package_name: str, candidates) -> str | None:
        """Ask on the GUI thread which plugin should represent a multi-plugin package."""
        return self._gui_call(self._ask_ambiguous_plugin, package_name, candidates)

    def _ask_ambiguous_plugin(self, package_name: str, candidates) -> str | None:
        waiting = self._progress_timer.isActive()
        self._progress_timer.stop()
        try:
            return ask_primary_plugin(package_name, candidates, QApplication.activeModalWidget() or self)
        finally:
            if waiting:
                self._progress_timer.start(PROGRESS_DIALOG_DELAY_MS)

    def _ask_unowned_folders(self, guid: str, folders: list[str], pack_name: str = "") -> bool:
        name = self.manager.mod_display_name(guid)
        listed = "\n".join(f"• {folder}" for folder in folders)
        waiting = self._progress_timer.isActive()
        self._progress_timer.stop()
        try:
            answer = QMessageBox.question(
                QApplication.activeModalWidget() or self,
                "Folder already in plugins",
                f"{name} installs into a plugin folder that is already there but belongs to no mod in "
                f"{pack_name or 'this pack'}:\n\n"
                f"{listed}\n\nMove it to the profile's {REPLACED_FOLDERS_DIR} folder and install {name}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
        finally:
            if waiting:
                self._progress_timer.start(PROGRESS_DIALOG_DELAY_MS)
        return answer == QMessageBox.StandardButton.Yes

    def _ask_file_conflicts(self, conflicts: list[FileConflict], pack_name: str = "") -> set[FileConflict]:
        """Ask which changed files to keep; ``pack_name`` names the pack when it may not be the one shown."""
        packs = self.manager.packs.list_packs()
        entries = self.manager.library.list_mods()
        suffix = f" · {pack_name}" if pack_name else ""
        names = {
            guid: self.manager.mod_display_name(guid, library_entries=entries, packs=packs) + suffix
            for guid in {conflict.guid for conflict in conflicts}
        }
        # Keep the busy window from opening over the question; it can open once the question is answered.
        waiting = self._progress_timer.isActive()
        self._progress_timer.stop()
        try:
            return ask_file_conflicts(conflicts, names, QApplication.activeModalWidget() or self)
        finally:
            if waiting:
                self._progress_timer.start(PROGRESS_DIALOG_DELAY_MS)

    @_unless_bulk_running
    def _remove_mod(self, guid: str, *, review=True) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            return
        targets = [guid]
        tied = {partner.casefold() for partner in tied_guids(guid)}
        dependents = [item for item in self.manager.dependents(pack_id, guid) if item.casefold() not in tied]
        if dependents:
            if review and self._offer_replacement(pack_id, guid, "remove"):
                return
            answer = self._ask_dependents(guid, dependents, "Remove")
            if answer is None:
                return
            if answer:
                targets.extend(dependents)
        names = self._package_names
        for target in targets:
            try:
                self.manager.packs.remove_mod(pack_id, target, names=names)
            except BulkRollbackError as exc:
                QMessageBox.warning(self, "Could not remove mod", str(exc))
                break
        self._reload_views()

    @_unless_bulk_running
    def _toggle_mod(self, guid: str, enabled: bool, *, review=True) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            return
        if enabled:
            self._enable_mod(pack_id, guid)
            return
        also: list[str] = []
        tied = {partner.casefold() for partner in tied_guids(guid)}
        dependents = [
            item for item in self.manager.dependents(pack_id, guid, enabled_only=True)
            if item.casefold() not in tied
        ]
        if dependents:
            if review and self._offer_replacement(pack_id, guid, "disable"):
                return
            answer = self._ask_dependents(guid, dependents, "Disable")
            if answer is None:
                # The checkbox already shows the click; put it back.
                self.pack_view.refresh_enabled(self.manager.packs.get(pack_id))
                return
            if answer:
                also = dependents
        self._start_mod_changes(pack_id, False, guid=guid, also=also)

    def _offer_replacement(self, pack_id: str, guid: str, operation: str) -> bool:
        plan = self.manager.departure_plan(pack_id, guid)
        if not plan:
            return False
        self.pack_view.refresh_enabled(self.manager.packs.get(pack_id))
        title = f"{operation.title()} {self._dependency_name(guid)}"
        if plan.problems or plan.missing:
            title += " — no verified replacement available"
        else:
            title += " and keep dependent mods working?"

        def work(progress):
            return self.manager.change_bundle(
                pack_id, plan, operation, lambda p: self._gui_call(self._ask_dependencies, p, title),
                progress=progress, resolve_conflicts=self._resolve_file_conflicts,
                resolve_unowned_folders=self._resolve_unowned_folders,
            )

        def finished(changed):
            if changed is not False or pack_id != self.current_pack_id():
                self._reload_views()
            elif operation == "remove":
                self._remove_mod(guid, review=False)
            else:
                self._toggle_mod(guid, False, review=False)

        self._run(work, finished, title)
        return True

    def _enable_mod(self, pack_id: str, guid: str) -> None:
        """Turn ``guid`` on, checking dependencies in the background so the window stays responsive."""
        self._start_mod_changes(pack_id, True, guid=guid, check_dependencies=True)

    def _ask_dependents(self, guid: str, dependents: list[str], action: str) -> bool | None:
        name = self._dependency_name
        return ask_dependents(name(guid), [name(item) for item in dependents], action, self)

    @_unless_bulk_running
    def _add_library_mod(self, guid: str, key: str) -> None:
        meta = self.manager.library.read_mod_meta(guid, key)
        if meta is None:
            self._set_pack_mod_version(guid, key, key)
            return
        self._set_pack_mod_version(
            guid, meta.version, meta.version_raw or meta.version, repo=artifact_source(meta)
        )

    @_unless_bulk_running
    def _set_pack_mod_version(self, guid: str, version: str, version_raw: str = "", *, repo: str = "") -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            QMessageBox.warning(self, "No pack", "Create or select a ModPack first.")
            return
        pack = self.manager.packs.get(pack_id)
        pinned = pack.find_mod(guid) if pack else None
        current = version_id(pinned.version) if pinned else None
        chosen = version_id(version) or version
        library = self.manager.library
        same_source = pinned is not None and (not repo or not pinned.repo or same_repo(repo, pinned.repo))
        if same_source and current == chosen and library.has_mod(guid, library.pinned_key(pinned)):
            return
        key = library.artifact_key(guid, version, repo or (pinned.repo if pinned else ""))
        # Pinning a downloaded copy is quick enough to do here, unless a new mod needs other mods first or its
        # download includes another mod, or was never checked for one.
        meta = library.read_mod_meta(guid, key)
        alone = meta is None or meta.companions == []
        if alone and library.has_mod(guid, key) and (pinned is not None and not pinned.enabled or not self.manager.dependency_plan(pack_id, guid, key)):
            try:
                pinned = self.manager.set_pack_mod_version(
                    pack_id, guid, version, version_raw or version, repo=repo,
                    resolve_conflicts=self._resolve_file_conflicts,
                    resolve_unowned_folders=self._resolve_unowned_folders,
                )
            except ChangeCancelled:
                self._reload_views()
                return
            except Exception as exc:
                QMessageBox.warning(self, "Could not change version", str(exc))
                self._reload_views()
                return
            self._reload_views()
            self.statusBar().showMessage(f"Pinned {pinned.guid} {pinned.version_raw or pinned.version} on the pack")
            return
        self._run(
            lambda progress: self.manager.set_pack_mod_version(
                pack_id,
                guid,
                version,
                version_raw or version,
                repo=repo,
                progress=progress,
                resolve_conflicts=self._resolve_file_conflicts,
                resolve_unowned_folders=self._resolve_unowned_folders,
                resolve_dependencies=self._resolve_dependencies,
                resolve_companions=self._resolve_companion,
            ),
            lambda _r: QTimer.singleShot(0, self._reload_views),
            f"Downloading {guid} {version_raw or version}…",
        )

    def _choose_mod_version(
        self,
        guid: str,
        *,
        name: str,
        current_version: str,
        repo: str,
        adding: bool = False,
        switching: bool = False,
    ) -> tuple[str, str] | None:
        dialog = SelectVersionDialog(
            guid=guid,
            name=name,
            current_version=current_version,
            library_versions=self.manager.library_versions(guid, repo, strict=switching),
            repo=repo,
            parent=self,
            adding=adding,
            switching=switching,
        )
        if repo:
            dialog.start_remote(
                lambda progress: self.manager.list_remote_mod_versions(repo, progress=progress)
            )
        if not dialog.exec():
            return None
        return dialog.selected()

    @_unless_bulk_running
    def _browse_pack_mod_versions(self, guid: str) -> None:
        pack_id = self.current_pack_id()
        pack = self.manager.packs.get(pack_id) if pack_id else None
        pinned = pack.find_mod(guid) if pack else None
        if pack is None or pinned is None:
            return
        entry = find_entry(self.manager.catalog, guid, pinned.repo)
        repo = pinned.repo or (entry.repo if entry else "")
        name = self.manager.mod_display_name(
            guid,
            plugin_folders=list(pinned.plugin_folders),
            repo=repo,
        )
        chosen = self._choose_mod_version(
            guid,
            name=name,
            current_version=pinned.version,
            repo=repo,
        )
        if chosen is None:
            return
        self._set_pack_mod_version(guid, chosen[0], chosen[1])

    @_unless_bulk_running
    def _find_pack_repo(self, guid: str) -> None:
        pack_id = self.current_pack_id()
        pack = self.manager.packs.get(pack_id) if pack_id else None
        pinned = pack.find_mod(guid) if pack else None
        if pinned is None:
            return
        name = self.manager.mod_display_name(
            guid,
            plugin_folders=list(pinned.plugin_folders),
            repo=pinned.repo,
        )
        self._offer_catalog_association(
            [pinned],
            names={guid: name},
            force=True,
            pack_id=pack_id,
        )

    @_unless_bulk_running
    def _find_library_repo(self, guid: str, version: str) -> None:
        meta = self.manager.library.read_mod_meta(guid, version)
        pinned = PinnedMod(
            guid=guid,
            version=version,
            repo=meta.repo if meta else "",
            plugin_folders=list(meta.plugin_folders) if meta else [],
            version_raw=meta.version_raw if meta else version,
        )
        name = self.manager.mod_display_name(
            guid,
            plugin_folders=list(pinned.plugin_folders),
            repo=pinned.repo,
        )
        self._offer_catalog_association([pinned], names={guid: name}, force=True)

    @_unless_bulk_running
    def _offer_catalog_association(
        self,
        pins,
        *,
        names: dict[str, str] | None = None,
        force: bool = False,
        pack_id: str | None = None,
    ) -> None:
        targets: list[AssociateTarget] = []
        labels = names or {}
        for pin in pins:
            catalog_hit = find_entry(self.manager.catalog, pin.guid)
            if not force:
                if catalog_hit:
                    if not pin.repo:
                        try:
                            self.manager.set_mod_repo(pin.guid, catalog_hit.repo, pack_id)
                        except BulkRollbackError as exc:
                            QMessageBox.warning(self, "Could not associate", str(exc))
                            continue
                    continue
            name = labels.get(pin.guid) or self._dependency_name(pin.guid)
            targets.append(
                AssociateTarget(
                    guid=pin.guid,
                    version=self.manager.library.pinned_key(pin),
                    name=name,
                    repo=pin.repo,
                )
            )
        if not targets:
            self._reload_views()
            return
        dialog = AssociateCatalogDialog(targets, self.manager.catalog, self)
        if not dialog.exec():
            self._reload_views()
            return
        associated = 0
        for choice in dialog.choices():
            try:
                new_guid = self.manager.associate_mod(
                    choice.guid,
                    choice.version,
                    catalog_entry=choice.entry,
                    repo=choice.repo,
                    pack_id=pack_id,
                )
                for pin in pins:
                    if pin.guid == choice.guid:
                        pin.guid = new_guid
                associated += 1
            except Exception as exc:
                QMessageBox.warning(self, "Could not associate", str(exc))
        self._reload_views()
        if associated:
            self.statusBar().showMessage(f"Associated {associated} plugin(s) with GitHub")

    @_unless_bulk_running
    def _rename_library_mod(self, guid: str) -> None:
        current = self.manager.mod_display_name(guid)
        default = self.manager.mod_display_name(guid, alias="")
        name, ok = QInputDialog.getText(
            self,
            "Rename mod",
            (
                f"Display name for {guid}.\n"
                f"Leave empty to use the default name ({default})."
            ),
            text=current,
        )
        if not ok:
            return
        shown = self.manager.set_mod_alias(guid, name)
        self._reload_views()
        self.statusBar().showMessage(f"Showing {guid} as {shown}")

    def _find_library_in_catalog(self, guid: str) -> None:
        repo = ""
        pack_id = self.current_pack_id()
        pack = self.manager.packs.get(pack_id) if pack_id else None
        pinned = pack.find_mod(guid) if pack else None
        if pinned and pinned.repo:
            repo = pinned.repo
        if not repo:
            for entry in self.manager.library.list_mods():
                if entry.guid == guid:
                    repo = entry.meta.repo
                    break
        catalog_entry = find_entry(self.manager.catalog, guid, repo) or find_entry(self.manager.catalog, guid)
        if catalog_entry is None and repo:
            catalog_entry = next(
                (item for item in self.manager.catalog if same_repo(item.repo, repo)),
                None,
            )
        if catalog_entry is None:
            QMessageBox.information(
                self,
                "Not in catalog",
                f"{guid} is not in the catalog. Use Add repository to link it to a GitHub repository.",
            )
            return
        self.manager.unhide_catalog_mod(catalog_entry.primary_guid)
        self.manager.unhide_catalog_mod(source_key(catalog_entry))
        self._reload_views()
        self.tabs.setCurrentWidget(self.catalog_view)
        self.raise_()
        self.activateWindow()
        if self.catalog_view.reveal_mod(catalog_entry.primary_guid, catalog_entry.repo):
            self.statusBar().showMessage(f"Showing {catalog_entry.name} in Catalog")
            return
        QMessageBox.information(
            self,
            "Not in catalog",
            f"{guid} is not in the catalog. Use Add repository to link it to a GitHub repository.",
        )

    def _view_bundle(self, guid: str) -> None:
        self.tabs.setCurrentWidget(self.pack_view)
        self.pack_view.reveal_bundle(guid)

    def _bundled_details(self, guid: str, plugin) -> None:
        if self._inventory and plugin in self._inventory.plugins.get(guid, []):
            dialog = QDialog(self)
            dialog.setWindowTitle("Bundled plugin")
            dialog.resize(480, 190)
            layout = QVBoxLayout(dialog)
            layout.setContentsMargins(20, 16, 20, 16)
            name = self._package_names[guid]
            for index, text in enumerate((f"{plugin.name} {plugin.version}", plugin.guid,
                                          f"Included with {name}. Enable, update or remove it through that mod on the Pack tab.")):
                label = QLabel()
                label.setTextFormat(Qt.TextFormat.PlainText)
                label.setText(text)
                if index == 0:
                    font = label.font()
                    font.setBold(True)
                    label.setFont(font)
                label.setWordWrap(True)
                label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                layout.addWidget(label)
            layout.addStretch()
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
            buttons.accepted.connect(dialog.accept)
            layout.addWidget(buttons)
            dialog.exec()
            dialog.deleteLater()

    def _show_catalog_details(self, guid: str, repo: str = "") -> None:
        try:
            details = self.manager.catalog_mod_details(guid, repo)
        except Exception as exc:
            QMessageBox.warning(self, "Mod details", str(exc))
            return
        self._open_mod_details(details)

    def _show_mod_details(self, guid: str, version: str) -> None:
        try:
            details = self.manager.local_mod_details(guid, version)
        except Exception as exc:
            QMessageBox.warning(self, "Mod details", str(exc))
            return
        self._open_mod_details(details)

    def _open_mod_details(self, details) -> None:
        pack_id = self.current_pack_id()
        on_history = (
            (lambda: self._show_mod_history(details.guid, mod_name=details.name or details.guid, parent=dialog))
            if pack_id else None
        )
        if self._inventory and self._inventory.pack.id == pack_id:
            for guid, items in self._inventory.children().items():
                pin = self._inventory.pack.find_mod(guid)
                for item in items:
                    if item.guid.casefold() == details.guid.casefold():
                        label = self._package_names.get(guid, guid)
                        state = "" if pin.enabled else " (disabled)"
                        details.included_with.append(f"{label} {pin.version} · {item.version}{state}")
        dialog = ModDetailsDialog(details, self, on_history=on_history)
        repo = details.repo

        def work(progress):
            return self.manager.fetch_remote_mod_info(repo, progress=progress)

        if repo:
            dialog.start_remote(work)
        dialog.exec()

    def _show_pack_history(self) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            return
        pack = self.manager.packs.get(pack_id)
        entries = self.manager.pack_history(pack_id)
        dialog = PackHistoryDialog(pack.name, entries, parent=self)
        dialog.exec()

    def _show_mod_history(self, guid: str, *, mod_name: str = "", parent: QWidget | None = None) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            return
        pack = self.manager.packs.get(pack_id)
        entries = self.manager.pack_history(pack_id, guid=guid)
        label = mod_name or self.manager.mod_display_name(guid)
        dialog = PackHistoryDialog(pack.name, entries, mod_name=label, parent=parent or self)
        dialog.exec()

    @_unless_bulk_running
    def _delete_artifact(self, guid: str, version: str) -> None:
        self.manager.library.delete_mod(guid, version)
        self._reload_views()

    @_unless_bulk_running
    def _prune_library(self) -> None:
        removed = self.manager.prune_library()
        self._reload_views()
        self.statusBar().showMessage(f"Pruned {removed} unused artifact(s)")

    def _dropped_files(self, event) -> list[Path]:
        if self._busy or self._mod_scan_running or not self.current_pack_id():
            return []
        urls = event.mimeData().urls()
        if not urls or not all(url.isLocalFile() for url in urls):
            return []
        files = [Path(url.toLocalFile()) for url in urls]
        if all(path.suffix.lower() in {".dll", ".zip", ".7z", ".rar"} and path.is_file() for path in files):
            return files
        return []

    def dragEnterEvent(self, event) -> None:
        if self._dropped_files(event):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()

    def dropEvent(self, event) -> None:
        files = self._dropped_files(event)
        if files:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self._import_files(self.current_pack_id(), files)

    @_unless_bulk_running
    def _import_local_mod(self) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            QMessageBox.warning(self, "No pack", "Create or select a ModPack first.")
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Import mod file",
            "",
            "Mod files (*.dll *.zip *.7z *.rar);;DLL (*.dll);;Archives (*.zip *.7z *.rar)",
        )
        if not paths:
            return
        self._import_files(pack_id, [Path(item) for item in paths])

    def _import_files(self, pack_id: str, files: list[Path]) -> None:
        def work(progress):
            snapshot = self.manager.plugin_inventory(self.manager.packs.get(pack_id))
            imported = []
            stopped = ""
            for path in files:
                try:
                    imported.append(self.manager.import_local_mod(
                        path, pack_id, progress=progress, resolve_conflicts=self._resolve_file_conflicts,
                        resolve_unowned_folders=self._resolve_unowned_folders,
                        resolve_ambiguous_plugin=self._resolve_ambiguous_plugin,
                        resolve_companions=self._resolve_companion,
                    ))
                except BulkRollbackError:
                    raise
                except Exception as exc:
                    if not imported:
                        raise
                    reason = "Cancelled" if isinstance(exc, ChangeCancelled) else str(exc)
                    stopped = f"Stopped at {path.name}: {reason}"
                    break
            return imported, self.manager.affected_consumers(snapshot, {p.guid for p in imported}), stopped

        def finished(result):
            if result is None:
                return
            imported, affected, stopped = result
            if stopped:
                names = ", ".join(p.guid for p in imported)
                QMessageBox.warning(self, "Import stopped", f"Imported {names}.\n{stopped}")
            self._local_mods_imported(imported, before, affected)

        before = self._pinned_versions(pack_id)
        self._run(work, finished, f"Importing {files[0].name}…")

    @_unless_bulk_running
    def _import_missing_mod(self, guid: str) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            QMessageBox.warning(self, "No pack", "Create or select a ModPack first.")
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            f"Import file for {guid}",
            "",
            "Mod files (*.dll *.zip *.7z *.rar);;DLL (*.dll);;Archives (*.zip *.7z *.rar)",
        )
        if not path:
            return
        file_path = Path(path)

        def work(progress):
            snapshot = self.manager.plugin_inventory(self.manager.packs.get(pack_id))
            imported = self.manager.import_local_mod(
                file_path, pack_id, progress=progress, guid=guid, resolve_conflicts=self._resolve_file_conflicts,
                resolve_unowned_folders=self._resolve_unowned_folders,
                resolve_companions=self._resolve_companion,
            )
            return [imported], self.manager.affected_consumers(snapshot, {imported.guid})

        before = self._pinned_versions(pack_id)
        self._run(work, lambda result: result and self._local_mods_imported(result[0], before, result[1]),
                  f"Importing {file_path.name}…")

    def _pinned_versions(self, pack_id: str) -> dict[str, str]:
        pack = self.manager.packs.get(pack_id)
        return {mod.guid: mod.version_raw or mod.version for mod in pack.mods} if pack else {}

    def _local_mods_imported(self, imported, before: dict[str, str] | None = None, affected=()) -> None:
        self._reload_views()
        if not imported:
            return
        self.pack_view.reveal_mod(imported[-1].guid)
        previous = before or {}
        self.statusBar().showMessage("; ".join(_import_summary(item, previous.get(item.guid)) for item in imported))
        pack_id = self.current_pack_id()
        self._offer_catalog_association(list(imported), pack_id=pack_id)
        if pack_id:
            guids = list(dict.fromkeys([*(item.guid for item in imported), *affected]))
            self._add_imported_dependencies(pack_id, ", ".join(map(self._dependency_name, guids)), guids)

    def _installed_pack_name(self) -> str | None:
        pack_id = self.manager.config.installed_pack_id
        if not pack_id or not self.manager.packs.exists(pack_id):
            return None
        return self.manager.packs.get(pack_id).name

    def _refresh_launch_buttons(self) -> None:
        """Label Play with the selected pack and Launch Vanilla with the installed pack."""
        pack_id = self.current_pack_id()
        pack = self.manager.packs.get(pack_id) if pack_id and self.manager.packs.exists(pack_id) else None
        if pack is None:
            self.play_button.setText("Play")
        else:
            self.play_button.setText(_short_label("Play ", pack.name))
            if not self.manager.bulk_recovery_path(pack_id):
                self.play_button.setToolTip(f"Launch Sailwind with {pack.name}")
        installed = self._installed_pack_name()
        self.vanilla_button.setText("Launch Installed Pack" if installed else "Launch Vanilla")
        self.vanilla_button.setToolTip(
            f"Start Sailwind with {installed} from Steam" if installed
            else "Start Sailwind without mods (Doorstop disabled)"
        )
        is_installed = pack is not None and pack.id == self.manager.config.installed_pack_id
        self.install_button.setText("Installed to Basegame" if is_installed else "Install to Basegame")
        self.install_button.setEnabled(pack is not None and not is_installed and not self._busy)

    def _vanilla_clicked(self) -> None:
        if self._installed_pack_name() is not None:
            self._launch_installed()
        else:
            self._play_vanilla()

    @_unless_bulk_running
    def _launch_installed(self) -> None:
        pack_id = self.manager.config.installed_pack_id
        if not self.config_view.leave():
            return
        if not self._confirm_proton_launch_option():
            return

        def work(progress):
            return self.manager.launch_installed_pack(progress=progress, resolve_conflicts=self._resolve_file_conflicts)

        self._run(
            work,
            lambda proc: self._sailwind_started(proc, pack_id=pack_id),
            "Preparing ModPack…",
        )

    @_unless_bulk_running
    def _install_to_basegame(self) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            return
        if not self._confirm_proton_launch_option():
            return
        name = self.manager.packs.get(pack_id).name

        def work(progress):
            self.manager.install_pack(pack_id, progress=progress, resolve_conflicts=self._resolve_file_conflicts)
            return name

        self._run(work, self._installed_to_basegame, "Installing to the base game…")

    def _installed_to_basegame(self, name: str) -> None:
        self._reload_views()
        self._warn_unmatched_folders()
        self.statusBar().showMessage(f"{name} will load whenever Sailwind starts from Steam")

    def _warn_unmatched_folders(self) -> None:
        if left := self._unmatched_folders_text():
            QMessageBox.warning(self, "Mods not prepared", left)

    def _unmatched_folders_text(self) -> str:
        guids = self.manager.unmatched_folders
        if not guids:
            return ""
        names = ", ".join(self._dependency_name(guid) for guid in guids)
        return f"{names} may not load, because the saved folder doesn't match the download."

    @_unless_bulk_running
    def _uninstall_from_basegame(self) -> None:
        name = self._installed_pack_name()
        if name is None:
            return
        answer = QMessageBox.question(
            self,
            "Uninstall from base game",
            f"Steam launches will stop loading {name}. Its files are kept, and you can install it again later.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.manager.uninstall_pack()
        except Exception as exc:
            QMessageBox.critical(self, "Uninstall failed", str(exc))
            return
        self._reload_views()
        self.statusBar().showMessage(f"{name} is no longer installed to the base game")

    @_unless_bulk_running
    def _play(self) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            return
        recovery = self.manager.bulk_recovery_path(pack_id)
        if recovery is not None:
            QMessageBox.warning(self, "Profile recovery required", f"Repair this profile before playing. See {recovery}")
            return
        if not self.config_view.leave():
            return
        if not self._confirm_missing_mods(pack_id):
            return
        if not self._confirm_proton_launch_option():
            return

        def work(progress):
            return self.manager.play(pack_id, progress=progress, resolve_conflicts=self._resolve_file_conflicts)

        self._run(
            work,
            lambda proc: self._sailwind_started(proc, pack_id=pack_id),
            "Preparing ModPack…",
        )

    def _confirm_proton_launch_option(self) -> bool:
        """On Linux, point out a missing Doorstop launch option once, then get out of the way."""
        if not self.manager.config.warn_proton_launch_option:
            return True
        suggested = needs_winhttp_override()
        if suggested is None:
            return True
        dialog = LaunchOptionDialog(suggested, self)
        accepted = bool(dialog.exec())
        if dialog.stop_reminding:
            self.manager.config.warn_proton_launch_option = False
            self.manager.save_config()
        if accepted and dialog.chose_prefix:
            return self._set_proton_prefix_override()
        return accepted

    def _set_proton_prefix_override(self) -> bool:
        """Opt-in: set the winhttp override in Sailwind's Proton prefix after explicit consent."""
        registry = sailwind_prefix_registry()
        if registry is None:
            QMessageBox.information(
                self,
                "Proton setting",
                "Sailwind's Proton files weren't found. Start Sailwind from Steam once, then try again.",
            )
            return False
        if not ProtonPrefixConsentDialog(str(registry), self).exec():
            return False
        try:
            set_prefix_winhttp_override(registry)
        except (PrefixChangeError, OSError) as exc:
            QMessageBox.warning(self, "Proton setting", str(exc))
            return False
        log.info("Set the winhttp override in %s", registry)
        self.statusBar().showMessage("Proton setting changed. Mods will load from now on.")
        return True

    def _confirm_missing_mods(self, pack_id: str) -> bool:
        if not self.manager.config.warn_missing_mods:
            return True
        pack = self.manager.packs.get(pack_id)
        missing = self.manager.undownloadable_mods(pack)
        if not missing:
            return True
        dialog = MissingModsWarningDialog(missing, pack.name, self)
        if not dialog.exec():
            return False
        if dialog.stop_reminding:
            self.manager.config.warn_missing_mods = False
            self.manager.save_config()
        return True

    @_unless_bulk_running
    def _play_vanilla(self) -> None:
        try:
            proc = self.manager.play_vanilla()
        except Exception as exc:
            QMessageBox.critical(self, "Launch failed", str(exc))
            return
        self._sailwind_started(proc, pack_id=None, vanilla=True)

    def _sailwind_started(self, result: object, pack_id: str | None, *, vanilla: bool = False) -> None:
        process = result if isinstance(result, subprocess.Popen) else None
        heading = "Starting Sailwind (vanilla)" if vanilla else "Starting Sailwind"
        pack = self.manager.packs.get(pack_id) if pack_id else None
        if pack is not None:
            heading = f"Starting Sailwind — {pack.name}"
        missing = self.manager.missing_mods(pack) if pack is not None else []
        status = "Waiting for Steam to open Sailwind…"
        if missing:
            noun = "mod" if len(missing) == 1 else "mods"
            status = f"{status} {len(missing)} {noun} could not be downloaded and will not load."
        if pack is not None and (left := self._unmatched_folders_text()):
            status = f"{status} {left}"
        if pack is not None:
            # Play downloads anything missing, so refresh even when every download succeeded.
            self._reload_views()
        self._open_launch_splash(LaunchSplash(self, process, heading=heading), status=status)

    def _test_splash(self) -> None:
        heading = "Starting Sailwind"
        pack_id = self.current_pack_id()
        pack = self.manager.packs.get(pack_id) if pack_id else None
        if pack is not None:
            heading = f"Starting Sailwind — {pack.name}"
        self._open_launch_splash(
            LaunchSplash(self, None, heading=heading, preview=True),
            status="Splash preview — click Hide to close",
        )

    def _open_launch_splash(self, splash: LaunchSplash, *, status: str) -> None:
        previous = self._launch_splash
        if previous is not None:
            previous.close()
            previous.deleteLater()
        self._launch_splash = splash
        splash.finished.connect(lambda _=0: self._launch_splash_closed(splash))
        splash.show()
        splash.raise_()
        splash.activateWindow()
        self.statusBar().showMessage(status)

    def _check_installed_base_game(self) -> None:
        try:
            message = self.manager.check_installed_config()
        except Exception as exc:
            log.warning("Could not check the base-game install: %s", exc)
            return
        if message:
            self.statusBar().showMessage(message, 15000)

    def _launch_splash_closed(self, splash: LaunchSplash) -> None:
        # The game has read its config by now (window shown, or the wait gave up), so the
        # installed modpack can go back in place for the next plain Steam launch.
        try:
            self.manager.restore_installed_config()
        except Exception as exc:
            log.warning("Could not restore the base-game install: %s", exc)
        if self._launch_splash is splash:
            self._launch_splash = None
            if splash._preview:
                self.statusBar().showMessage("Ready")
            else:
                self.statusBar().showMessage("Sailwind launched")
                if splash.game_opened and self._tray is not None:
                    self.hide()
                    self._game_watcher.start()

    def _run(self, fn, on_ok, busy_message: str) -> None:
        if self._busy:
            self.statusBar().showMessage("Already working…")
            log.info("Ignored overlapping task: %s", busy_message)
            return
        log.info("Starting UI task: %s", busy_message)
        self._busy = True
        self._update_bulk_actions_availability()
        self._on_ok = on_ok
        self.play_button.setEnabled(False)
        self.vanilla_button.setEnabled(False)
        self.install_button.setEnabled(False)
        self.backup_action.setEnabled(False)
        self.restore_action.setEnabled(False)
        self.backup_saves_action.setEnabled(False)
        self.restore_saves_action.setEnabled(False)
        self._set_views_enabled(False)
        self.statusBar().showMessage(busy_message)

        # Only show the dialog for tasks that outlast PROGRESS_DIALOG_DELAY_MS,
        # so quick ones (like updating to an already-downloaded mod) don't flash it.
        dialog = BusyDialog(self, "Working", busy_message)
        self._progress_dialog = dialog
        self._progress_timer.start(PROGRESS_DIALOG_DELAY_MS)
        QApplication.processEvents()

        bridge = TaskBridge(self)
        self._bridge = bridge
        queued = Qt.ConnectionType.QueuedConnection
        bridge.progress.connect(self._on_progress, queued)
        bridge.finished.connect(self._on_task_ok, queued)
        bridge.failed.connect(self._on_fail, queued)
        QTimer.singleShot(0, lambda: run_background(fn, bridge))

    def _set_all_mods_enabled(self, enabled: bool) -> None:
        pack_id = self.current_pack_id()
        if pack_id:
            self._start_mod_changes(pack_id, enabled)

    def _start_mod_changes(
        self, pack_id: str, enabled: bool, *, guid: str | None = None, also: list[str] | None = None,
        check_dependencies: bool = False,
    ) -> None:
        if self._busy or self._mod_scan_running:
            # A clicked checkbox has already changed visually. Restore the
            # persisted state when a scan or another operation refuses the click.
            self.pack_view.refresh_enabled(self.manager.packs.get(pack_id))
            self._update_bulk_actions_availability()
            self.statusBar().showMessage("Wait for the current operation to finish.")
            return
        pack = self.manager.packs.get(pack_id)
        if not any(mod.enabled != enabled and (guid is None or mod.guid == guid) for mod in pack.mods):
            self.pack_view.refresh_enabled(pack)
            return
        if guid is None:
            self.pack_view.refresh_enabled(pack)
        else:
            self.pack_view.clear_operation_status()
        self._busy = True
        self._bulk_pack_id = pack_id
        self._bulk_target_enabled = enabled
        self._bulk_guid = guid
        self.pack_view.set_bulk_busy(True, visual=guid is None)
        self._update_bulk_actions_availability()
        controls = []
        if guid is None:
            controls.extend([self.pack_list, self.play_button, self.vanilla_button, self.install_button])
            controls.extend([*self._pack_buttons, *self._bulk_actions, self.config_view])
            for view in (self.catalog_view, self.library_view):
                controls.extend(view.findChildren(QPushButton))
                controls.extend(view.findChildren(QComboBox))
        else:
            self._set_single_input_blocked(True)
        self._bulk_disabled = [(control, control.isEnabled()) for control in controls]
        for control, _ in self._bulk_disabled:
            control.setEnabled(False)
        if guid is None:
            message = "Enabling…" if enabled else "Disabling…"
            self.pack_view.show_operation_progress(message)
        bridge = _ModChangeBridge(self)
        self._bridge = bridge
        queued = Qt.ConnectionType.QueuedConnection
        if guid is None:
            bridge.progress.connect(self.pack_view.subtitle.setToolTip, queued)
        elif check_dependencies:
            bridge.progress.connect(self.statusBar().showMessage, queued)
        bridge.enabled_changed.connect(self.pack_view.mod_enabled_changed, queued)
        bridge.finished.connect(self._bulk_finished, queued)
        bridge.failed.connect(self._bulk_failed, queued)
        if guid is None:
            def work(progress):
                result = self.manager.set_all_mods_enabled(
                    pack_id, enabled, progress, on_changed=bridge.enabled_changed.emit,
                    resolve_conflicts=self._resolve_file_conflicts,
                )
                disabled_by_review: set[str] = set()
                if enabled and not result[1]:
                    plan = self.manager.imported_dependency_plan(pack_id, [p.guid for p in pack.mods])
                    if self.manager.review_dependencies(
                        pack_id, plan, lambda p: self._gui_call(self._ask_dependencies, p, pack.name, True),
                        progress=progress, resolve_conflicts=self._resolve_file_conflicts,
                        resolve_unowned_folders=self._resolve_unowned_folders,
                    ):
                        disabled_by_review = {p.guid for p in self.manager.packs.get(pack_id).mods if not p.enabled}
                return result[0], result[1], disabled_by_review
        else:
            def work(progress):
                targets = {guid, *(also or [])}
                if check_dependencies:
                    pin = self.manager.packs.get(pack_id).find_mod(guid)
                    if pin is not None:
                        plan = self.manager.dependency_plan(pack_id, guid, self.manager.library.pinned_key(pin))
                        tied = {partner.casefold() for partner in tied_guids(guid)}
                        needed = [g for g in plan.enable if g.casefold() not in tied]
                        if needed or plan.disable or plan.download or plan.update or plan.problems or plan.missing:
                            name = self._dependency_name
                            with self.manager.packs.changes(pack_id):
                                def ask(review):
                                    enable_now = [g for g in review.enable if g.casefold() not in tied]
                                    if enable_now and not (
                                        review.disable or review.download or review.update
                                        or review.problems or review.missing
                                    ):
                                        return self._gui_call(
                                            ask_enable_required, name(guid), [name(g) for g in enable_now], self
                                        )
                                    return self._resolve_dependencies(review)

                                self.manager.review_dependencies(
                                    pack_id, plan, ask, progress=progress,
                                    resolve_conflicts=self._resolve_file_conflicts,
                                    resolve_unowned_folders=self._resolve_unowned_folders,
                                )
                                self.manager.set_mod_enabled(
                                    pack_id, guid, True, resolve_conflicts=self._resolve_file_conflicts
                                )
                            return ("reviewed",)
                return self.manager.set_mods_enabled(
                    pack_id, enabled, guids=targets, progress=progress,
                    on_changed=bridge.enabled_changed.emit,
                    resolve_conflicts=self._resolve_file_conflicts,
                )
        try:
            self._bulk_thread = run_background(work, bridge)
        except Exception as exc:
            self._bulk_failed(str(exc))

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if self._single_input_filter_installed:
            kind = event.type()
            if kind == QEvent.Type.Shortcut:
                # QAction and QShortcut can activate without a mouse event on
                # a widget. Limit interception to objects owned by this window,
                # while leaving active modal review/conflict dialogs usable.
                modal = QApplication.activeModalWidget()
                if modal is not None and modal is not self:
                    owner = watched
                    while owner is not None:
                        if owner is modal:
                            return super().eventFilter(watched, event)
                        owner = owner.parent()
                owner = watched
                while owner is not None:
                    if owner is self:
                        event.accept()
                        return True
                    owner = owner.parent()
            blocked_events = (
                QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                QEvent.Type.MouseButtonDblClick, QEvent.Type.KeyPress,
                QEvent.Type.KeyRelease, QEvent.Type.ShortcutOverride,
                QEvent.Type.ContextMenu, QEvent.Type.Wheel,
                QEvent.Type.TouchBegin, QEvent.Type.TouchUpdate, QEvent.Type.TouchEnd,
                QEvent.Type.InputMethod,
            )
            if kind in blocked_events and isinstance(watched, QWidget):
                blocked = watched is self._pack_panel or self._pack_panel.isAncestorOf(watched)
                if not blocked:
                    # Leave the table viewport and scrollbars usable. Its cell
                    # controls remain visible but cannot accept mutation input.
                    in_table = self.pack_view.table.isAncestorOf(watched)
                    if kind == QEvent.Type.Wheel and in_table:
                        return super().eventFilter(watched, event)
                    roots = (
                        self.pack_view.update_all,
                        self.pack_view.check_all,
                        self.pack_view.uncheck_all,
                        self.pack_view.import_file,
                    )
                    blocked = any(watched is root or root.isAncestorOf(watched) for root in roots)
                    cell = watched
                    while not blocked and cell is not None:
                        if cell.parentWidget() is self.pack_view.table.viewport():
                            blocked = True
                            break
                        cell = cell.parentWidget()
                if blocked:
                    event.accept()
                    return True
        return super().eventFilter(watched, event)

    def _set_single_input_blocked(self, blocked: bool) -> None:
        app = QApplication.instance()
        if app is None or blocked == self._single_input_filter_installed:
            return
        self._single_input_filter_installed = blocked
        if blocked:
            app.installEventFilter(self)
        else:
            app.removeEventFilter(self)


    def _disable_bulk_catalog_buttons(self, *_args) -> None:
        if self._bulk_pack_id is not None and self._bulk_guid is None:
            # Filtering recreates row buttons. Capture their own enabled state
            # before disabling them so completion does not need a table rebuild.
            captured = {id(control) for control, _ in self._bulk_disabled}
            for button in self.catalog_view.findChildren(QPushButton):
                if id(button) not in captured:
                    self._bulk_disabled.append((button, button.isEnabled()))
                button.setEnabled(False)

    def _finish_bulk(self, *, reload_all: bool = False):
        pack_id = self._bulk_pack_id
        self._set_single_input_blocked(False)
        self._busy = False
        self._bulk_pack_id = None
        for control, enabled in self._bulk_disabled:
            if isValid(control):
                control.setEnabled(enabled)
        self._bulk_disabled = []
        self._update_bulk_actions_availability()
        self.pack_view.set_bulk_busy(False, visual=self._bulk_guid is None)
        if self._bridge is not None:
            self._bridge.deleteLater()
            self._bridge = None
        pack = self.manager.packs.get(pack_id)
        if reload_all:
            self._reload_views()
            return pack
        if self.current_pack_id() == pack_id and self.pack_view.refresh_enabled(pack):
            self.catalog_view._pack = pack
            self._schedule_pack_plugin_prefetch(pack_id)
            recovery = self.manager.bulk_recovery_path(pack_id)
            self.play_button.setEnabled(recovery is None)
            self.play_button.setToolTip(
                f"Profile recovery required: {recovery}" if recovery else "Launch Sailwind with the selected ModPack"
            )
        else:
            self._reload_views()
        return pack

    @Slot(object)
    def _bulk_finished(self, result) -> None:
        if result is None:
            self._finish_bulk()
            return
        if result == ("reviewed",):
            self._finish_bulk(reload_all=True)
            self.statusBar().showMessage("Mod enabled")
            return
        changed, failures = result[:2]
        disabled_by_review = result[2] if len(result) > 2 else set()
        pack = self._finish_bulk()
        requested = [
            mod for mod in pack.mods
            if (self._bulk_guid is None or mod.guid == self._bulk_guid) and mod.guid not in disabled_by_review
        ]
        success = not failures and bool(requested) and all(mod.enabled == self._bulk_target_enabled for mod in requested)
        summary = f"Changed {changed} mod(s)."
        if success:
            state = "enabled" if self._bulk_target_enabled else "disabled"
            summary = f"All mods {state}" if self._bulk_guid is None else f"Mod {state}"
        elif not failures:
            failures = ["The requested enabled state was not reached. Check the profile before trying again."]
        result_message = (summary if self._bulk_guid is None else "") if success else "Some mods could not be changed"
        if self._bulk_guid is None:
            self.pack_view.show_operation_result(result_message, success=success)
        if failures:
            summary = (f"{summary} {len(failures)} failed." if self._bulk_guid is None
                       else "The mod could not be changed. Check the details before trying again.")
            title = "Some mods could not be changed" if self._bulk_guid is None else "Could not change mod"
            box = QMessageBox(QMessageBox.Icon.Warning, title, summary,
                              QMessageBox.StandardButton.Ok, self)
            box.setDetailedText("\n".join(failures))
            box.exec()
        self.statusBar().showMessage(summary)

    @Slot(str)
    def _bulk_failed(self, message: str) -> None:
        self._finish_bulk()
        if self._bulk_guid is None:
            self.pack_view.show_operation_result("Could not change mods", success=False)
        title = "Could not change mods" if self._bulk_guid is None else "Could not change mod"
        QMessageBox.warning(self, title, message)
        self.statusBar().showMessage(message)

    def _open_downloads(self) -> None:
        if self._library_view_dirty:
            self._reload_library_view()
        self._downloads.show()
        self._downloads.raise_()
        self._downloads.activateWindow()

    def _reload_library_view(self) -> None:
        pack_id = self.current_pack_id()
        pack = self.manager.packs.get(pack_id) if pack_id else None
        library = self.manager.library.list_mods()
        all_packs = self.manager.packs.list_packs()
        display_names = {
            item.guid: self.manager.mod_display_name(
                item.guid,
                plugin_folders=list(item.meta.plugin_folders),
                repo=item.meta.repo,
                library_entries=library,
                packs=all_packs,
            )
            for item in library
        }
        pinned_keys = {pinned.guid: self.manager.library.pinned_key(pinned) for pinned in (pack.mods if pack else [])}
        self.library_view.set_entries(library, pack, display_names, pinned_keys)
        self._library_view_dirty = False

    def _open_profile_plugins(self) -> None:
        self._open_profile_path("plugins", "Open plugins folder", "plugin folder")

    def _open_profile_config(self) -> None:
        self._open_profile_path("config", "Open config folder", "config folder")

    def _open_profile_log(self) -> None:
        self._open_profile_path("LogOutput.log", "Open latest log", "BepInEx log", file=True)

    @_unless_bulk_running
    def _export_logs(self) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export logs", f"Sailwind-logs-{datetime.now():%Y%m%d-%H%M%S}.zip", "ZIP files (*.zip)"
        )
        if not filename:
            return
        dest = Path(filename)
        if dest.suffix.lower() != ".zip":
            dest = dest.with_name(dest.name + ".zip")

        def work(progress):
            progress("Exporting logs…")
            return export_logs(
                dest,
                bepinex_log=self.manager.packs.instance_dir(pack_id) / "BepInEx" / "LogOutput.log",
                manager_log=self.manager.paths.log_file,
            )

        def completed(result):
            message = (
                f"Exported {len(result.included)} log(s) to {result.dest}. "
                "Steam IDs, Steam names and your user folder were removed."
            )
            if result.missing:
                message += f" Missing: {', '.join(result.missing)}."
            self.statusBar().showMessage(message)

        self._run(work, completed, "Exporting logs…")

    def _open_profile_path(self, name: str, title: str, description: str, *, file: bool = False) -> None:
        pack_id = self.current_pack_id()
        if not pack_id:
            return
        plugins = self.manager.packs.plugins_dir(pack_id)
        path = plugins if name == "plugins" else plugins.parent / name
        if not (path.is_file() if file else path.is_dir()):
            QMessageBox.warning(self, title, f"The {description} does not exist: {path}")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(self, title, f"Could not open {path}")
            return
        self.statusBar().showMessage(f"Opened {path}")


    @_unless_bulk_running
    def _clear_cache(self) -> None:
        if self._busy or self._mod_scan_running or self._catalog_refresh_running():
            QMessageBox.information(
                self,
                "Clear cache",
                "Wait for the current task, update check or catalog refresh to finish, then try again.",
            )
            return
        choice = self._confirm_clear_cache(self.manager.cache_size(), self.manager.imported_mods_size())
        if choice is None:
            return
        include_imported = choice
        self._run(
            lambda progress: self.manager.clear_cache(progress=progress, include_imported=include_imported),
            self._cache_cleared,
            "Clearing cache…",
        )

    def _confirm_clear_cache(self, size: int, imported_size: int) -> bool | None:
        """Ask whether to clear the cache; return None to cancel, otherwise whether to delete imported mods too."""
        box = QMessageBox(
            QMessageBox.Icon.Question,
            "Clear cache",
            (
                f"Delete {format_size(size)} of downloaded data?\n\n"
                "This removes the cached catalogs, update check results, downloaded mods, "
                "BepInEx packs and app updates. Packs and their mod settings, your own catalog "
                "entries and backups are kept.\n\n"
                "The catalog downloads again right away. Packs show their downloaded mods as not "
                "downloaded until you play them, which downloads the mods again."
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            self,
        )
        if imported_size:
            imported = QCheckBox(f"Also delete mods imported from files ({format_size(imported_size)})")
            imported.setToolTip(
                "Imported mods may have no release to download them from again, such as your own builds. "
                "Packs that use them then need the files imported again."
            )
            box.setCheckBox(imported)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return None
        return bool(box.checkBox() and box.checkBox().isChecked())

    def _cache_cleared(self, result) -> None:
        self._reload_views()
        summary = f"Cleared {format_size(result.freed_bytes)} of cached data"
        if result.failures:
            box = QMessageBox(
                QMessageBox.Icon.Warning,
                "Some files could not be deleted",
                f"{summary}. {len(result.failures)} item(s) are in use or protected and were kept.",
                QMessageBox.StandardButton.Ok,
                self,
            )
            box.setDetailedText("\n".join(result.failures))
            box.exec()
        self.statusBar().showMessage(summary)
        self._run(
            lambda progress: self.manager.refresh_catalog(progress=progress),
            lambda loaded: self._catalog_reloaded_after_clear(loaded, summary),
            "Downloading the catalog…",
        )

    def _catalog_reloaded_after_clear(self, loaded, summary: str) -> None:
        self._catalog_loaded(loaded)
        self.statusBar().showMessage(f"{summary}. Catalog: {len(self.manager.catalog)} mods")

    def _open_appdata(self) -> None:
        self.manager.paths.ensure()
        folder = self.manager.paths.root
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            QMessageBox.warning(self, "Open AppData", f"Could not open {folder}")
            return
        self.statusBar().showMessage(f"Opened {folder}")

    def _set_views_enabled(self, enabled: bool) -> None:
        self.catalog_view.setEnabled(enabled)
        self.pack_view.setEnabled(enabled)
        self.config_view.setEnabled(enabled)
        self._downloads.setEnabled(enabled)

    def _show_progress_dialog(self) -> None:
        dialog = self._progress_dialog
        if dialog is None:
            return
        dialog.show()
        dialog.raise_()

    def _close_progress(self) -> None:
        self._progress_timer.stop()
        dialog = self._progress_dialog
        self._progress_dialog = None
        if dialog is None:
            return
        dialog.allow_close()
        dialog.hide()
        dialog.deleteLater()

    def _clear_busy(self) -> None:
        self._busy = False
        self._on_ok = None
        if self._bridge is not None:
            self._bridge.deleteLater()
            self._bridge = None
        pack_id = self.current_pack_id()
        recovery = self.manager.bulk_recovery_path(pack_id) if pack_id else None
        self.play_button.setEnabled(bool(pack_id) and recovery is None)
        self.play_button.setToolTip(
            f"Profile recovery required: {recovery}" if recovery else "Launch Sailwind with the selected ModPack"
        )
        self.vanilla_button.setEnabled(True)
        self._refresh_launch_buttons()
        self.backup_action.setEnabled(True)
        self.restore_action.setEnabled(True)
        self.backup_saves_action.setEnabled(True)
        self.restore_saves_action.setEnabled(True)
        self._set_views_enabled(True)
        self._update_bulk_actions_availability()

    @Slot(str)
    def _on_progress(self, message: str) -> None:
        self.statusBar().showMessage(message)
        if self._progress_dialog is not None:
            self._progress_dialog.set_message(message)

    @Slot(object)
    def _on_task_ok(self, result: object) -> None:
        callback = self._on_ok
        self._close_progress()
        self._clear_busy()
        log.info("UI task finished")
        if callback is not None:
            callback(result)

    @Slot(str)
    def _on_fail(self, message: str) -> None:
        self._close_progress()
        self._clear_busy()
        text = (message or "").strip() or "The task failed."
        log.error("UI task failed: %s", text)
        rar_help = RAR_HELP_URL in text
        if GitHubDownloadError.is_help_text(text) or rar_help:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("RAR support needed" if rar_help else GitHubDownloadError.title)
            box.setTextFormat(Qt.TextFormat.RichText)
            box.setText(help_text_to_html(text))
            for label in box.findChildren(QLabel):
                label.setOpenExternalLinks(True)
                label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
            box.exec()
        else:
            QMessageBox.critical(self, "Error", text)
        self._reload_views()
        self.statusBar().showMessage(text)
