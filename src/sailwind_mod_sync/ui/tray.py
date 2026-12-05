from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QSystemTrayIcon

from sailwind_mod_sync.game.wait_window import game_process_running

GAME_EXIT_POLL_MS = 2000
# Consecutive polls without the game before it counts as closed.
GAME_EXIT_MISSES = 2


def tray_available() -> bool:
    return QSystemTrayIcon.isSystemTrayAvailable()


class GameExitWatcher(QObject):
    """Emits ``exited`` once Sailwind's process has been gone for a few polls."""

    exited = Signal()

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        is_running: Callable[[], bool] = game_process_running,
        interval_ms: int = GAME_EXIT_POLL_MS,
    ) -> None:
        super().__init__(parent)
        self._is_running = is_running
        self._misses = 0
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        self._misses = 0
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def is_active(self) -> bool:
        return self._timer.isActive()

    def _tick(self) -> None:
        if self._is_running():
            self._misses = 0
            return
        self._misses += 1
        if self._misses >= GAME_EXIT_MISSES:
            self._timer.stop()
            self.exited.emit()
