from __future__ import annotations

import pytest
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QMainWindow, QSplitter, QWidget

from sailwind_mod_sync.readme import ReadmePage, layout_html, prepare_html
from sailwind_mod_sync.ui.readme_panel import TOKEN_MESSAGE, ReadmePanel


@pytest.fixture(autouse=True)
def wide_screen(monkeypatch):
    """The offscreen screen is narrow; most tests check the panel beside the tabs, as on a desktop."""
    from sailwind_mod_sync.ui.main_window import MainWindow

    monkeypatch.setattr(MainWindow, "_readme_fits", lambda self: True)


def _narrow_screen(monkeypatch):
    from sailwind_mod_sync.ui.main_window import MainWindow

    monkeypatch.setattr(MainWindow, "_readme_fits", lambda self: False)


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_relative_images_and_links_point_at_the_repository() -> None:
    page = prepare_html(
        '<p><a href="docs/guide.md"><img src="images/a.png" width="32%" alt="A"></a>'
        '<a href="#install">Install</a><a href="https://example.com/x">x</a>'
        '<img src="https://example.com/b.png?x=1&amp;y=2" width="50" alt="B">'
        '<img src="./c.png" alt="C"></p>',
        "owner/mod",
    )
    assert [ref.url for ref in page.images] == [
        "https://raw.githubusercontent.com/owner/mod/HEAD/images/a.png",
        "https://example.com/b.png?x=1&y=2",
        "https://raw.githubusercontent.com/owner/mod/HEAD/c.png",
    ]
    assert 'href="https://github.com/owner/mod/blob/HEAD/docs/guide.md"' in page.html
    assert 'href="#install"' in page.html
    assert 'href="https://example.com/x"' in page.html


def test_images_are_sized_to_the_panel() -> None:
    _app()
    page = prepare_html(
        '<img src="wide.png" alt="Wide"><img src="gallery.png" width="32%" alt="G">'
        '<img src="icon.png" width="40" alt="I"><img src="gone.png" alt="Gone">',
        "o/r",
    )
    base = "https://raw.githubusercontent.com/o/r/HEAD/"
    page.loaded = {
        base + "wide.png": QImage(2000, 1000, QImage.Format.Format_RGB32),
        base + "gallery.png": QImage(800, 400, QImage.Format.Format_RGB32),
        base + "icon.png": QImage(400, 400, QImage.Format.Format_RGB32),
    }
    html = layout_html(page, 500)
    assert 'width="500" height="250"' in html
    assert 'width="160" height="80"' in html
    assert 'width="40" height="40"' in html
    assert "[Gone]" in html


def _panel(token: str = "t", pages: dict[str, ReadmePage] | None = None):
    _app()
    calls: list[str] = []

    def fetch(repo: str) -> ReadmePage:
        calls.append(repo)
        return (pages or {}).get(repo, ReadmePage(html=f"<p>README of {repo}</p>"))

    tokens = [token]
    panel = ReadmePanel(fetch, lambda: tokens[0])
    return panel, calls, tokens


def test_without_a_token_nothing_is_fetched(pump_until) -> None:
    app = _app()
    panel, calls, tokens = _panel(token="")
    panel.show_mod("Mod", "https://github.com/o/mod")
    panel._load()
    assert calls == []
    assert not panel.token_row.isHidden()
    assert panel.browser.toPlainText() == TOKEN_MESSAGE

    tokens[0] = "ghp_test"
    panel.refresh()
    panel._load()
    assert pump_until(app, lambda: "README of" in panel.browser.toPlainText())
    assert calls == ["https://github.com/o/mod"]
    assert panel.token_row.isHidden()


def test_a_late_readme_does_not_replace_the_selected_one(pump_until) -> None:
    app = _app()
    panel, calls, _ = _panel()
    panel.show_mod("B", "https://github.com/o/b")
    panel._load()
    assert pump_until(app, lambda: "README of https://github.com/o/b" in panel.browser.toPlainText())
    panel._loaded("https://github.com/o/a", ReadmePage(html="<p>README of A</p>"))
    assert "README of https://github.com/o/b" in panel.browser.toPlainText()

    # Coming back to A uses the copy that arrived late, without fetching again.
    panel.show_mod("A", "https://github.com/o/a")
    panel._load()
    assert panel.browser.toPlainText() == "README of A"
    assert calls == ["https://github.com/o/b"]


def test_mod_without_repository_and_fetch_failure_show_messages() -> None:
    _app()
    panel, calls, _ = _panel()
    panel.show_mod("Local mod", "")
    panel._load()
    assert "no repository" in panel.browser.toPlainText()
    panel.show_mod("Broken", "https://github.com/o/broken")
    panel._failed("https://github.com/o/broken", "HTTP 404")
    assert "Could not load the README." in panel.browser.toPlainText()
    assert calls == []


def test_selecting_a_catalog_mod_shows_its_readme_and_hiding_is_remembered(window, monkeypatch) -> None:
    app, win = window
    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(win.readme_panel, "show_mod", lambda name, repo: shown.append((name, repo)))
    win.tabs.setCurrentWidget(win.catalog_view)
    win.catalog_view.table.setCurrentCell(0, 0)
    assert shown[-1] == ("Test", "https://github.com/example/test")

    assert win.readme_toggle.isChecked()
    win.readme_toggle.setChecked(False)
    assert win.readme_panel.isHidden()
    assert win.manager.config.show_readme is False


def _reopen(win):
    from sailwind_mod_sync.ui.main_window import MainWindow

    fresh = MainWindow(win.manager)
    fresh.resize(1200, 760)
    fresh.show()
    QApplication.processEvents()
    return fresh


def test_layout_saved_before_the_panel_still_shows_it(window) -> None:
    from sailwind_mod_sync.ui.window_state import save_window_state

    app, win = window
    old_window = QMainWindow()
    old_splitter = QSplitter()
    old_splitter.addWidget(QWidget())
    old_splitter.addWidget(QWidget())
    old_splitter.setSizes([280, 920])
    old_window.setCentralWidget(old_splitter)
    save_window_state(old_window, old_splitter, paths=win.manager.paths)

    fresh = _reopen(win)
    try:
        left, middle, panel = fresh.splitter.sizes()
        assert panel > 200
        assert middle > 300
    finally:
        fresh._downloads._allow_close = True
        fresh.close()
        fresh.deleteLater()


def test_panel_button_stays_put_when_the_panel_opens(window) -> None:
    app, win = window
    win.resize(1200, 760)
    win.show()
    win.readme_toggle.setChecked(False)
    app.processEvents()
    def from_right_edge():
        # Opening the panel can widen a window narrower than the panel needs, so the button
        # is pinned to the window's right edge rather than to a fixed x.
        corner = win.readme_toggle.mapTo(win, win.readme_toggle.rect().topLeft())
        return win.width() - corner.x(), corner.y()

    closed = from_right_edge()
    closed_x = win.readme_toggle.mapTo(win, win.readme_toggle.rect().topLeft()).x()
    tabs_right = win.tabs.tabBar().mapTo(win, win.tabs.tabBar().rect().topRight()).x()

    win.readme_toggle.setChecked(True)
    app.processEvents()
    assert from_right_edge() == closed
    assert win.readme_toggle.isVisible()
    assert tabs_right < closed_x


def test_imported_mod_shows_its_readme_and_refills_keep_the_selected_mod(window, monkeypatch) -> None:
    from sailwind_mod_sync.models import PinnedMod

    app, win = window
    pack_id = win.current_pack_id()

    def pin(name: str) -> PinnedMod:
        mod = PinnedMod(guid=f"com.example.{name}", version="1.0.0", repo=f"https://github.com/example/{name}")
        win.manager.packs.upsert_mod(pack_id, mod)
        return mod

    def selected_repo() -> str:
        return (win.pack_view.selected_mod() or ("", ""))[1]

    pin("alpha")
    pin("charlie")
    win.tabs.setCurrentWidget(win.pack_view)
    win._reload_views()
    win.pack_view.table.sortItems(1)
    table = win.pack_view.table
    table.setCurrentCell(next(row for row in range(table.rowCount()) if table.item(row, 2).text().endswith("charlie")), 1)
    assert selected_repo().endswith("charlie")
    shown: list[str] = []
    monkeypatch.setattr(win.readme_panel, "show_mod", lambda name, repo: shown.append(repo))
    monkeypatch.setattr(win, "_offer_catalog_association", lambda *args, **kwargs: None)

    before = win._pinned_versions(pack_id)
    bravo = pin("bravo")
    win._local_mods_imported([bravo], before)
    from PySide6.QtTest import QTest
    for _ in range(500):
        if not win._busy:
            break
        QTest.qWait(10)
    assert not win._busy
    app.processEvents()
    assert selected_repo() == bravo.repo
    assert shown[-1] == bravo.repo

    # A mod sorted in above the selection moves its row, but the selection stays on the same mod.
    pin("able")
    win._reload_views()
    assert selected_repo() == bravo.repo
    assert shown[-1] == bravo.repo


def test_panel_hidden_last_time_comes_back_with_width(window) -> None:
    app, win = window
    win.resize(1200, 760)
    win.show()
    app.processEvents()
    win.readme_toggle.setChecked(False)
    win.close()

    fresh = _reopen(win)
    try:
        assert fresh.readme_panel.isHidden()
        fresh.readme_toggle.setChecked(True)
        app.processEvents()
        left, middle, panel = fresh.splitter.sizes()
        assert panel > 200
        assert middle > 300
    finally:
        fresh._downloads._allow_close = True
        fresh.close()
        fresh.deleteLater()


def _two_mod_catalog(win):
    from sailwind_mod_sync.models import CatalogEntry

    entries = [
        CatalogEntry(name=name, repo=f"https://github.com/o/{slug}", guids=[f"o.{slug}"], primary_guid=f"o.{slug}",
                     latest_raw="1.0.0", latest_version="1.0.0", available=True)
        for name, slug in (("Alpha", "alpha"), ("Beta", "beta"))
    ]
    win.catalog_view.set_data(entries, None)


def test_filtering_the_catalog_follows_the_mod_now_in_the_selected_row(window, monkeypatch) -> None:
    app, win = window
    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(win.readme_panel, "show_mod", lambda name, repo: shown.append((name, repo)))
    win.tabs.setCurrentWidget(win.catalog_view)
    _two_mod_catalog(win)
    win.catalog_view.table.setCurrentCell(0, 0)
    assert shown[-1] == ("Alpha", "https://github.com/o/alpha")

    win.catalog_view._filter.setText("Beta")
    assert shown[-1] == ("Beta", "https://github.com/o/beta")


def test_hidden_panel_does_not_follow_selection(window, monkeypatch) -> None:
    app, win = window
    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(win.readme_panel, "show_mod", lambda name, repo: shown.append((name, repo)))
    win.tabs.setCurrentWidget(win.catalog_view)
    _two_mod_catalog(win)
    win.readme_toggle.setChecked(False)
    shown.clear()
    win.catalog_view.table.setCurrentCell(1, 0)
    assert shown == []
    win.readme_toggle.setChecked(True)
    assert shown[-1] == ("Beta", "https://github.com/o/beta")


def test_repository_without_readme_says_so(monkeypatch) -> None:
    from sailwind_mod_sync.http_util import HttpError
    from sailwind_mod_sync.readme import fetch_readme_page

    class _Http:
        def get_bytes(self, url, extra_headers=None):
            raise HttpError("HTTP 404", status_code=404)

    assert fetch_readme_page(_Http(), "https://github.com/o/empty") is None
    _app()
    panel, _, _ = _panel()
    panel.show_mod("Empty", "https://github.com/o/empty")
    panel._loaded("https://github.com/o/empty", None)
    assert panel.browser.toPlainText() == "This repository has no README."


def test_page_with_a_failed_image_is_fetched_again(pump_until) -> None:
    app = _app()
    partial = prepare_html('<p>Hi</p><img src="a.png" alt="A">', "o/r")
    partial.failed = ["https://raw.githubusercontent.com/o/r/HEAD/a.png"]
    panel, calls, _ = _panel(pages={"https://github.com/o/r": partial})
    panel.show_mod("R", "https://github.com/o/r")
    panel._load()
    assert pump_until(app, lambda: "[A]" in panel.browser.toPlainText())
    panel.show_mod("", "")
    panel.show_mod("R", "https://github.com/o/r")
    panel._load()
    assert pump_until(app, lambda: len(calls) == 2)


def _png_bytes() -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice

    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    QImage(40, 20, QImage.Format.Format_RGB32).save(buffer, "PNG")
    return bytes(data)


class _ReadmeHttp:
    """Serves a README with a picture, an image Qt can't decode and, optionally, one that won't download."""

    def __init__(self, *, broken: bool = False) -> None:
        self.broken = broken

    def get_bytes(self, url: str, extra_headers=None) -> bytes:
        from sailwind_mod_sync.http_util import HttpError

        if url.startswith("https://api.github.com/"):
            extra = '<img src="gone.png" alt="Gone">' if self.broken else ""
            return ('<p>Hi</p><img src="pic.png" alt="Pic"><img src="badge.xyz" alt="Badge">' + extra).encode()
        if url.endswith("pic.png"):
            return _png_bytes()
        if url.endswith("badge.xyz"):
            return b"not an image any Qt plugin can read"
        raise HttpError("HTTP 503", status_code=503)


def test_image_that_cannot_be_shown_keeps_the_page_cached() -> None:
    from sailwind_mod_sync.readme import fetch_readme_page

    _app()
    page = fetch_readme_page(_ReadmeHttp(), "https://github.com/o/r")
    assert page.complete
    html = layout_html(page, 500)
    assert 'src="readme-img:0"' in html
    assert "[Badge]" in html

    broken = fetch_readme_page(_ReadmeHttp(broken=True), "https://github.com/o/r")
    assert not broken.complete
    assert "[Gone]" in layout_html(broken, 500)


def test_readme_can_expand_over_the_tabs_and_collapse_back(window) -> None:
    app, win = window
    win.show()
    win.readme_toggle.setChecked(True)
    app.processEvents()
    assert win.tabs.isVisible()

    win.readme_panel.expand_button.setChecked(True)
    app.processEvents()
    assert not win.tabs.isVisible()
    assert win.readme_panel.isVisible()
    assert win.readme_panel.expand_button.text() == "Collapse"

    win.readme_panel.expand_button.setChecked(False)
    app.processEvents()
    assert win.tabs.isVisible()
    assert win.readme_panel.isVisible()


def test_closing_an_expanded_readme_brings_the_tabs_back(window) -> None:
    app, win = window
    win.show()
    win.readme_toggle.setChecked(True)
    win.readme_panel.expand_button.setChecked(True)
    app.processEvents()

    win.readme_toggle.setChecked(False)
    app.processEvents()
    assert win.tabs.isVisible()
    assert not win.readme_panel.expand_button.isChecked()


def test_on_a_narrow_screen_the_readme_opens_expanded(window, monkeypatch) -> None:
    app, win = window
    win.show()
    win.readme_toggle.setChecked(False)
    app.processEvents()
    width = win.width()
    _narrow_screen(monkeypatch)

    win.readme_toggle.setChecked(True)
    app.processEvents()
    assert win.readme_panel.isVisible()
    assert not win.tabs.isVisible()
    assert win.readme_panel.expand_button.isChecked()
    assert win.width() <= width, "opening the README widened the window"


def test_on_a_narrow_screen_collapsing_closes_the_readme(window, monkeypatch) -> None:
    app, win = window
    win.show()
    win.readme_toggle.setChecked(False)
    app.processEvents()
    _narrow_screen(monkeypatch)
    win.readme_toggle.setChecked(True)
    app.processEvents()

    win.readme_panel.expand_button.setChecked(False)
    app.processEvents()
    assert win.tabs.isVisible()
    assert win.readme_panel.isHidden()
    assert not win.readme_toggle.isChecked()
    assert win.manager.config.show_readme is False


def test_on_a_narrow_screen_the_app_starts_on_the_tabs(window, monkeypatch) -> None:
    app, win = window
    win.manager.config.show_readme = True
    _narrow_screen(monkeypatch)
    fresh = _reopen(win)
    try:
        assert fresh.tabs.isVisible()
        assert fresh.readme_panel.isHidden()
        assert win.manager.config.show_readme is True, "a narrow screen should not forget the choice"
    finally:
        fresh._downloads._allow_close = True
        fresh.close()
        fresh.deleteLater()
