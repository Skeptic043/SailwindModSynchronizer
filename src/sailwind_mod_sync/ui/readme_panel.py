from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QPoint, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QFontMetrics, QIcon, QPainter, QPalette, QPen, QPixmap, QTextDocument
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpacerItem,
    QStyle,
    QStyleOptionToolButton,
    QTabWidget,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from sailwind_mod_sync.constants import GITHUB_NEW_TOKEN_URL
from sailwind_mod_sync.readme import ReadmePage, image_resource, layout_html
from sailwind_mod_sync.ui.links import open_web_url
from sailwind_mod_sync.ui.workers import TaskBridge, run_background

SELECT_DELAY_MS = 300
RESIZE_DELAY_MS = 150
# Room left beside the text for the document margin and the vertical scroll bar.
IMAGE_SIDE_ROOM = 40
PANEL_BUTTON_SIZE = 23
PANEL_ICON_SIZE = 16
# Gap between the panel button and the window's right edge.
CORNER_MARGIN = 6

TOKEN_MESSAGE = (
    "README previews use GitHub's API, which allows only 60 requests an hour without a token. "
    "Add a GitHub token in Settings to see READMEs here."
)


def panel_toggle_button() -> QToolButton:
    """Small square button, drawn as a window with a right-hand side panel, that shows or hides the panel."""
    button = QToolButton()
    button.setCheckable(True)
    button.setToolTip("Show/hide panel")
    button.setAccessibleName("Show/hide panel")
    button.setIconSize(QSize(PANEL_ICON_SIZE, PANEL_ICON_SIZE))
    button.setFixedSize(QSize(PANEL_BUTTON_SIZE, PANEL_BUTTON_SIZE))
    button.setIcon(_side_panel_icon(button.palette().color(QPalette.ColorRole.ButtonText)))
    return button


def pin_panel_button(button: QToolButton, host: QWidget, tabs: QTabWidget) -> None:
    """Keep the button at the window's right edge, level with the tabs, whether or not the panel is open."""
    # The tab bar keeps the button's corner clear when the panel is hidden and the tabs reach the edge.
    room = QWidget()
    room.setFixedSize(PANEL_BUTTON_SIZE + CORNER_MARGIN, 1)
    tabs.setCornerWidget(room, Qt.Corner.TopRightCorner)
    button.setParent(host)
    _CornerPin(button, host, tabs.tabBar(), room)


def _tool_button_height(button: QToolButton) -> int:
    app = QApplication.instance()
    font = app.font() if isinstance(app, QApplication) else button.font()
    metrics = QFontMetrics(font)
    opt = QStyleOptionToolButton()
    opt.initFrom(button)
    opt.fontMetrics = metrics
    opt.text = button.text() or "Expand"
    return button.style().sizeFromContents(
        QStyle.ContentsType.CT_ToolButton, opt, metrics.size(0, opt.text), button
    ).height()


def scale_panel_button(button: QToolButton, scale: int, *, match_height: int | None = None) -> None:
    """Scale the pinned README toggle button and its tab-bar corner spacer."""
    factor = max(1.0, scale / 100.0)
    if match_height is not None and match_height > 0:
        size = max(PANEL_BUTTON_SIZE, match_height)
    else:
        size = int(round(PANEL_BUTTON_SIZE * factor))
    icon_size = max(12, int(round(size * (PANEL_ICON_SIZE / PANEL_BUTTON_SIZE))))
    button.setFixedSize(size, size)
    button.setIconSize(QSize(icon_size, icon_size))
    pin = button.findChild(_CornerPin)
    if pin is not None:
        pin.set_button_size(size)


class _CornerPin(QObject):
    def __init__(self, button: QToolButton, host: QWidget, tab_bar: QWidget, room: QWidget) -> None:
        super().__init__(button)
        self._button = button
        self._host = host
        self._tab_bar = tab_bar
        self._room = room
        host.installEventFilter(self)
        tab_bar.installEventFilter(self)

    def set_button_size(self, size: int) -> None:
        self._room.setFixedSize(size + CORNER_MARGIN, 1)
        self._place()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show):
            self._place()
        return False

    def _place(self) -> None:
        button = self._button
        bar_top = self._tab_bar.mapTo(self._host, QPoint(0, 0)).y()
        top = bar_top + max(0, (self._tab_bar.height() - button.height()) // 2 - 1)
        button.move(self._host.width() - CORNER_MARGIN - button.width(), top)
        button.raise_()


def _side_panel_icon(color) -> QIcon:
    size = 64
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(color)
    pen.setWidthF(5.0)
    painter.setPen(pen)
    frame = QRectF(6, 10, size - 12, size - 20)
    painter.drawRoundedRect(frame, 6, 6)
    side = QRectF(frame.right() - frame.width() * 0.38, frame.top(), frame.width() * 0.38, frame.height())
    painter.fillRect(side.adjusted(0, 2.5, -2.5, -2.5), color)
    painter.drawLine(side.topLeft(), side.bottomLeft())
    painter.end()
    return QIcon(pixmap)


class ReadmePanel(QWidget):
    """Shows the selected mod's README beside the Pack and Catalog tabs."""

    settings_requested = Signal()

    def __init__(
        self,
        fetch_page: Callable[[str], ReadmePage | None],
        token: Callable[[], str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._fetch_page = fetch_page
        self._token = token
        self._pages: dict[str, ReadmePage] = {}
        self._loading: set[str] = set()
        self._name = ""
        self._repo = ""
        self._shown_repo = ""
        self._shown_width = 0
        self.setMinimumWidth(220)

        self.title = QLabel("README")
        self.title.setStyleSheet("font-weight: 600;")
        self.title.setWordWrap(True)
        self.title.setMinimumHeight(PANEL_BUTTON_SIZE + 2)
        # Lets the README take the Pack and Catalog area, for reading on small screens.
        self.expand_button = QToolButton()
        self.expand_button.setCheckable(True)
        self.expand_button.setText("Expand")
        self.expand_button.setToolTip("Show the README in place of the Pack and Catalog tabs")
        self.expand_button.toggled.connect(
            lambda expanded: self.expand_button.setText("Collapse" if expanded else "Expand")
        )
        self._header = QHBoxLayout()
        self._header.addWidget(self.title, 1)
        self._header.addWidget(self.expand_button, 0, Qt.AlignmentFlag.AlignVCenter)
        # Room for the panel button, which sits over this corner.
        self._corner_spacer = QSpacerItem(PANEL_BUTTON_SIZE + CORNER_MARGIN, 1)
        self._header.addSpacerItem(self._corner_spacer)

        self.token_row = QWidget()
        create = QPushButton("Create token")
        create.clicked.connect(lambda: open_web_url(GITHUB_NEW_TOKEN_URL, self))
        settings = QPushButton("Open settings")
        settings.clicked.connect(self.settings_requested.emit)
        token_layout = QHBoxLayout(self.token_row)
        token_layout.setContentsMargins(0, 0, 0, 0)
        token_layout.addWidget(create)
        token_layout.addWidget(settings)
        token_layout.addStretch()
        self._token_buttons = (create, settings)
        self.token_row.hide()

        self.browser = QTextBrowser()
        self.browser.setOpenLinks(False)
        self.browser.anchorClicked.connect(self._open_link)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(self._header)
        layout.addWidget(self.token_row)
        layout.addWidget(self.browser, 1)

        self._select_timer = QTimer(self)
        self._select_timer.setSingleShot(True)
        self._select_timer.setInterval(SELECT_DELAY_MS)
        self._select_timer.timeout.connect(self._load)
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(RESIZE_DELAY_MS)
        self._resize_timer.timeout.connect(self._rerender)
        self._show_message("Select a mod to see its README.")

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and hasattr(self, "_corner_spacer"):
            self._sync_header_size()
            self._fit_token_buttons()

    def _sync_header_size(self) -> int:
        size = max(PANEL_BUTTON_SIZE, _tool_button_height(self.expand_button))
        self.title.setMinimumHeight(size + 2)
        self._corner_spacer.changeSize(size + CORNER_MARGIN, 1)
        self._header.invalidate()
        return size

    def apply_appearance(self, text_scale: int) -> int:
        return self._sync_header_size()

    def show_mod(self, name: str, repo: str) -> None:
        if (name, repo) == (self._name, self._repo):
            return
        self._name = name
        self._repo = repo
        self.title.setText(name or "README")
        self._select_timer.start()

    def refresh(self) -> None:
        """Check the token again and fetch afresh, for example after Settings changed it."""
        self._pages.clear()
        self._shown_repo = ""
        self._select_timer.start()

    def _load(self) -> None:
        repo = self._repo
        self.token_row.hide()
        if not repo:
            self._show_message(
                "This mod has no repository, so there is no README to show." if self._name
                else "Select a mod to see its README."
            )
            return
        if not self._token():
            self.token_row.show()
            self._show_message(TOKEN_MESSAGE)
            return
        page = self._pages.get(repo)
        if page is not None and page.complete:
            self._render(repo)
            return
        self._show_message("Loading README…")
        if repo in self._loading:
            return
        self._loading.add(repo)
        bridge = TaskBridge(self)
        queued = Qt.ConnectionType.QueuedConnection
        bridge.finished.connect(lambda result, value=repo: self._loaded(value, result), queued)
        bridge.failed.connect(lambda message, value=repo: self._failed(value, message), queued)
        run_background(lambda _progress, value=repo: self._fetch_page(value), bridge)

    def _loaded(self, repo: str, result: object) -> None:
        self._loading.discard(repo)
        if not isinstance(result, ReadmePage):
            self._pages.pop(repo, None)
            if repo == self._repo:
                self._show_message("This repository has no README.")
            return
        self._pages[repo] = result
        if repo == self._repo:
            self._render(repo)

    def _failed(self, repo: str, message: str) -> None:
        self._loading.discard(repo)
        if repo == self._repo:
            self._show_message(f"Could not load the README.\n\n{message}")

    def _show_message(self, text: str) -> None:
        self._shown_repo = ""
        self.browser.setPlainText(text)

    def _available_width(self) -> int:
        return max(80, self.browser.viewport().width() - IMAGE_SIDE_ROOM)

    def _render(self, repo: str) -> None:
        page = self._pages[repo]
        scroll = self.browser.verticalScrollBar()
        keep = scroll.value() / max(1, scroll.maximum()) if repo == self._shown_repo else 0.0
        if page.markdown:
            self.browser.setMarkdown(page.markdown)
        else:
            width = self._available_width()
            self.browser.setHtml(layout_html(page, width))
            document = self.browser.document()
            for index, ref in enumerate(page.images):
                image = page.loaded.get(ref.url)
                if image is not None:
                    document.addResource(QTextDocument.ResourceType.ImageResource, QUrl(image_resource(index)), image)
        self._shown_repo = repo
        self._shown_width = self._available_width()
        scroll.setValue(round(keep * scroll.maximum()))

    def _rerender(self) -> None:
        if self._shown_repo and self._shown_repo == self._repo and self._shown_repo in self._pages:
            self._render(self._shown_repo)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_token_buttons()
        if self._shown_repo and abs(self._available_width() - self._shown_width) > 8:
            self._resize_timer.start()

    def _fit_token_buttons(self) -> None:
        """Stack the token buttons when they don't fit side by side."""
        layout = self.token_row.layout()
        needed = sum(button.sizeHint().width() for button in self._token_buttons) + layout.spacing()
        layout.setDirection(
            QBoxLayout.Direction.LeftToRight if needed <= self.width() else QBoxLayout.Direction.TopToBottom
        )

    def _open_link(self, url: QUrl) -> None:
        if url.isRelative() and url.hasFragment():
            anchor = url.fragment()
            self.browser.scrollToAnchor(f"user-content-{anchor}")
            return
        open_web_url(url.toString(), self)
