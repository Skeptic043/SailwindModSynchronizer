from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from sailwind_mod_sync.packs.config_files import Setting

_ROLE = Qt.ItemDataRole.UserRole


@dataclass
class CopyTarget:
    pack_id: str
    name: str
    differing: set[tuple[str, str, str]]
    without_mod: set[str]


class CopySettingsDialog(QDialog):
    """Choose which settings to copy and the packs that get them."""

    def __init__(
        self, source: str, settings: list[Setting], names: dict[str, str], targets: list[CopyTarget],
        parent: QWidget | None = None, *, checked: bool = True,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Copy settings")
        self.resize(820, 720)
        self._targets = targets
        self._items: list[tuple[QTreeWidgetItem, Setting]] = []

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Setting", "Value"])
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setStretchLastSection(False)
        self.tree.setColumnWidth(1, 240)
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        groups: dict[str, QTreeWidgetItem] = {}
        for setting in settings:
            group = groups.get(setting.file)
            if group is None:
                group = groups[setting.file] = QTreeWidgetItem([names.get(setting.file, setting.file)])
                group.setFlags(group.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate)
                self.tree.addTopLevelItem(group)
            item = QTreeWidgetItem([f"{setting.section}  ›  {setting.name}", setting.value])
            item.setToolTip(0, item.text(0))
            item.setToolTip(1, setting.value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, state)
            group.addChild(item)
            self._items.append((item, setting))
        if len(groups) == 1:
            self.tree.expandAll()

        self.packs = QTreeWidget()
        self.packs.setRootIsDecorated(False)
        self.packs.setHeaderLabels(["Pack", "Changes"])
        self.packs.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.packs.header().setStretchLastSection(False)
        self.packs.setColumnWidth(1, 240)
        for target in targets:
            item = QTreeWidgetItem([target.name, ""])
            item.setToolTip(0, target.name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked)
            item.setData(0, _ROLE, target.pack_id)
            self.packs.addTopLevelItem(item)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.copy_button = self.buttons.addButton("Copy", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        parts = QSplitter(Qt.Orientation.Vertical)
        parts.setChildrenCollapsible(False)
        for text, view in ((f"Settings from {source}", self.tree), ("Copy to", self.packs)):
            part = QWidget()
            part_layout = QVBoxLayout(part)
            part_layout.setContentsMargins(0, 0, 0, 0)
            part_layout.addWidget(QLabel(text))
            part_layout.addWidget(view)
            parts.addWidget(part)
        parts.setSizes([420, 220])
        layout = QVBoxLayout(self)
        layout.addWidget(parts, 1)
        layout.addWidget(self.buttons)

        self.tree.itemChanged.connect(self._update)
        self.packs.itemChanged.connect(self._update)
        self._update()

    def settings(self) -> list[Setting]:
        return [setting for item, setting in self._items if item.checkState(0) == Qt.CheckState.Checked]

    def pack_ids(self) -> list[str]:
        items = [self.packs.topLevelItem(row) for row in range(self.packs.topLevelItemCount())]
        return [item.data(0, _ROLE) for item in items if item.checkState(0) == Qt.CheckState.Checked]

    def _update(self, *_args) -> None:
        chosen = self.settings()
        useful = False
        self.packs.blockSignals(True)
        for row, target in enumerate(self._targets):
            changes = sum((setting.file, *setting.key) in target.differing for setting in chosen)
            missing = {setting.file for setting in chosen} & target.without_mod
            notes = []
            if changes:
                notes.append(f"{changes} to change")
            elif chosen and not missing:
                notes.append("Already the same")
            if missing:
                notes.append("Mod not in this pack" if len(missing) == 1 else f"{len(missing)} mods not in this pack")
            item = self.packs.topLevelItem(row)
            useful = useful or bool(changes) and item.checkState(0) == Qt.CheckState.Checked
            item.setText(1, ", ".join(notes))
        self.packs.blockSignals(False)
        self.copy_button.setEnabled(useful)
        self.copy_button.setToolTip("" if useful else "Choose settings and a pack where they would change something")
