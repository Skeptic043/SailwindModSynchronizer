from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QLineEdit,
    QMenu,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from sailwind_mod_sync.catalog.custom import is_hidden, same_repo, source_key
from sailwind_mod_sync.catalog.github import repo_short_name
from sailwind_mod_sync.catalog.mvc import find_entry
from sailwind_mod_sync.catalog.release_index import parse_utc
from sailwind_mod_sync.models import CatalogEntry, ModPack, PinnedMod, update_target
from sailwind_mod_sync.ui.appearance import apply_view_contrast, refresh_table_row_heights
from sailwind_mod_sync.ui.library_view import format_size
from sailwind_mod_sync.ui.links import repo_button
from sailwind_mod_sync.ui.tables import (
    ColumnLayout,
    enable_column_resize,
    enable_column_sort,
    latest_text,
    sortable_item,
    sorting_paused,
    version_sort_key,
)

NAME_COLUMN, SOURCE_COLUMN, GUID_COLUMN, LATEST_COLUMN, STATUS_COLUMN, ACTIONS_COLUMN, REPO_COLUMN, DATE_COLUMN, SIZE_COLUMN = range(9)
_SOURCE_KEY_ROLE = Qt.ItemDataRole.UserRole + 1


class CatalogView(QWidget):
    install_requested = Signal(str, str)
    bundle_requested = Signal(str)
    remove_custom_requested = Signal(str, str)
    hide_requested = Signal(str, str)
    details_requested = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._entries: list[CatalogEntry] = []
        self._entries_by_key: dict[str, CatalogEntry] = {}
        self._pack: ModPack | None = None
        self._bundles = {}
        self._prereleases = False
        self._hidden: set[str] = set()
        self._revealed_key = ""
        self._syncing_table = False
        self._filter = QLineEdit()
        self._filter.setPlaceholderText("Filter catalog…")
        self._filter.setClearButtonEnabled(True)
        self._filter.textChanged.connect(self._apply_filter)
        self.hide_in_pack = QCheckBox("Hide mods in current pack")
        self.hide_in_pack.setToolTip("Hide catalog rows that are already pinned on the selected pack")
        self.hide_in_pack.toggled.connect(self._apply_filter)

        refresh = QPushButton("Refresh catalog")
        self.refresh_clicked = refresh.clicked
        add_repo = QPushButton("Add GitHub repo")
        add_repo.setToolTip(
            "Add a GitHub or GitLab repository that is not in ModVersionChecker, "
            "or another source of a mod that is"
        )
        self.add_repo_clicked = add_repo.clicked

        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels([
            "Name", "Source", "GUID", "Latest", "Status", "Pack", "Repository", "Last updated", "Size",
        ])
        metrics = self.table.fontMetrics()
        pack_width = max(112, metrics.horizontalAdvance("Switch source") + 28)
        repo_width = max(165, metrics.horizontalAdvance("Open GitHub in browser") + 28)
        date_width = max(120, metrics.horizontalAdvance("Last updated") + 36)
        size_width = max(84, metrics.horizontalAdvance("999.9 MB") + 28)
        enable_column_resize(self.table, [180, 155, 210, 100, 135, pack_width, repo_width, date_width, size_width])
        header = self.table.horizontalHeader()
        header.moveSection(header.visualIndex(DATE_COLUMN), header.visualIndex(STATUS_COLUMN))
        header.moveSection(header.visualIndex(SIZE_COLUMN), header.visualIndex(STATUS_COLUMN))
        enable_column_sort(self.table, default_column=NAME_COLUMN)
        self.columns = ColumnLayout(
            self.table,
            locked={NAME_COLUMN, ACTIONS_COLUMN},
            previous_counts=(6, 8),
            default_hidden={SIZE_COLUMN},
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setToolTip("Double-click a mod for details")
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_context_menu)
        self.table.cellDoubleClicked.connect(self._on_double_click)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.installEventFilter(self)

        top = QHBoxLayout()
        top.addWidget(self._filter, 1)
        top.addWidget(self.hide_in_pack)
        top.addWidget(add_repo)
        top.addWidget(refresh)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.table)

    def set_data(
        self,
        entries: list[CatalogEntry],
        pack: ModPack | None,
        hidden_guids: set[str] | list[str] | None = None,
        *,
        prereleases: bool = False,
    ) -> None:
        """Show ``entries`` for ``pack``; with ``prereleases``, newer prereleases count as updates."""
        self._prereleases = prereleases
        self._entries = entries
        self._entries_by_key = {source_key(entry): entry for entry in entries}
        self._pack = pack
        self._bundles = {}
        self._hidden = {key for key in (hidden_guids or []) if key}
        self._apply_filter()

    def set_bundles(self, inventory, names) -> None:
        bundles = inventory.children()
        self._providers = inventory.providers()
        if not bundles and not self._bundles:
            return
        self._bundles = {}
        for guid, plugins in bundles.items():
            for plugin in plugins:
                self._bundles.setdefault(plugin.guid.casefold(), []).append((guid, names.get(guid, guid), plugin.version))
        selected = self._key_at_row(self.table.currentRow())
        self._apply_filter()
        self.table.setCurrentCell(self._row_for_key(selected), NAME_COLUMN)

    def _same_package(self, entry: CatalogEntry, owner: str) -> bool:
        # A local import may use a companion plugin as the pin for the same release.
        pin = self._pack.find_mod(owner) if self._pack else None
        return bool(pin and shares_package_folder(entry, pin))

    def _included(self, entry: CatalogEntry):
        keys = [g.casefold() for g in [entry.primary_guid, *entry.guids]]
        key = next((g for g in keys if g in self._bundles), "")
        copies = self._bundles.get(key, [])
        if not copies or not self._pack:
            return None
        active = [c for c in copies if (pin := self._pack.find_mod(c[0])) and pin.enabled]
        owner, name, version = (active or copies)[0]
        enabled = [p for p in self._providers[key] if p.enabled]
        duplicate = len(enabled) > 1
        if enabled and not active:
            return None
        if not duplicate and self._same_package(entry, owner):
            status = "In pack" if active else "In pack (disabled)"
            return owner, status, f"Installed as {name}. View the full bundle in Pack.", bool(active)
        status = "Duplicate plugin" if duplicate else f"Included with {name}"
        if not active:
            status += " (disabled)"
        return owner, status, f"{name} includes version {version}. View it in the Pack tab.", bool(active)

    def _apply_filter(self) -> None:
        query = self._filter.text().strip().lower()
        hide_in_pack = self.hide_in_pack.isChecked()
        rows = [
            entry
            for entry in self._entries
            if _entry_matches_filter(entry, query)
            and not is_hidden(entry, self._hidden)
            and not (hide_in_pack and (_pinned_from_entry(entry, self._pack) is not None
                                       or ((bundle := self._included(entry)) and bundle[3])))
        ]
        self._syncing_table = True
        try:
            with sorting_paused(self.table):
                self.table.setRowCount(len(rows))
                for index, entry in enumerate(rows):
                    key = source_key(entry)
                    name_item = sortable_item(entry.name)
                    name_item.setData(_SOURCE_KEY_ROLE, key)
                    self.table.setItem(index, NAME_COLUMN, name_item)
                    source_item = sortable_item(repo_short_name(entry.repo))
                    source_item.setToolTip(entry.repo)
                    self.table.setItem(index, SOURCE_COLUMN, source_item)
                    guid_item = sortable_item(entry.guid_label, entry.primary_guid.casefold())
                    guid_item.setToolTip("\n".join(entry.guids))
                    self.table.setItem(index, GUID_COLUMN, guid_item)
                    latest = latest_text(entry.latest_raw or "", entry.prerelease_raw) or (
                        "none" if not entry.available else ""
                    )
                    latest_key = (0 if entry.available else 1, version_sort_key(entry.latest_raw))
                    self.table.setItem(index, LATEST_COLUMN, sortable_item(latest, latest_key))
                    status = _catalog_status(entry, self._pack, prereleases=self._prereleases)
                    bundle = self._included(entry)
                    status_item = sortable_item(bundle[1] if bundle else status)
                    if bundle:
                        status_item.setToolTip(bundle[2])
                    self.table.setItem(index, STATUS_COLUMN, status_item)
                    published = parse_utc(entry.published_at)
                    local = published.astimezone() if published else None
                    date = sortable_item(local.strftime("%Y/%m/%d") if local else "—",
                                         published.timestamp() if published else float("-inf"))
                    date.setToolTip(
                        f"{entry.latest_raw} published {local:%Y/%m/%d, %H:%M}" if local
                        else "Release date unavailable. Try Tools → Check for mod updates."
                    )
                    self.table.setItem(index, DATE_COLUMN, date)
                    size = entry.download_size if entry.download_size > 0 else 0
                    size_item = sortable_item(format_size(size) if size else "—", size if size else -1)
                    size_item.setToolTip(
                        f"{entry.latest_raw} download size: {format_size(size)}" if size
                        else "Download size unavailable. Try Tools → Check for mod updates."
                    )
                    self.table.setItem(index, SIZE_COLUMN, size_item)
                    self._set_actions(index, entry)
                self._paint_rows()
        finally:
            self._syncing_table = False

    def _paint_rows(self) -> None:
        """Color the revealed mod's row and the rows of mods in the pack."""
        in_pack_bg = _in_pack_row_background(self.table)
        palette = self.table.palette()
        revealed_bg = palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.Highlight)
        revealed_fg = palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.HighlightedText)
        in_pack = {source_key(entry) for entry in self._entries if _pinned_from_entry(entry, self._pack) is not None}
        for row in range(self.table.rowCount()):
            key = self.table.item(row, NAME_COLUMN).data(_SOURCE_KEY_ROLE)
            if key == self._revealed_key:
                _paint_row(self.table, row, revealed_bg, revealed_fg)
            elif key in in_pack:
                _paint_row(self.table, row, in_pack_bg)

    def _set_actions(self, row: int, entry: CatalogEntry) -> None:
        label, tip = catalog_pack_button(entry, self._pack, prereleases=self._prereleases)
        bundle = self._included(entry)
        if bundle:
            button = QPushButton("View")
            button.setToolTip(bundle[2])
            button.clicked.connect(lambda: self.bundle_requested.emit(bundle[0]))
        else:
            button = QPushButton(label)
            button.setEnabled(entry.available and self._pack is not None)
            button.setToolTip("Select a ModPack first" if self._pack is None else tip)
            button.clicked.connect(
                lambda _=False, value=entry: self.install_requested.emit(value.primary_guid, value.repo)
            )
        for column, control in ((ACTIONS_COLUMN, button), (REPO_COLUMN, repo_button(entry.repo))):
            cell = QWidget()
            layout = QHBoxLayout(cell)
            layout.setContentsMargins(4, 0, 4, 0)
            layout.addWidget(control)
            self._enable_row_context_menu(cell, entry)
            self.table.setItem(row, column, sortable_item(""))
            self.table.setCellWidget(row, column, cell)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.table and event.type() == QEvent.Type.PaletteChange:
            self._paint_rows()
        return super().eventFilter(watched, event)

    def apply_appearance(self, contrast_mode: str, text_scale: int) -> None:
        apply_view_contrast(self.table, contrast_mode)
        refresh_table_row_heights(self.table, text_scale)

    def reveal_mod(self, guid: str, repo: str = "") -> bool:
        target = _entry_for_mod(self._entries, guid, repo)
        if target is None:
            return False
        self._revealed_key = source_key(target)
        self._hidden.discard(source_key(target))
        self._hidden.difference_update(guid for guid in target.guids if guid)
        self._clear_filters()
        if not self._select_revealed_row():
            return False
        QTimer.singleShot(0, self, self._select_revealed_row)
        return True

    def _clear_filters(self) -> None:
        self.hide_in_pack.blockSignals(True)
        self._filter.blockSignals(True)
        self.hide_in_pack.setChecked(False)
        self._filter.clear()
        self.hide_in_pack.blockSignals(False)
        self._filter.blockSignals(False)
        self._apply_filter()

    def _select_revealed_row(self) -> bool:
        row = self._row_for_key(self._revealed_key)
        if row < 0:
            return False
        self._syncing_table = True
        try:
            self.table.setFocus(Qt.FocusReason.OtherFocusReason)
            self.table.clearSelection()
            self.table.selectRow(row)
            self.table.setCurrentCell(row, NAME_COLUMN)
            item = self.table.item(row, NAME_COLUMN)
            if item is not None:
                self.table.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)
        finally:
            self._syncing_table = False
        return True

    def _on_selection_changed(self) -> None:
        if self._syncing_table or not self._revealed_key:
            return
        row = self.table.currentRow()
        if row >= 0 and self._key_at_row(row) == self._revealed_key:
            return
        self._clear_revealed_highlight()

    def _clear_revealed_highlight(self) -> None:
        key = self._revealed_key
        if not key:
            return
        row = self._row_for_key(key)
        self._revealed_key = ""
        if row < 0:
            return
        _clear_row_paint(self.table, row)
        entry = self._entries_by_key.get(key)
        if entry is not None and _pinned_from_entry(entry, self._pack) is not None:
            _paint_row(self.table, row, _in_pack_row_background(self.table))

    def _row_for_key(self, key: str) -> int:
        if not key:
            return -1
        for row in range(self.table.rowCount()):
            if self._key_at_row(row) == key:
                return row
        return -1

    def _key_at_row(self, row: int) -> str:
        item = self.table.item(row, NAME_COLUMN)
        if item is None:
            return ""
        return str(item.data(_SOURCE_KEY_ROLE) or "")

    def selected_mod(self) -> tuple[str, str] | None:
        """(name, repository) of the selected row."""
        entry = self._entry_at_row(self.table.currentRow())
        if entry is None:
            return None
        return entry.name or entry.primary_guid, entry.repo

    def _entry_at_row(self, row: int) -> CatalogEntry | None:
        return self._entries_by_key.get(self._key_at_row(row))

    def _enable_row_context_menu(self, widget: QWidget, entry: CatalogEntry) -> None:
        for host in (widget, *widget.findChildren(QPushButton)):
            host.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            host.customContextMenuRequested.connect(
                lambda pos, value=entry, owner=host: self._popup_menu_for_entry(value, owner.mapToGlobal(pos))
            )

    def _show_table_context_menu(self, pos) -> None:
        row = self.table.indexAt(pos).row()
        entry = self._entry_at_row(row)
        if entry is None:
            return
        self.table.selectRow(row)
        self._popup_menu_for_entry(entry, self.table.viewport().mapToGlobal(pos))

    def _popup_menu_for_entry(self, entry: CatalogEntry, global_pos) -> None:
        self._menu_for_entry(entry).exec(global_pos)

    def _menu_for_entry(self, entry: CatalogEntry) -> QMenu:
        menu = QMenu(self)
        details = menu.addAction("Show details")
        details.setToolTip("Open this mod's details, as double-clicking it does")
        details.triggered.connect(
            lambda _=False, value=entry: self.details_requested.emit(value.primary_guid, value.repo)
        )
        bundle = self._included(entry)
        if bundle and entry.available and not self._same_package(entry, bundle[0]):
            install = menu.addAction("Choose standalone version…")
            install.triggered.connect(lambda: self.install_requested.emit(entry.primary_guid, entry.repo))
        menu.addSeparator()
        if entry.custom:
            remove = menu.addAction("Remove from Catalog")
            remove.setToolTip("Remove this repository from your catalog")
            remove.triggered.connect(
                lambda _=False, value=entry: self.remove_custom_requested.emit(value.primary_guid, value.repo)
            )
        else:
            hide = menu.addAction("Hide mod from Catalog")
            hide.setToolTip("Hide this source of the mod from the Catalog tab. Restore it from Tools → Hidden mods.")
            hide.triggered.connect(
                lambda _=False, value=entry: self.hide_requested.emit(value.primary_guid, value.repo)
            )
        return menu

    def _on_double_click(self, row: int, _column: int) -> None:
        entry = self._entry_at_row(row)
        if entry is not None:
            self.details_requested.emit(entry.primary_guid, entry.repo)


def catalog_pack_button(entry: CatalogEntry, pack: ModPack | None, *, prereleases: bool = False) -> tuple[str, str]:
    pinned = _pinned_for_entry(entry, pack)
    if pinned is None:
        return (
            "Add to pack",
            "Download this mod and add it to the selected pack. You can choose a version.",
        )
    if not _pinned_from_source(entry, pinned):
        return (
            "Switch source",
            f"The pack has this mod from {repo_short_name(pinned.repo)}. "
            f"Choose a version from {repo_short_name(entry.repo)} to use instead.",
        )
    if pinned.offered_update(entry, prereleases=prereleases):
        return (
            "Update",
            "A newer version is available. Choose a version to download and pin on the pack.",
        )
    return (
        "In pack",
        f"Already in the pack at {pinned.version_raw or pinned.version}. Click to choose a different version.",
    )


def shares_package_folder(entry: CatalogEntry, pin: PinnedMod) -> bool:
    return bool(same_repo(pin.repo, entry.repo) and set(pin.plugin_folders).intersection(entry.plugin_folders))


def _pinned_for_entry(entry: CatalogEntry, pack: ModPack | None) -> PinnedMod | None:
    if pack is None:
        return None
    for guid in entry.guids:
        pinned = pack.find_mod(guid)
        if pinned is not None:
            return pinned
    return None


def _pinned_from_source(entry: CatalogEntry, pinned: PinnedMod) -> bool:
    return not pinned.repo or same_repo(pinned.repo, entry.repo)


def _pinned_from_entry(entry: CatalogEntry, pack: ModPack | None) -> PinnedMod | None:
    pinned = _pinned_for_entry(entry, pack)
    if pinned is None or not _pinned_from_source(entry, pinned):
        return None
    return pinned


def _catalog_status(entry: CatalogEntry, pack: ModPack | None, *, prereleases: bool) -> str:
    if not entry.available:
        return "Unavailable"
    pinned = _pinned_for_entry(entry, pack)
    if pinned is None:
        return "Custom" if entry.custom else "Available"
    if not _pinned_from_source(entry, pinned):
        return "Other source in pack"
    target = update_target(entry, pinned.version, prereleases=prereleases)
    if status := pinned.deferral(target):
        return f"{status} · {pinned.version}"
    if target:
        return "Update"
    return f"Installed {pinned.version}"


def _entry_matches_filter(entry: CatalogEntry, query: str) -> bool:
    if not query:
        return True
    return (
        query in entry.name.lower()
        or query in entry.primary_guid.lower()
        or query in entry.repo.lower()
        or any(query in guid.lower() for guid in entry.guids)
    )


def _in_pack_row_background(widget: QWidget) -> QColor:
    palette = widget.palette()
    group = QPalette.ColorGroup.Active
    base = palette.color(group, QPalette.ColorRole.Base)
    text = palette.color(group, QPalette.ColorRole.Text)
    accent = palette.color(group, QPalette.ColorRole.Highlight)
    # Blend towards text as well as the theme accent so even black and white bases change.
    channels = zip(base.getRgb()[:3], text.getRgb()[:3], accent.getRgb()[:3])
    return QColor(*((41 * bg + 6 * fg + 3 * highlight) // 50 for bg, fg, highlight in channels))


def _entry_for_mod(entries: list[CatalogEntry], guid: str, repo: str = "") -> CatalogEntry | None:
    if guid:
        found = (find_entry(entries, guid, repo) if repo else None) or find_entry(entries, guid)
        if found is not None:
            return found
    if repo:
        for entry in entries:
            if same_repo(entry.repo, repo):
                return entry
    return None


def _clear_row_paint(table: QTableWidget, row: int) -> None:
    for column in range(table.columnCount()):
        item = table.item(row, column)
        if item is not None:
            item.setData(Qt.ItemDataRole.BackgroundRole, None)
            item.setData(Qt.ItemDataRole.ForegroundRole, None)
        if cell := table.cellWidget(row, column):
            cell.setAutoFillBackground(False)


def _paint_row(
    table: QTableWidget,
    row: int,
    color: QColor,
    text: QColor | None = None,
) -> None:
    brush = QBrush(color)
    text_brush = QBrush(text) if text is not None else None
    for column in range(table.columnCount()):
        item = table.item(row, column)
        if item is not None:
            item.setBackground(brush)
            if text_brush is not None:
                item.setForeground(text_brush)
        if cell := table.cellWidget(row, column):
            cell.setAutoFillBackground(True)
            palette = cell.palette()
            palette.setColor(QPalette.ColorRole.Window, color)
            cell.setPalette(palette)
