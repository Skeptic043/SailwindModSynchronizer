from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from sailwind_mod_sync.config import AppConfig, load_config, save_config
from sailwind_mod_sync.ui.tray import GAME_EXIT_MISSES, GameExitWatcher


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_watcher_waits_for_the_game_process_to_be_gone() -> None:
    _app()
    running = [True]
    exits: list[bool] = []
    watcher = GameExitWatcher(is_running=lambda: running[0], interval_ms=10_000)
    watcher.exited.connect(lambda: exits.append(True))
    watcher.start()

    # A minimized game still has its process, so it never counts as closed.
    for _ in range(5):
        watcher._tick()
    assert exits == []

    running[0] = False
    for _ in range(GAME_EXIT_MISSES - 1):
        watcher._tick()
    assert exits == []
    watcher._tick()
    assert exits == [True]
    assert not watcher.is_active()


def test_watcher_forgives_a_single_missed_poll() -> None:
    _app()
    states = iter([False, True] + [False] * GAME_EXIT_MISSES)
    exits: list[bool] = []
    watcher = GameExitWatcher(is_running=lambda: next(states), interval_ms=10_000)
    watcher.exited.connect(lambda: exits.append(True))
    watcher.start()
    watcher._tick()
    watcher._tick()
    assert exits == []
    for _ in range(GAME_EXIT_MISSES):
        watcher._tick()
    assert exits == [True]


def test_use_tray_round_trips(paths) -> None:
    save_config(paths, AppConfig(use_tray=True))
    assert load_config(paths).use_tray is True
    save_config(paths, AppConfig())
    assert load_config(paths).use_tray is False


def _tray_window(window, monkeypatch, *, enabled: bool = True):
    app, win = window
    monkeypatch.setattr("sailwind_mod_sync.ui.main_window.tray_available", lambda: True)
    win.manager.config.use_tray = enabled
    win._apply_tray_setting()
    win.show()
    app.processEvents()
    return app, win


def _turn_tray_off(win) -> None:
    win.manager.config.use_tray = False
    win._apply_tray_setting()


def test_close_hides_to_tray_and_keeps_running(window, monkeypatch) -> None:
    app, win = _tray_window(window, monkeypatch)
    saved: list[bool] = []
    monkeypatch.setattr("sailwind_mod_sync.ui.main_window.save_window_state", lambda *a, **k: saved.append(True))
    try:
        assert win.close() is False
        assert not win.isVisible()
        assert saved == []
        assert QApplication.quitOnLastWindowClosed() is False
    finally:
        _turn_tray_off(win)
    assert QApplication.quitOnLastWindowClosed() is True


def test_tray_quit_closes_for_real_once(window, monkeypatch) -> None:
    app, win = _tray_window(window, monkeypatch)
    saved: list[bool] = []
    quits: list[bool] = []
    monkeypatch.setattr("sailwind_mod_sync.ui.main_window.save_window_state", lambda *a, **k: saved.append(True))
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: quits.append(True)))
    try:
        win._quit_from_tray()
        assert saved == [True]
        assert quits == [True]
        assert not win.isVisible()
    finally:
        win._quitting = False
        _turn_tray_off(win)


def test_without_tray_close_quits_as_before(window, monkeypatch) -> None:
    app, win = _tray_window(window, monkeypatch, enabled=False)
    assert win._tray is None
    assert win.close() is True


def test_game_opening_hides_window_until_the_game_closes(window, monkeypatch) -> None:
    app, win = _tray_window(window, monkeypatch)
    try:
        splash = SimpleNamespace(_preview=False, game_opened=True)
        win._launch_splash = splash
        win._launch_splash_closed(splash)
        assert not win.isVisible()
        assert win._game_watcher.is_active()

        win._game_watcher.exited.emit()
        assert win.isVisible()
    finally:
        win._game_watcher.stop()
        _turn_tray_off(win)


def test_hidden_splash_before_the_game_opens_keeps_window(window, monkeypatch) -> None:
    app, win = _tray_window(window, monkeypatch)
    try:
        splash = SimpleNamespace(_preview=False, game_opened=False)
        win._launch_splash = splash
        win._launch_splash_closed(splash)
        assert win.isVisible()
        assert not win._game_watcher.is_active()
    finally:
        _turn_tray_off(win)
