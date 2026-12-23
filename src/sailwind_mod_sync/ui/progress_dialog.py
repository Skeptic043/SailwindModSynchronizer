from __future__ import annotations

import threading
from collections.abc import Callable

from PySide6.QtCore import QEventLoop, QObject, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QVBoxLayout, QWidget


class BusyDialog(QDialog):
    """Visible in-progress window that cannot be dismissed while work is running."""

    def __init__(
        self, parent: QWidget | None, title: str, message: str,
        hint: str = "Keep this window open. The first GitHub download can take a minute.",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(460)
        self._allow_close = False

        self._label = QLabel(message)
        self._label.setWordWrap(True)
        self._label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._label.setMinimumHeight(40)

        self._bar = QProgressBar()
        self._bar.setRange(0, 0)
        self._bar.setTextVisible(False)
        self._bar.setMinimumHeight(18)

        self._hint = QLabel(hint)
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet("color: palette(mid);")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(self._label)
        layout.addWidget(self._bar)
        layout.addWidget(self._hint)
        self.adjustSize()

    def set_message(self, text: str) -> None:
        self._label.setText(text)

    def allow_close(self) -> None:
        self._allow_close = True

    def closeEvent(self, event) -> None:
        if self._allow_close:
            event.accept()
        else:
            event.ignore()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self._allow_close and event.key() == Qt.Key.Key_Escape:
            event.ignore()
            return
        super().keyPressEvent(event)


class _Done(QObject):
    signal = Signal()


def wait_for(parent: QWidget | None, title: str, message: str, work: Callable[[], object]) -> object:
    """Run ``work`` off the GUI thread behind a busy window, then return its result or raise its error."""
    outcome: dict[str, object] = {}
    done = _Done()
    loop = QEventLoop()
    done.signal.connect(loop.quit, Qt.ConnectionType.QueuedConnection)

    def body() -> None:
        try:
            outcome["result"] = work()
        except Exception as exc:
            outcome["error"] = exc
        done.signal.emit()

    dialog = BusyDialog(parent, title, message, hint="This can take a minute if CrossOver isn't running yet.")
    dialog.show()
    threading.Thread(target=body, name="sailwind-mod-sync-wait", daemon=True).start()
    loop.exec()
    dialog.allow_close()
    dialog.close()
    dialog.deleteLater()
    if "error" in outcome:
        raise outcome["error"]
    return outcome["result"]
