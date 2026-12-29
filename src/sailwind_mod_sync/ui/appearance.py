from __future__ import annotations

from dataclasses import dataclass
from weakref import WeakKeyDictionary

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QProxyStyle,
    QStyle,
    QStyleFactory,
    QTableWidget,
)

from sailwind_mod_sync.config import (
    DEFAULT_CONTRAST_MODE,
    DEFAULT_TEXT_SCALE,
    TEXT_SCALES,
    normalize_contrast_mode,
    normalize_text_scale,
)

CONTRAST_OPTIONS: tuple[tuple[str, str], ...] = (
    ("standard", "Standard"),
    ("alternating", "Alternating rows"),
    ("high", "High contrast"),
)


@dataclass
class _Baseline:
    font: QFont
    base_point_size: float
    contrast_mode: str = DEFAULT_CONTRAST_MODE
    text_scale: int = DEFAULT_TEXT_SCALE
    color_scheme: Qt.ColorScheme | None = None


class _AppearanceStyle(QProxyStyle):
    """Wraps Fusion to keep checkbox borders legible across light, dark and striped rows."""

    def __init__(self, base_style: QStyle | None = None) -> None:
        super().__init__(base_style or QStyleFactory.create("Fusion"))
        self.contrast_mode: str = DEFAULT_CONTRAST_MODE

    def drawPrimitive(self, element, option, painter, widget=None) -> None:  # noqa: N802
        super().drawPrimitive(element, option, painter, widget)
        if element != QStyle.PrimitiveElement.PE_IndicatorCheckBox or self.contrast_mode == "standard":
            return
        if painter is None or option is None:
            return
        is_light = option.palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.Base).lightness() > 128
        enabled = bool(option.state & QStyle.StateFlag.State_Enabled)
        if self.contrast_mode == "high":
            color = (
                QColor("#1f2328" if is_light else "#d4dae4")
                if enabled
                else QColor("#6e7681" if is_light else "#8b949e")
            )
            width = 1.5
        else:
            color = (
                QColor("#5e6673" if is_light else "#9aa3b2")
                if enabled
                else QColor("#8c959f" if is_light else "#6e7681")
            )
            width = 1.25
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(color, width))
        painter.drawRoundedRect(QRectF(option.rect).adjusted(0.75, 0.75, -0.75, -0.75), 2.0, 2.0)
        painter.restore()


_BASELINES: WeakKeyDictionary[QApplication, _Baseline] = WeakKeyDictionary()
_DEFAULT_TABLE_ROW_HEIGHT = 30


def text_scale_label(scale: int) -> str:
    return f"{scale}% (Default)" if scale == DEFAULT_TEXT_SCALE else f"{scale}%"


def _baseline(app: QApplication) -> _Baseline:
    state = _BASELINES.get(app)
    if state is None:
        font = QFont(app.font())
        point_size = font.pointSizeF()
        if point_size <= 0:
            pixel_size = font.pixelSize()
            point_size = max(9.0, float(pixel_size) * 0.75) if pixel_size > 0 else 9.0
        state = _Baseline(
            font=font,
            base_point_size=point_size,
        )
        _BASELINES[app] = state
        # Qt announces a theme change before it updates the colors, so wait for them.
        app.styleHints().colorSchemeChanged.connect(
            lambda _scheme: QTimer.singleShot(0, app, lambda: _apply_palette(app, state, state.contrast_mode))
        )
    return state


def current_contrast_mode(app: QApplication | None = None) -> str:
    instance = app if app is not None else QApplication.instance()
    if not isinstance(instance, QApplication):
        return DEFAULT_CONTRAST_MODE
    state = _BASELINES.get(instance)
    return state.contrast_mode if state is not None else DEFAULT_CONTRAST_MODE


def current_text_scale(app: QApplication | None = None) -> int:
    instance = app if app is not None else QApplication.instance()
    if not isinstance(instance, QApplication):
        return DEFAULT_TEXT_SCALE
    state = _BASELINES.get(instance)
    return state.text_scale if state is not None else DEFAULT_TEXT_SCALE


def step_text_scale(current: int, delta: int) -> int:
    normalized = normalize_text_scale(current)
    index = TEXT_SCALES.index(normalized)
    if delta > 0:
        index = min(len(TEXT_SCALES) - 1, index + 1)
    elif delta < 0:
        index = max(0, index - 1)
    return TEXT_SCALES[index]


def apply_appearance(app: QApplication, text_scale: int, contrast_mode: str) -> tuple[int, str]:
    """Scale text from its size at startup and apply ``contrast_mode`` to the current theme."""
    scale = normalize_text_scale(text_scale)
    mode = normalize_contrast_mode(contrast_mode)
    state = _baseline(app)

    _ensure_appearance_style(app, mode)

    font = QFont(state.font)
    target_pt = round(state.base_point_size * (scale / 100.0), 2)
    font.setPointSizeF(target_pt)
    font_changed = abs(app.font().pointSizeF() - target_pt) > 0.01 or app.font().family() != font.family()
    if font_changed:
        app.setFont(font)
        # Qt queues this. Deliver it now, so callers can measure widgets at the new size.
        app.sendPostedEvents(None, QEvent.Type.ApplicationFontChange)
        _refresh_styled_widgets(app)

    _apply_palette(app, state, mode)
    state.text_scale = scale
    return scale, mode


def _apply_palette(app: QApplication, state: _Baseline, mode: str) -> None:
    """Build ``mode``'s colors from the current theme, leaving Standard to follow the theme by itself."""
    scheme = app.styleHints().colorScheme()
    if mode == state.contrast_mode and (mode == "standard" or scheme == state.color_scheme):
        return
    app.setPalette(QPalette())
    if mode != "standard":
        app.setPalette(build_palette(app.palette(), mode))
    state.contrast_mode = mode
    state.color_scheme = scheme


def _ensure_appearance_style(app: QApplication, contrast_mode: str) -> None:
    current = app.style()
    if isinstance(current, _AppearanceStyle):
        current.contrast_mode = contrast_mode
        return
    if contrast_mode == "standard":
        return
    wrapper = _AppearanceStyle(QStyleFactory.create("Fusion"))
    wrapper.contrast_mode = contrast_mode
    app.setStyle(wrapper)


def build_palette(base_palette: QPalette, contrast_mode: str) -> QPalette:
    """Return a palette derived from ``base_palette`` for ``contrast_mode``."""
    mode = normalize_contrast_mode(contrast_mode)
    palette = QPalette(base_palette)
    if mode == "standard":
        return palette

    base = base_palette.color(QPalette.ColorRole.Base)
    text = base_palette.color(QPalette.ColorRole.Text)
    is_light = base.lightness() > 128

    if mode == "alternating":
        alt = _blend(base, text, 0.09 if is_light else 0.12)
        for group in (
            QPalette.ColorGroup.Active,
            QPalette.ColorGroup.Inactive,
            QPalette.ColorGroup.Disabled,
        ):
            palette.setColor(group, QPalette.ColorRole.AlternateBase, alt)
        return palette

    # High contrast: stronger alternating rows, sharper foreground text, clearer borders/gridlines.
    if is_light:
        colors = {
            QPalette.ColorRole.Window: QColor("#f4f5f7"),
            QPalette.ColorRole.Base: QColor("#ffffff"),
            QPalette.ColorRole.AlternateBase: QColor("#dde3ec"),
            QPalette.ColorRole.WindowText: QColor("#000000"),
            QPalette.ColorRole.Text: QColor("#000000"),
            QPalette.ColorRole.ButtonText: QColor("#000000"),
            QPalette.ColorRole.ToolTipText: QColor("#000000"),
            QPalette.ColorRole.PlaceholderText: QColor("#444444"),
            QPalette.ColorRole.Mid: QColor("#737373"),
            QPalette.ColorRole.Dark: QColor("#4a4a4a"),
        }
        disabled_text = QColor("#595959")
        fallback_hi, fallback_hi_text = QColor("#0050b3"), QColor("#ffffff")
    else:
        colors = {
            QPalette.ColorRole.Window: QColor("#181a1d"),
            QPalette.ColorRole.Base: QColor("#121316"),
            QPalette.ColorRole.AlternateBase: QColor("#2d333d"),
            QPalette.ColorRole.WindowText: QColor("#ffffff"),
            QPalette.ColorRole.Text: QColor("#ffffff"),
            QPalette.ColorRole.ButtonText: QColor("#ffffff"),
            QPalette.ColorRole.ToolTipText: QColor("#ffffff"),
            QPalette.ColorRole.PlaceholderText: QColor("#c8cdd6"),
            QPalette.ColorRole.Mid: QColor("#8f96a3"),
            QPalette.ColorRole.Dark: QColor("#b0b7c3"),
        }
        disabled_text = QColor("#9aa0aa")
        fallback_hi, fallback_hi_text = QColor("#4da3ff"), QColor("#000000")

    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
        for role, color in colors.items():
            palette.setColor(group, role, color)

    for role in (
        QPalette.ColorRole.Window,
        QPalette.ColorRole.Base,
        QPalette.ColorRole.AlternateBase,
        QPalette.ColorRole.Mid,
        QPalette.ColorRole.Dark,
    ):
        palette.setColor(QPalette.ColorGroup.Disabled, role, colors[role])
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
        QPalette.ColorRole.ToolTipText,
        QPalette.ColorRole.PlaceholderText,
    ):
        palette.setColor(QPalette.ColorGroup.Disabled, role, disabled_text)

    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
        hi = palette.color(group, QPalette.ColorRole.Highlight)
        hi_text = palette.color(group, QPalette.ColorRole.HighlightedText)
        if _contrast_ratio(hi, hi_text) < 4.5:
            palette.setColor(group, QPalette.ColorRole.Highlight, fallback_hi)
            palette.setColor(group, QPalette.ColorRole.HighlightedText, fallback_hi_text)
    if _contrast_ratio(
        palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.Base),
        palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.Accent),
    ) < 4.5:
        for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
            palette.setColor(group, QPalette.ColorRole.Accent, fallback_hi)

    return palette


def apply_view_contrast(view: QAbstractItemView, contrast_mode: str | None = None) -> None:
    mode = current_contrast_mode() if contrast_mode is None else normalize_contrast_mode(contrast_mode)
    view.setAlternatingRowColors(mode != "standard")
    if isinstance(view, QTableWidget) and mode != "standard":
        view.setShowGrid(True)


def refresh_table_row_heights(table: QTableWidget, text_scale: int | None = None) -> None:
    scale = current_text_scale() if text_scale is None else normalize_text_scale(text_scale)
    header = table.verticalHeader()
    scaled = int(round(_DEFAULT_TABLE_ROW_HEIGHT * (scale / 100.0)))
    app = QApplication.instance()
    metrics = QFontMetrics(app.font()) if isinstance(app, QApplication) else table.fontMetrics()
    target = max(scaled, metrics.height() + 12)
    header.setDefaultSectionSize(target)
    for row in range(table.rowCount()):
        table.setRowHeight(row, target)


def _refresh_styled_widgets(app: QApplication) -> None:
    """Re-polish widgets with stylesheets so Qt refreshes their cached font metrics."""
    for widget in app.allWidgets():
        if not widget.styleSheet():
            continue
        style = widget.style()
        if style is None:
            continue
        style.unpolish(widget)
        style.polish(widget)
        widget.updateGeometry()


def _blend(base: QColor, target: QColor, weight: float) -> QColor:
    inv = 1.0 - weight
    return QColor(
        round(base.red() * inv + target.red() * weight),
        round(base.green() * inv + target.green() * weight),
        round(base.blue() * inv + target.blue() * weight),
    )


def _relative_luminance(color: QColor) -> float:
    def linear(channel: int) -> float:
        value = channel / 255.0
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    return 0.2126 * linear(color.red()) + 0.7152 * linear(color.green()) + 0.0722 * linear(color.blue())


def _contrast_ratio(first: QColor, second: QColor) -> float:
    l1, l2 = _relative_luminance(first), _relative_luminance(second)
    light, dark = (l1, l2) if l1 >= l2 else (l2, l1)
    return (light + 0.05) / (dark + 0.05)
