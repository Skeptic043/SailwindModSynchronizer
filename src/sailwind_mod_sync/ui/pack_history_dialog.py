from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from sailwind_mod_sync.packs.history import (
    PackHistoryEntry,
    format_history_action_label,
    format_history_timestamp,
    format_history_version,
)
from sailwind_mod_sync.ui.appearance import apply_view_contrast, refresh_table_row_heights
from sailwind_mod_sync.ui.tables import (
    enable_column_sort,
    sortable_item,
    sorting_paused,
    version_sort_key,
)


class PackHistoryDialog(QDialog):
    def __init__(
        self,
        pack_name: str,
        entries: list[PackHistoryEntry],
        *,
        mod_name: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._single_mod = bool(mod_name)
        self._entries = list(entries)
        self.setWindowTitle(
            f"{mod_name} — History ({pack_name})" if self._single_mod else f"{pack_name} — Pack event history"
        )
        self.resize(700, 460) if self._single_mod else self.resize(860, 500)

        layout = QVBoxLayout(self)

        self._filter = QLineEdit()
        self._filter.setPlaceholderText("Filter history…")
        self._filter.setClearButtonEnabled(True)
        self._filter.textChanged.connect(self._apply_filter)
        if not self._single_mod:
            layout.addWidget(self._filter)

        self._empty_text = (
            f"No history recorded for {mod_name} in {pack_name} yet."
            if self._single_mod
            else f"No history recorded for {pack_name} yet."
        )
        self.empty_label = QLabel(self._empty_text)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty_label)

        columns = ["When", "Action", "Version"] if self._single_mod else ["When", "Mod", "Action", "Version"]
        self.table = QTableWidget(0, len(columns))
        self.table.setHorizontalHeaderLabels(columns)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        metrics = self.table.fontMetrics()
        when_width = max(165, metrics.horizontalAdvance("2026/12/31, 23:59") + 36)
        action_width = max(130, metrics.horizontalAdvance("Changed version") + 32)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(0, when_width)
        if self._single_mod:
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(1, action_width)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        else:
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(1, 240)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(2, action_width)
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        enable_column_sort(self.table, default_column=0)
        header.setSortIndicator(0, Qt.SortOrder.DescendingOrder)
        apply_view_contrast(self.table)
        refresh_table_row_heights(self.table)
        layout.addWidget(self.table, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)

        self._apply_filter()

    def _apply_filter(self) -> None:
        query = self._filter.text().strip().lower()
        total = len(self._entries)
        rows: list[tuple[int, PackHistoryEntry, str, str, str, str]] = []
        for idx, entry in enumerate(self._entries):
            when = format_history_timestamp(entry.timestamp)
            mod_label = entry.mod_name or entry.guid
            action = format_history_action_label(entry)
            if entry.required_by:
                action += f" (required by {entry.required_by})"
            version = format_history_version(entry)
            if query:
                haystack = f"{when} {mod_label} {entry.guid} {action} {version}".lower()
                if query not in haystack:
                    continue
            # Preserve newest-first tie-breaking when two events share a timestamp.
            rows.append((total - idx, entry, when, mod_label, action, version))

        has_rows = bool(rows)
        self.empty_label.setText("No history matches the filter." if self._entries else self._empty_text)
        self.empty_label.setVisible(not has_rows)
        self.table.setVisible(has_rows)
        with sorting_paused(self.table):
            self.table.setRowCount(len(rows))
            for row, (order_rank, entry, when, mod_label, action, version) in enumerate(rows):
                when_item = sortable_item(when, (entry.timestamp, order_rank))
                action_item = sortable_item(action)
                version_item = sortable_item(
                    version,
                    version_sort_key(entry.to_version or entry.from_version),
                )
                self.table.setItem(row, 0, when_item)
                if self._single_mod:
                    self.table.setItem(row, 1, action_item)
                    self.table.setItem(row, 2, version_item)
                else:
                    mod_item = sortable_item(mod_label)
                    mod_item.setToolTip(entry.guid)
                    self.table.setItem(row, 1, mod_item)
                    self.table.setItem(row, 2, action_item)
                    self.table.setItem(row, 3, version_item)
