from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStyledItemDelegate,
    QTableWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from sailwind_mod_sync.catalog.custom import same_repo
from sailwind_mod_sync.catalog.github import repo_page_url, repo_short_name
from sailwind_mod_sync.catalog.mvc import find_entry
from sailwind_mod_sync.models import CatalogEntry, ModPack, PinnedMod, update_target
from sailwind_mod_sync.ui.appearance import apply_view_contrast, refresh_table_row_heights
from sailwind_mod_sync.ui.links import open_web_url
from sailwind_mod_sync.ui.tables import (
    ColumnLayout,
    enable_column_resize,
    enable_column_sort,
    latest_text,
    sortable_item,
    sort_columns,
    sorting_paused,
    version_sort_key,
)
from sailwind_mod_sync.ui.version_dialog import BROWSE_VERSIONS, pack_version_items


class _VersionCombo(QComboBox):
    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()


@dataclass
class _Row:
    repo: str
    missing: bool
    target: str
    in_catalog: bool
    pin: PinnedMod

    def main_action(self) -> tuple[str, str, bool]:
        """Label, tooltip and availability shared by the button and context menu."""
        if self.can_update:
            return "Update", "Download the newest version from the mod's source and use it in this pack", True
        if self.missing and self.repo:
            return "Download", "This version is not downloaded yet. Download it now, or it downloads when you play the pack.", True
        if self.missing:
            return "Import", "No repository is known for this mod. Import its .dll or .zip, or add a repository.", True
        if self.target:
            tip = "Resume updates" if self.pin.updates_paused else f"Stop skipping {self.target}"
            return "Update", f"{tip} to update this mod", False
        return "Update", "This mod is on the newest version its source has", False

    @property
    def can_update(self) -> bool:
        return bool(self.target and not self.pin.deferral(self.target))


class _NameDelegate(QStyledItemDelegate):
    """Leaves the name to the bundle panel in rows that have one; the item keeps it for sorting and filtering."""

    def initStyleOption(self, option, index) -> None:  # noqa: N802
        super().initStyleOption(option, index)
        if self.parent().indexWidget(index) is not None:
            option.text = ""


class PackView(QWidget):
    bulk_enabled = Signal(bool)
    toggle_enabled = Signal(str, bool)
    update_requested = Signal(str)
    preference_requested = Signal(str, str, bool)
    update_all_requested = Signal(list)
    download_requested = Signal(str)
    import_requested = Signal(str)
    import_file_clicked = Signal()
    find_repo_requested = Signal(str)
    show_in_catalog_requested = Signal(str)
    remove_requested = Signal(str)
    edit_config_requested = Signal(str)
    version_requested = Signal(str, str, str)
    browse_versions_requested = Signal(str)
    mod_history_requested = Signal(str)
    bundled_details_requested = Signal(str, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._shown_pack_id: str | None = None
        self._expanded: set[str] = set()
        self._bundles = {}
        self._enabled_by_guid: dict[str, bool] = {}
        self._subtitle_tail = ""
        self._progress_prefix = ""
        self._bulk_busy = False
        self._actions_blocked = False
        self._blocked_reason = ""
        self._freeze_bulk_actions = False
        self._bulk_available = (False, False)
        self._other_pack_updates = 0
        self.title = QLabel("No pack selected")
        self.subtitle = QLabel("")
        self.import_file = QPushButton("Import Mod DLL/ZIP")
        self.import_file.setToolTip("Import a .dll or .zip into the library and add it to this pack")
        self.import_file.setEnabled(False)
        self.import_file.clicked.connect(self.import_file_clicked.emit)
        self.update_all = QPushButton("Update all")
        self.update_all.hide()
        self.update_all.clicked.connect(lambda: self.update_all_requested.emit(self.updatable_guids()))
        self.check_all = QPushButton("Check All")
        self.uncheck_all = QPushButton("Uncheck All")
        self.check_all.setToolTip("Enable all mods in this pack, including rows hidden by the filter")
        self.uncheck_all.setToolTip("Disable all mods in this pack, including rows hidden by the filter")
        self._filter = QLineEdit()
        self._filter.setPlaceholderText("Filter mods…")
        self._filter.setToolTip("Search this pack by mod name or GUID")
        self._filter.setClearButtonEnabled(True)
        self._filter.textChanged.connect(self._apply_filter)
        self.check_all.clicked.connect(lambda: self.bulk_enabled.emit(True))
        self.uncheck_all.clicked.connect(lambda: self.bulk_enabled.emit(False))
        self._progress_timer = QTimer(self)
        self._progress_timer.setSingleShot(True)
        self._progress_timer.setInterval(3000)
        self._progress_timer.timeout.connect(self._reset_operation_progress)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["On", "Mod", "GUID", "Version", "Latest", "Actions"])
        enable_column_resize(self.table, [48, 180, 220, 140, 110, 220])
        enable_column_sort(self.table, default_column=1)
        self.columns = ColumnLayout(self.table, locked={0, 1, 5})
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_context_menu)
        self.table.model().layoutChanged.connect(self._apply_filter)
        self.table.installEventFilter(self)
        self.table.setItemDelegateForColumn(1, _NameDelegate(self.table))
        self.table.itemSelectionChanged.connect(self._color_bundles)
        self._row_state: dict[str, _Row] = {}

        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.addWidget(self.title)
        titles.addWidget(self.subtitle)
        header.addLayout(titles, 1)
        header.addWidget(self._filter, 1)
        header.addWidget(self.update_all)
        header.addWidget(self.check_all)
        header.addWidget(self.uncheck_all)
        header.addWidget(self.import_file)

        layout = QVBoxLayout(self)
        layout.addLayout(header)
        layout.addWidget(self.table)

    def selected_mod(self) -> tuple[str, str] | None:
        """(name, repository) of the selected row."""
        row = self.table.currentRow()
        name_item = self.table.item(row, 1)
        guid_item = self.table.item(row, 2)
        if name_item is None or guid_item is None:
            return None
        state = self._row_state.get(guid_item.text())
        repo = state.repo if state else ""
        return name_item.text(), repo

    def reveal_mod(self, guid: str) -> bool:
        """Select ``guid``'s row, clearing a filter that hides it."""
        row = self._row_for_guid(guid)
        if row < 0:
            return False
        if self.table.isRowHidden(row):
            self._filter.clear()
        self.table.setCurrentCell(row, 1)
        self.table.scrollToItem(self.table.item(row, 1))
        return True

    def _row_for_guid(self, guid: str) -> int:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 2)
            if item is not None and item.text() == guid:
                return row
        return -1

    def _current_guid(self) -> str:
        item = self.table.item(self.table.currentRow(), 2)
        return item.text() if item is not None else ""

    def set_pack(
        self,
        pack: ModPack | None,
        catalog: list[CatalogEntry],
        missing_guids: set[str] | None = None,
        library_versions: dict[str, list[tuple[str, str]]] | None = None,
        display_names: dict[str, str] | None = None,
        *,
        prereleases: bool = False,
    ) -> None:
        """Show ``pack``; with ``prereleases``, newer prereleases count as updates."""
        pack_id = pack.id if pack else None
        # Rows are refilled in place, so keep the selected mod selected rather than its row number.
        keep = self._current_guid() if self._shown_pack_id == pack_id else ""
        self._bundles = {}
        for row in range(self.table.rowCount()):
            if self.table.cellWidget(row, 1):
                self.table.removeCellWidget(row, 1)
                self.table.setRowHeight(row, self.table.verticalHeader().defaultSectionSize())
        if self._shown_pack_id != pack_id:
            self._expanded.clear()
            self._filter.clear()
            self._progress_timer.stop()
            self._reset_operation_progress()
        self._shown_pack_id = pack_id
        self._enabled_by_guid = {mod.guid: mod.enabled for mod in pack.mods} if pack else {}
        self._bulk_available = (
            bool(pack and any(not mod.enabled for mod in pack.mods)),
            bool(pack and any(mod.enabled for mod in pack.mods)),
        )
        self._apply_action_state()
        if pack is None:
            self.title.setText("No pack selected")
            self.subtitle.setText("")
            self.import_file.setEnabled(False)
            self._row_state = {}
            self._apply_action_state()
            with sorting_paused(self.table):
                self.table.setRowCount(0)
            return
        self.import_file.setEnabled(not self._bulk_busy)
        missing = missing_guids or set()
        versions = library_versions or {}
        names = {}
        catalog_guids: set[str] = set()
        source_counts: dict[str, int] = {}
        for entry in catalog:
            names[entry.primary_guid] = entry.name
            catalog_guids.add(entry.primary_guid)
            catalog_guids.update(entry.guids)
            for guid in entry.guids:
                names.setdefault(guid, entry.name)
                source_counts[guid] = source_counts.get(guid, 0) + 1
        self.title.setText(pack.name)
        missing_count = sum(1 for pinned in pack.mods if pinned.guid in missing)
        self._subtitle_tail = f"BepInEx {pack.bepinex or '—'}"
        if missing_count:
            self._subtitle_tail += f" · {missing_count} not downloaded"
        self._update_subtitle()
        self._row_state = {}
        with sorting_paused(self.table):
            self.table.setRowCount(len(pack.mods))
            for index, pinned in enumerate(pack.mods):
                checkbox = QCheckBox()
                checkbox.setChecked(pinned.enabled)
                guid = pinned.guid
                checkbox.toggled.connect(
                    lambda checked, value=guid, widget=checkbox: self._checkbox_toggled(value, checked, widget)
                )
                wrap = QWidget()
                wrap_layout = QHBoxLayout(wrap)
                wrap_layout.setContentsMargins(8, 0, 0, 0)
                wrap_layout.addWidget(checkbox)
                wrap_layout.addStretch()
                self._enable_row_context_menu(wrap, guid)
                self.table.setItem(index, 0, sortable_item("", 1 if pinned.enabled else 0))
                self.table.setCellWidget(index, 0, wrap)

                source = find_entry(catalog, guid, pinned.repo)
                latest = (source.latest_raw if source else "") or ""
                repo = pinned.repo or (source.repo if source else "")
                name = (display_names or {}).get(pinned.guid) or names.get(pinned.guid, pinned.guid.split(".")[-1])
                name_item = sortable_item(name)
                if repo and source_counts.get(guid, 0) > 1:
                    name_item.setText(f"{name} · {repo_short_name(repo)}")
                self.table.setItem(index, 1, name_item)
                self.table.setItem(index, 2, sortable_item(pinned.guid))
                self.table.setItem(index, 3, sortable_item(pinned.version_raw or pinned.version, version_sort_key(pinned.version)))
                version_combo = self._version_combo(
                    pinned,
                    versions.get(guid, []),
                    catalog_latest_raw=latest,
                    catalog_latest_version=source.latest_version if source else None,
                    catalog_prerelease_raw=source.prerelease_raw if source else "",
                    has_repo=bool(repo),
                    missing=guid in missing,
                )
                added = _local_date(pinned.added_at)
                updated = _local_date(pinned.updated_at)
                history = f"Added to pack: {added or 'Not recorded'}"
                if updated:
                    history += f"\nLast version change: {updated}"
                name_item.setToolTip(f"{history}\n{repo}" if repo else history)
                self.table.item(index, 3).setToolTip(history)
                version_combo.setToolTip(f"{history}\n{version_combo.toolTip()}")
                self._enable_row_context_menu(version_combo, guid)
                self.table.setCellWidget(index, 3, version_combo)
                is_missing = guid in missing
                update = update_target(source, pinned.version, prereleases=prereleases)
                in_catalog = guid in catalog_guids or any(
                    same_repo(entry.repo, repo) for entry in catalog if repo
                )
                self._row_state[guid] = _Row(repo, is_missing, update, in_catalog, pinned)
                status = pinned.deferral(update)
                latest_label = latest_text(latest, source.prerelease_raw if source else "", update)
                latest_item = sortable_item(
                    f"{status} · {latest_label}" if status else latest_label,
                    version_sort_key(update or latest),
                )
                self.table.setItem(index, 4, latest_item)
                self.table.setItem(index, 5, sortable_item(""))

                actions = QWidget()
                actions_layout = QHBoxLayout(actions)
                actions_layout.setContentsMargins(4, 0, 4, 0)
                label, tip, enabled = self._row_state[guid].main_action()
                main_button = QPushButton(label)
                main_button.setToolTip(tip)
                main_button.setEnabled(enabled)
                main_button.clicked.connect(lambda _=False, value=guid, action=label: self._run_main_action(action, value))
                actions_layout.addWidget(main_button)
                remove_btn = QPushButton("Remove")
                remove_btn.clicked.connect(lambda _=False, value=guid: self.remove_requested.emit(value))
                actions_layout.addWidget(remove_btn)
                self._enable_row_context_menu(actions, guid)
                self.table.setCellWidget(index, 5, actions)
        self._apply_action_state()
        self._apply_filter()
        row = self._row_for_guid(keep) if keep else -1
        if row >= 0 and row != self.table.currentRow():
            self.table.setCurrentCell(row, max(self.table.currentColumn(), 1))

    def set_bundles(self, bundles) -> None:
        # One sortable row per pin. Child controls have no independent pack actions.
        for guid in self._bundles.keys() - bundles.keys():
            row = self._row_for_guid(guid)
            if row >= 0:
                self.table.removeCellWidget(row, 1)
        self._bundles = bundles
        self._expanded.intersection_update(bundles)
        for guid, plugins in bundles.items():
            row = self._row_for_guid(guid)
            if row < 0:
                continue
            name = self.table.item(row, 1).text()
            panel = QWidget()
            layout = QVBoxLayout(panel)
            layout.setContentsMargins(2, 0, 0, 0)
            layout.setSpacing(0)
            parent = QToolButton()
            parent.setAutoRaise(True)
            parent.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            parent.setCheckable(False)
            parent.setStyleSheet("QToolButton { border: none; background: transparent; text-align: left; }")
            parent.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            parent.setText(f"{name}  ({len(plugins)} included)".replace("&", "&&"))
            parent.clicked.connect(lambda _, g=guid: self._toggle_bundle(g))
            layout.addWidget(parent)
            for plugin in plugins:
                child = QPushButton(f"    ↳ {plugin.name}  {plugin.version}".replace("&", "&&"))
                child.hide()
                child.setFlat(True)
                child.setStyleSheet("QPushButton { text-align: left; border: none; background: transparent; padding: 1px 0px; }")
                child.setToolTip(f"{plugin.guid} · Bundled with {name}. Managed with the parent mod.")
                child.clicked.connect(lambda _, g=guid, p=plugin: self.bundled_details_requested.emit(g, p))
                layout.addWidget(child)
            self._enable_row_context_menu(parent, guid)
            self.table.setCellWidget(row, 1, panel)
        self._color_bundles()
        self._apply_filter()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.table and event.type() == QEvent.Type.FontChange and self._expanded:
            self._apply_filter()
        elif watched is self.table and event.type() == QEvent.Type.PaletteChange:
            self._color_bundles()
        return super().eventFilter(watched, event)

    def _color_bundles(self) -> None:
        """Give bundle panels the text color of the row behind them."""
        source, selection = self.table.palette(), self.table.selectionModel()
        for guid in self._bundles:
            row = self._row_for_guid(guid)
            panel = self.table.cellWidget(row, 1)
            if panel is None:
                continue
            selected = selection.isRowSelected(row)
            role = QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
            # Set on each button, since ones with a stylesheet don't take the panel's palette.
            for button in panel.findChildren(QAbstractButton):
                palette = button.palette()
                for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
                    palette.setColor(group, QPalette.ColorRole.ButtonText, source.color(group, role))
                button.setPalette(palette)

    def apply_appearance(self, contrast_mode: str, text_scale: int) -> None:
        apply_view_contrast(self.table, contrast_mode)
        refresh_table_row_heights(self.table, text_scale)
        self._apply_filter()

    def _toggle_bundle(self, guid: str) -> None:
        self.reveal_mod(guid)
        self._expanded.symmetric_difference_update({guid})
        self._apply_filter()

    def reveal_bundle(self, guid: str) -> None:
        self._expanded.add(guid)
        self.reveal_mod(guid)
        self._apply_filter()

    def _apply_filter(self) -> None:
        query = self._filter.text().strip().casefold()
        for row in range(self.table.rowCount()):
            items = [self.table.item(row, column) for column in (1, 2)]
            matches = any(item is not None and query in item.text().casefold() for item in items)
            guid = items[1].text() if items[1] else ""
            panel = self.table.cellWidget(row, 1)
            if guid in self._bundles and panel:
                child_hit = bool(query) and any(query in f"{p.name} {p.guid}".casefold() for p in self._bundles[guid])
                expanded = guid in self._expanded
                layout = panel.layout()
                arrow = Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
                toggle = layout.itemAt(0).widget()
                toggle.setArrowType(arrow)
                toggle.setToolTip("Collapse included plugins" if expanded else "Expand included plugins")
                height = max(self.table.verticalHeader().defaultSectionSize(), toggle.sizeHint().height() + 4)
                for index in range(1, layout.count()):
                    child = layout.itemAt(index).widget()
                    child.setVisible(expanded)
                    if expanded:
                        height += child.sizeHint().height() + 2
                self.table.setRowHeight(row, height)
                matches = matches or child_hit
            else:
                self.table.setRowHeight(row, self.table.verticalHeader().defaultSectionSize())
            self.table.setRowHidden(row, not matches)
        self._apply_action_state()

    def refresh_enabled(self, pack: ModPack) -> bool:
        """Update checkbox state without rebuilding rows or rescanning artifacts."""
        by_guid = {mod.guid: mod.enabled for mod in pack.mods}
        if self._shown_pack_id != pack.id or set(self._row_state) != set(by_guid):
            return False
        self._enabled_by_guid = by_guid
        with self._enabled_sorting_paused():
            for row in range(self.table.rowCount()):
                guid = self.table.item(row, 2).text()
                self._set_row_enabled(row, by_guid[guid])
        self._refresh_enabled_header()
        return True

    def mod_enabled_changed(self, guid: str, enabled: bool) -> None:
        """Receive committed state from the worker through a queued Qt signal."""
        if guid not in self._enabled_by_guid:
            return
        self._enabled_by_guid[guid] = enabled
        with self._enabled_sorting_paused():
            for row in range(self.table.rowCount()):
                if self.table.item(row, 2).text() == guid:
                    self._set_row_enabled(row, enabled)
                    break
        self._refresh_enabled_header()

    def _enabled_sorting_paused(self):
        # Enabled changes only affect the order when On is one of the sort
        # columns. Skip re-sorting (and its layout) for the ordinary case.
        return sorting_paused(self.table) if 0 in sort_columns(self.table) else nullcontext()

    def mod_checkbox(self, guid: str) -> QCheckBox | None:
        for row in range(self.table.rowCount()):
            if self.table.item(row, 2).text() == guid:
                return self.table.cellWidget(row, 0).findChild(QCheckBox)
        return None

    def _checkbox_toggled(self, guid: str, enabled: bool, checkbox: QCheckBox) -> None:
        if self._bulk_busy:
            blocked = checkbox.blockSignals(True)
            checkbox.setChecked(self._enabled_by_guid[guid])
            checkbox.blockSignals(blocked)
            return
        self.toggle_enabled.emit(guid, enabled)

    def _set_row_enabled(self, row: int, enabled: bool) -> None:
        checkbox = self.table.cellWidget(row, 0).findChild(QCheckBox)
        blocked = checkbox.blockSignals(True)
        checkbox.setChecked(enabled)
        checkbox.blockSignals(blocked)
        self.table.item(row, 0).setData(Qt.ItemDataRole.UserRole, int(enabled))

    def _refresh_enabled_header(self) -> None:
        values = self._enabled_by_guid.values()
        self._bulk_available = (any(not value for value in values), any(self._enabled_by_guid.values()))
        self._apply_action_state()
        self._update_subtitle()

    def _update_subtitle(self) -> None:
        if self._shown_pack_id is None:
            self.subtitle.setText("")
            return
        count = f"{sum(self._enabled_by_guid.values())}/{len(self._enabled_by_guid)}"
        if self._progress_prefix in ("All mods enabled", "All mods disabled"):
            message = f"{self._progress_prefix} ({count})"
        else:
            message = f"{self._progress_prefix} {count} mods enabled".strip()
        self.subtitle.setText(f"{message} · {self._subtitle_tail}")

    def show_operation_progress(self, message: str) -> None:
        self._progress_timer.stop()
        self._progress_prefix = message
        color = "#885c00" if self.palette().color(QPalette.ColorRole.Window).lightness() > 128 else "#efc46d"
        self.subtitle.setStyleSheet(f"QLabel {{ color: {color}; }}")
        self._update_subtitle()

    def show_operation_result(self, message: str, *, success: bool) -> None:
        self._progress_timer.stop()
        self._progress_prefix = message
        light = self.palette().color(QPalette.ColorRole.Window).lightness() > 128
        color = ("#1b6e28" if light else "#79cd86") if success else ("#a34119" if light else "#f4a56d")
        self.subtitle.setStyleSheet(f"QLabel {{ color: {color}; }}")
        self._update_subtitle()
        if success:
            self._progress_timer.start()

    def _reset_operation_progress(self) -> None:
        self._progress_prefix = ""
        self.subtitle.setStyleSheet("")
        self.subtitle.setToolTip("")
        self._update_subtitle()

    def set_actions_blocked(self, blocked: bool, reason: str = "") -> None:
        """Disable or re-enable the pack-wide buttons.

        While blocked, ``reason`` replaces the Update all label, so the wait it shows has a visible cause.
        """
        self._actions_blocked = blocked
        self._blocked_reason = reason if blocked else ""
        self._apply_action_state()

    def _apply_action_state(self) -> None:
        count = len(self.updatable_guids())
        others = self._other_pack_updates
        self.update_all.setVisible(count + others > 0)
        if self._freeze_bulk_actions:
            return
        idle = not self._bulk_busy and not self._actions_blocked
        self.check_all.setEnabled(self._bulk_available[0] and idle)
        self.uncheck_all.setEnabled(self._bulk_available[1] and idle)
        self.update_all.setEnabled(idle)
        waiting = self._blocked_reason if not idle else ""
        self.update_all.setText(waiting or "Update all")
        hidden = self._hidden_updatable_count()
        self.update_all.setToolTip(
            f"{waiting} Update all becomes available when it finishes."
            if waiting
            else self._update_all_tip(count, hidden, others)
        )

    @staticmethod
    def _update_all_tip(count: int, hidden: int, others: int) -> str:
        if not count:
            return f"Update {others} mod(s) in other packs to the latest version from their source"
        tip = f"Update {count} mod(s) to the latest version from their source"
        if hidden:
            tip += f", including {hidden} hidden by the filter"
        if others:
            tip += f", and {others} in other packs"
        return tip

    def set_other_pack_updates(self, count: int) -> None:
        """Count ``count`` updates in other packs toward Update all, for when it updates every pack."""
        self._other_pack_updates = count
        self._apply_action_state()

    def _hidden_updatable_count(self) -> int:
        updatable = set(self.updatable_guids())
        hidden = 0
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 2)
            if item is not None and self.table.isRowHidden(row) and item.text() in updatable:
                hidden += 1
        return hidden

    def clear_operation_status(self) -> None:
        self._progress_timer.stop()
        if self._progress_prefix or self.subtitle.styleSheet():
            self._reset_operation_progress()

    def set_bulk_busy(self, busy: bool, *, visual: bool = True) -> None:
        self._bulk_busy = busy
        self._freeze_bulk_actions = busy and not visual
        self._apply_action_state()
        if visual:
            self.import_file.setEnabled(bool(self._row_state) and not busy)
            for row in range(self.table.rowCount()):
                for column in (0, 3, 5):
                    widget = self.table.cellWidget(row, column)
                    if widget is not None:
                        widget.setEnabled(not busy)

    def available_updates(self) -> int:
        """Number of mods in the current pack that its Update buttons can update."""
        return len(self.updatable_guids())

    def updatable_guids(self) -> list[str]:
        """Return the GUIDs of the pack's mods whose source has a newer version."""
        return [guid for guid, row in self._row_state.items() if row.can_update]

    def _run_main_action(self, action: str, guid: str) -> None:
        signals = {
            "Update": self.update_requested,
            "Download": self.download_requested,
            "Import": self.import_requested,
        }
        signals[action].emit(guid)

    def _version_combo(
        self,
        pinned: PinnedMod,
        library_versions: list[tuple[str, str]],
        *,
        catalog_latest_raw: str,
        catalog_latest_version: str | None,
        catalog_prerelease_raw: str,
        has_repo: bool,
        missing: bool,
    ) -> QComboBox:
        combo = _VersionCombo()
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        combo.setToolTip("Choose which version this pack uses")
        combo.setProperty("pinned_version", pinned.version)
        current_id = pinned.version
        current_index = 0
        for index, (label, data) in enumerate(
            pack_version_items(
                pinned,
                library_versions,
                catalog_latest_raw=catalog_latest_raw,
                catalog_latest_version=catalog_latest_version,
                catalog_prerelease_raw=catalog_prerelease_raw,
                has_repo=has_repo,
                missing=missing,
            )
        ):
            combo.addItem(label, data)
            if isinstance(data, tuple) and data and data[0] == current_id:
                current_index = index
        combo.blockSignals(True)
        combo.setCurrentIndex(current_index)
        combo.blockSignals(False)
        guid = pinned.guid
        combo.currentIndexChanged.connect(
            lambda index, widget=combo, value=guid: self._on_version_chosen(value, widget, index)
        )
        return combo

    def _on_version_chosen(self, guid: str, combo: QComboBox, index: int) -> None:
        if self._bulk_busy:
            self._restore_combo(combo)
            return
        if index < 0:
            return
        data = combo.itemData(index)
        if data == BROWSE_VERSIONS:
            self._restore_combo(combo)
            self.browse_versions_requested.emit(guid)
            return
        if not isinstance(data, tuple) or len(data) != 2:
            return
        version, version_raw = str(data[0]), str(data[1])
        self.version_requested.emit(guid, version, version_raw)

    def _restore_combo(self, combo: QComboBox) -> None:
        pinned_version = combo.property("pinned_version")
        combo.blockSignals(True)
        for index in range(combo.count()):
            data = combo.itemData(index)
            if isinstance(data, tuple) and data and data[0] == pinned_version:
                combo.setCurrentIndex(index)
                break
        combo.blockSignals(False)

    def _enable_row_context_menu(self, widget: QWidget, guid: str) -> None:
        widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        widget.customContextMenuRequested.connect(
            lambda pos, value=guid, host=widget: self._popup_menu_for_guid(value, host.mapToGlobal(pos))
        )

    def _show_table_context_menu(self, pos) -> None:
        row = self.table.indexAt(pos).row()
        item = self.table.item(row, 2)
        if item is None:
            return
        self.table.selectRow(row)
        self._popup_menu_for_guid(item.text(), self.table.viewport().mapToGlobal(pos))

    def _popup_menu_for_guid(self, guid: str, global_pos) -> None:
        menu = self._menu_for_guid(guid)
        if menu is None:
            return
        menu.exec(global_pos)

    def _menu_for_guid(self, guid: str) -> QMenu | None:
        state = self._row_state.get(guid)
        if state is None:
            return None
        repo, in_catalog = state.repo, state.in_catalog
        editable = not self._bulk_busy
        menu = QMenu(self)
        page = repo_page_url(repo)
        if page:
            label = "Open GitLab in browser" if "gitlab.com" in page.lower() else "Open GitHub in browser"
            open_repo = menu.addAction(label)
            open_repo.setToolTip(page)
            open_repo.triggered.connect(lambda _=False, url=page: open_web_url(url, self))
        else:
            add_repo = menu.addAction("Add repository")
            add_repo.setEnabled(editable)
            add_repo.triggered.connect(lambda _=False, value=guid: self.find_repo_requested.emit(value))
        if in_catalog:
            show_catalog = menu.addAction("Show in Catalog")
            show_catalog.triggered.connect(
                lambda _=False, value=guid: self.show_in_catalog_requested.emit(value)
            )
        history_action = menu.addAction("History")
        history_action.triggered.connect(lambda _=False, value=guid: self.mod_history_requested.emit(value))
        menu.addSeparator()
        label, tip, enabled = state.main_action()
        main_action = menu.addAction(label)
        main_action.setToolTip(tip)
        main_action.setEnabled(editable and enabled)
        main_action.triggered.connect(lambda _=False, value=guid, action=label: self._run_main_action(action, value))

        def preference(label: str, skip: str = "", pause: bool = False) -> None:
            action = menu.addAction(label)
            action.setEnabled(editable and not self._actions_blocked)
            action.triggered.connect(lambda: self.preference_requested.emit(guid, skip, pause))

        if state.pin.updates_paused:
            preference("Resume updates")
        else:
            if state.pin.skipped_version:
                preference(f"Stop skipping {state.pin.skipped_version}")
            if state.can_update:
                preference(f"Skip version {state.target}", skip=state.target)
            if repo or in_catalog:
                preference("Pause updates", pause=True)
        edit_config = menu.addAction("Edit config")
        edit_config.setEnabled(editable)
        edit_config.triggered.connect(lambda _=False, value=guid: self.edit_config_requested.emit(value))
        remove = menu.addAction("Remove")
        remove.setEnabled(editable)
        remove.triggered.connect(lambda _=False, value=guid: self.remove_requested.emit(value))
        return menu


def _local_date(value: str) -> str:
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y/%m/%d, %H:%M")
    except (ValueError, OSError, OverflowError):
        return ""
