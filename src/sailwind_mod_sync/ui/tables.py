from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from contextlib import contextmanager

from PySide6.QtCore import QByteArray, QObject, Qt, Signal
from PySide6.QtWidgets import QHeaderView, QMenu, QTableWidget, QTableWidgetItem

from sailwind_mod_sync.models import version_key


class SortableItem(QTableWidgetItem):
    def __lt__(self, other: QTableWidgetItem) -> bool:  # type: ignore[override]
        if not isinstance(other, QTableWidgetItem):
            return super().__lt__(other)
        left = self.data(Qt.ItemDataRole.UserRole)
        right = other.data(Qt.ItemDataRole.UserRole)
        if left is not None and right is not None:
            try:
                return left < right
            except TypeError:
                pass
        return self.text().casefold() < other.text().casefold()


def sortable_item(text: str, key: object | None = None) -> SortableItem:
    item = SortableItem(text)
    item.setData(Qt.ItemDataRole.UserRole, text.casefold() if key is None else key)
    item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
    return item


def version_sort_key(raw: str | None) -> tuple:
    return version_key(raw)


def latest_text(latest: str, prerelease: str, update: str = "") -> str:
    """Text of a Latest cell: the release, then any newer prerelease, marking the one that ``update`` names."""
    parts = []
    if latest:
        parts.append(f"{latest} (update)" if update == latest else latest)
    if prerelease:
        parts.append(f"{prerelease} (prerelease update)" if update == prerelease else f"{prerelease} (prerelease)")
    return " · ".join(parts)


def enable_column_resize(table: QTableWidget, widths: list[int] | None = None) -> None:
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    header.setStretchLastSection(False)
    header.setMinimumSectionSize(36)
    if widths:
        for index, width in enumerate(widths):
            if index < table.columnCount():
                table.setColumnWidth(index, width)


def enable_column_sort(table: QTableWidget, *, default_column: int | None = 0) -> None:
    """Sort by clicked headers, keeping earlier clicks as tie-breakers.

    Clicking Mod and then On orders by On, then by name within each group.
    Qt's own sorting stays off so edits never move single rows; every refresh
    re-applies the whole chain instead (see ``sorting_paused``).
    """
    # Turning Qt's sorting off hides the indicator, so do that first.
    table.setSortingEnabled(False)
    header = table.horizontalHeader()
    header.setSectionsClickable(True)
    header.setSortIndicatorShown(True)
    _SortChain(table, default_column)


class _SortChain(QObject):
    def __init__(self, table: QTableWidget, default_column: int | None) -> None:
        super().__init__(table)
        self._table = table
        self.keys: list[tuple[int, Qt.SortOrder]] = []
        if default_column is not None:
            self.keys.append((default_column, Qt.SortOrder.AscendingOrder))
        header = table.horizontalHeader()
        header.setSortIndicator(-1 if default_column is None else default_column, Qt.SortOrder.AscendingOrder)
        header.sortIndicatorChanged.connect(self._on_indicator_changed)

    def _on_indicator_changed(self, column: int, order: Qt.SortOrder) -> None:
        if column < 0:
            return
        self.keys = [(column, order)] + [key for key in self.keys if key[0] != column]
        self.apply()

    def set_keys(self, keys: list[tuple[int, Qt.SortOrder]]) -> None:
        self.keys = keys
        if not keys:
            return
        header = self._table.horizontalHeader()
        blocked = header.blockSignals(True)
        header.setSortIndicator(*self.keys[0])
        header.blockSignals(blocked)
        self.apply()

    def apply(self) -> None:
        # Stable sorts from the oldest key to the newest leave the newest as
        # the primary order and the older ones as tie-breakers.
        model = self._table.model()
        for column, order in reversed(self.keys):
            model.sort(column, order)


def sort_columns(table: QTableWidget) -> list[int]:
    """Columns the table is currently sorted by, primary first."""
    chain = table.findChild(_SortChain)
    return [column for column, _order in chain.keys] if chain else []


@contextmanager
def sorting_paused(table: QTableWidget) -> Iterator[None]:
    """Edit rows freely inside the block, then restore the table's sort order."""
    try:
        yield
    finally:
        chain = table.findChild(_SortChain)
        if chain is not None:
            chain.apply()


class ColumnLayout(QObject):
    """Lets the user move, hide and resize a table's columns, and saves that with its sort order.

    ``locked`` columns can still be moved and resized but never hidden.
    """

    changed = Signal()

    def __init__(
        self,
        table: QTableWidget,
        *,
        locked: set[int],
        previous_count: int | None = None,
        previous_counts: Iterable[int] = (),
        default_hidden: Collection[int] = (),
    ) -> None:
        super().__init__(table)
        self._table = table
        self._locked = set(locked)
        counts = list(previous_counts)
        if previous_count is not None and previous_count not in counts:
            counts.append(previous_count)
        self._previous_counts = tuple(counts)
        self._default_hidden = set(default_hidden) - self._locked
        self._default_widths = [table.columnWidth(column) for column in range(table.columnCount())]
        header = table.horizontalHeader()
        self._default_order = [header.logicalIndex(visual) for visual in range(header.count())]
        for column in self._default_hidden:
            table.setColumnHidden(column, True)
        header.setSectionsMovable(True)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._show_header_menu)
        header.sectionMoved.connect(self.changed)
        header.sectionResized.connect(self.changed)
        header.sortIndicatorChanged.connect(self.changed)

    def _show_header_menu(self, pos) -> None:
        menu = self.fill_menu(QMenu(self._table))
        menu.exec(self._table.horizontalHeader().mapToGlobal(pos))
        menu.deleteLater()

    def fill_menu(self, menu: QMenu) -> QMenu:
        header = self._table.horizontalHeader()
        for visual in range(header.count()):
            column = header.logicalIndex(visual)
            title = self._table.horizontalHeaderItem(column)
            if title is None or not title.text():
                continue
            action = menu.addAction(title.text())
            action.setCheckable(True)
            action.setChecked(not header.isSectionHidden(column))
            action.setEnabled(column not in self._locked)
            action.toggled.connect(lambda shown, value=column: self.set_column_shown(value, shown))
        menu.addSeparator()
        menu.addAction("Reset columns").triggered.connect(self.reset)
        return menu

    def set_column_shown(self, column: int, shown: bool) -> None:
        if column in self._locked:
            return
        self._table.setColumnHidden(column, not shown)
        self.changed.emit()

    def reset(self) -> None:
        """Restore the default column order, visibility and widths. Sorting is left alone."""
        header = self._table.horizontalHeader()
        for target_visual, column in enumerate(self._default_order):
            header.moveSection(header.visualIndex(column), target_visual)
        for column, width in enumerate(self._default_widths):
            if column in self._default_hidden:
                header.hideSection(column)
            else:
                header.showSection(column)
            header.resizeSection(column, width)
        self.changed.emit()

    def save_state(self) -> tuple[QByteArray, str]:
        chain = self._table.findChild(_SortChain)
        keys = chain.keys if chain else []
        sort = ",".join(f"{column}:{order.value}" for column, order in keys)
        return self._table.horizontalHeader().saveState(), sort

    def restore_state(self, header_state: QByteArray | None, sort: str | None) -> None:
        header = self._table.horizontalHeader()
        if isinstance(header_state, (QByteArray, bytes, bytearray)):
            # Qt can place appended columns at position -1 when restoring a shorter layout.
            # Expand the old layout first, resizing the split action column and its new neighbors.
            count = self._table.columnCount()
            for prev in self._previous_counts:
                if prev >= count:
                    continue
                legacy = QTableWidget(0, prev)
                old = legacy.horizontalHeader()
                if (old.restoreState(header_state) and old.count() == prev
                        and all(old.sectionPosition(i) >= 0 for i in range(old.count()))):
                    legacy.setColumnCount(count)
                    resize_from = prev - 1 if prev == 6 else prev
                    for column in range(resize_from, count):
                        if column >= prev and column in self._default_hidden:
                            old.resizeSection(column, self._default_widths[column])
                            old.hideSection(column)
                        elif not old.isSectionHidden(column):
                            old.resizeSection(column, self._default_widths[column])
                    for column in range(prev, count):
                        old.moveSection(old.visualIndex(column), header.visualIndex(column))
                    header_state = old.saveState()
                    break
            blocked = header.blockSignals(True)
            default = header.saveState()
            if (not header.restoreState(header_state) or header.count() != count
                    or any(header.sectionPosition(i) < 0 for i in range(count))):
                header.restoreState(default)
            header.setSectionsMovable(True)
            for column in self._locked:
                header.showSection(column)
            header.blockSignals(blocked)
        chain = self._table.findChild(_SortChain)
        if isinstance(sort, str) and sort and chain is not None:
            keys = self._parse_sort(sort)
            if keys:
                chain.set_keys(keys)

    def _parse_sort(self, sort: str) -> list[tuple[int, Qt.SortOrder]]:
        orders = {
            str(Qt.SortOrder.AscendingOrder.value): Qt.SortOrder.AscendingOrder,
            str(Qt.SortOrder.DescendingOrder.value): Qt.SortOrder.DescendingOrder,
        }
        count = self._table.columnCount()
        keys: list[tuple[int, Qt.SortOrder]] = []
        seen: set[int] = set()
        for part in sort.split(","):
            try:
                column_text, order_text = part.split(":")
                column = int(column_text)
            except ValueError:
                continue
            order = orders.get(order_text)
            if order is not None and 0 <= column < count and column not in seen:
                keys.append((column, order))
                seen.add(column)
        return keys
