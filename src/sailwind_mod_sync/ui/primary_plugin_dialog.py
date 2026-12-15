from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from sailwind_mod_sync.game.scan_plugins import DiscoveredPlugin


class PrimaryPluginDialog(QDialog):
    """Ask which plugin should represent an archive or DLL that declares several plugins."""

    def __init__(
        self,
        package_name: str,
        candidates: tuple[DiscoveredPlugin, ...],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Choose primary plugin")
        intro = QLabel(
            f"{package_name} contains more than one plugin. All files in the package will be kept. "
            "Which plugin should represent this mod?"
        )
        intro.setWordWrap(True)

        self.list_widget = QListWidget()
        for candidate in candidates:
            version = f", {candidate.version}" if candidate.version and candidate.version != "0.0.0" else ""
            item = QListWidgetItem(f"{candidate.name}  ({candidate.guid}{version})")
            item.setData(Qt.ItemDataRole.UserRole, candidate.guid)
            self.list_widget.addItem(item)
        if self.list_widget.count():
            self.list_widget.setCurrentRow(0)
        self.list_widget.itemDoubleClicked.connect(lambda _item: self.accept())

        buttons = QDialogButtonBox()
        import_btn = buttons.addButton("Import", QDialogButtonBox.ButtonRole.AcceptRole)
        import_btn.setDefault(True)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.list_widget, 1)
        layout.addWidget(buttons)
        self.resize(520, 300)

    def selected_guid(self) -> str | None:
        item = self.list_widget.currentItem()
        if item is None:
            return None
        return str(item.data(Qt.ItemDataRole.UserRole) or "") or None


def ask_primary_plugin(
    package_name: str,
    candidates: tuple[DiscoveredPlugin, ...],
    parent: QWidget | None = None,
) -> str | None:
    """Show the dialog and return the chosen plugin GUID, or None when cancelled."""
    dialog = PrimaryPluginDialog(package_name, candidates, parent)
    if not dialog.exec():
        return None
    return dialog.selected_guid()
