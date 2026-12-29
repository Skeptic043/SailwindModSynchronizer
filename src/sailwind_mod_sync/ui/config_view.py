from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QRegularExpression, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPalette, QRegularExpressionValidator
from shiboken6 import isValid
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from sailwind_mod_sync.game.wait_window import game_process_running
from sailwind_mod_sync.packs.config_files import ConfigFile, Setting, read_configs, without_leftovers, write_values
from sailwind_mod_sync.ui.appearance import apply_view_contrast

ROWS_PER_PAGE = 30
GAME_POLL_MS = 2000
EDITOR_WIDTH = 240


class _ChoiceBox(QComboBox):
    """A choice list that fills in when used: a page of key settings holds thousands of entries."""

    def __init__(self, choices: tuple[str, ...], value: str) -> None:
        super().__init__()
        self._choices = choices
        self.addItem(value)

    def choose(self, value: str) -> None:
        self._fill()
        index = self._index(value)
        if index < 0:
            self.addItem(value)
            index = self.count() - 1
        self.setCurrentIndex(index)

    def _index(self, value: str) -> int:
        return self.findText(value, Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchCaseSensitive)

    def _fill(self) -> None:
        if not self._choices:
            return
        value, choices, self._choices = self.currentText(), self._choices, ()
        blocked = self.blockSignals(True)
        self.clear()
        self.addItems(choices)
        if self._index(value) < 0:
            self.addItem(value)
        self.setCurrentIndex(self._index(value))
        self.blockSignals(blocked)

    def showPopup(self) -> None:  # noqa: N802
        self._fill()
        super().showPopup()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        self._fill()
        super().keyPressEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()


class _NumberBox(QAbstractSpinBox):
    """A number field that keeps the text as typed, so a value never changes by being shown."""

    def __init__(self, setting: Setting, value: str) -> None:
        super().__init__()
        self._setting = setting
        self.lineEdit().setText(value)
        pattern = r"[+-]?\d*" if setting.is_integer else r"[+-]?[\d.]*(?:[eE][+-]?\d*)?"
        self.lineEdit().setValidator(QRegularExpressionValidator(QRegularExpression(pattern), self))

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()

    def stepEnabled(self) -> QAbstractSpinBox.StepEnabledFlag:  # noqa: N802
        return QAbstractSpinBox.StepEnabledFlag.StepUpEnabled | QAbstractSpinBox.StepEnabledFlag.StepDownEnabled

    def stepBy(self, steps: int) -> None:  # noqa: N802
        try:
            value = Decimal(self.lineEdit().text())
        except ArithmeticError:
            return
        low, high = self._setting.limits()
        step = Decimal(1)
        if not self._setting.is_integer and (low is None or high is None or high - low <= 20):
            step = Decimal("0.1") if low is None or high is None or high - low > 1 else Decimal("0.05")
        value += steps * step
        if low is not None:
            value = max(low, value)
        if high is not None:
            value = min(high, value)
        text = f"{value:f}"
        self.lineEdit().setText(text.rstrip("0").rstrip(".") if "." in text else text)


class _ColorEditor(QWidget):
    changed = Signal(str)

    def __init__(self, value: str) -> None:
        super().__init__()
        self.text = QLineEdit(value)
        self.text.setMaxLength(8)
        self.button = QPushButton()
        self.button.setFixedWidth(44)
        self.button.setToolTip("Pick a color")
        self.button.setAccessibleName("Pick a color")
        self.button.clicked.connect(self._pick)
        self.text.textChanged.connect(self._text_changed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.button)
        layout.addWidget(self.text, 1)
        self._show_color()

    def _color(self) -> QColor:
        # BepInEx writes RRGGBBAA; Qt reads AARRGGBB.
        text = self.text.text()
        return QColor(f"#{text[6:] or 'FF'}{text[:6]}") if len(text) in (6, 8) else QColor()

    def _show_color(self) -> None:
        color = self._color()
        name = color.name() if color.isValid() else "transparent"
        self.button.setStyleSheet(f"QPushButton {{ background-color: {name}; border: 1px solid #888; min-height: 18px; }}")

    def _text_changed(self, text: str) -> None:
        self._show_color()
        self.changed.emit(text)

    def _pick(self) -> None:
        start = self._color()
        # The settings can reload while the dialog is open, which replaces this row.
        color = QColorDialog.getColor(
            start if start.isValid() else QColor("white"), self.window(), "Pick a color",
            QColorDialog.ColorDialogOption.ShowAlphaChannel,
        )
        if color.isValid() and isValid(self):
            self.text.setText(f"{color.red():02X}{color.green():02X}{color.blue():02X}{color.alpha():02X}")


class SettingRow(QFrame):
    changed = Signal(object, str)
    menu_requested = Signal(object, object)

    def __init__(self, setting: Setting, value: str) -> None:
        super().__init__()
        self.setting = setting
        self._value = value
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(
            lambda pos: self.menu_requested.emit(self.setting, self.mapToGlobal(pos))
        )

        self.name = QLabel(setting.name)
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        self.name.setWordWrap(True)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(self.name)
        if setting.description:
            description = QLabel(setting.description)
            description.setTextFormat(Qt.TextFormat.PlainText)
            description.setWordWrap(True)
            words.addWidget(description)
        if text := _details(setting):
            details = QLabel(text)
            details.setTextFormat(Qt.TextFormat.PlainText)
            details.setWordWrap(True)
            details.setForegroundRole(QPalette.ColorRole.PlaceholderText)
            words.addWidget(details)
        # These two are shown and hidden, which needs a parent: without one they'd open as windows.
        self.problem = QLabel(self)
        self.problem.setTextFormat(Qt.TextFormat.PlainText)
        self.problem.setWordWrap(True)
        self._style_problem()
        self.problem.hide()
        words.addWidget(self.problem)

        self.editor = self._make_editor(value)
        self.editor.setFixedWidth(EDITOR_WIDTH)
        self.editor.setAccessibleName(setting.name)
        self.reset = QToolButton(self)
        self.reset.setText("Reset")
        self.reset.setToolTip(f"Set to the default: {setting.default or 'empty'}")
        self.reset.clicked.connect(lambda: self.set_value(setting.default or ""))
        policy = self.reset.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.reset.setSizePolicy(policy)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(24, 8, 8, 8)
        layout.addLayout(words, 1)
        layout.addWidget(self.editor, 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.reset, 0, Qt.AlignmentFlag.AlignTop)
        self._show_state()

    def _make_editor(self, value: str) -> QWidget:
        setting = self.setting
        if setting.type_name == "Boolean" and value.lower() in ("true", "false"):
            box = QCheckBox()
            box.setChecked(value.lower() == "true")
            box.toggled.connect(lambda on: self._edited("true" if on else "false"))
            self._write = lambda text: box.setChecked(text.lower() == "true")
            return box
        if setting.choices and not setting.flags:
            combo = _ChoiceBox(setting.choices, value)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.currentTextChanged.connect(self._edited)
            self._write = combo.choose
            return combo
        if setting.type_name == "Color":
            color = _ColorEditor(value)
            color.changed.connect(self._edited)
            self._write = color.text.setText
            return color
        if setting.is_number:
            number = _NumberBox(setting, value)
            number.lineEdit().textChanged.connect(self._edited)
            self._write = number.lineEdit().setText
            return number
        text = QLineEdit(value)
        text.setCursorPosition(0)
        text.textChanged.connect(self._edited)
        self._write = text.setText
        return text

    def set_value(self, value: str) -> None:
        self._write(value)

    def set_editable(self, editable: bool) -> None:
        self.editor.setEnabled(editable)
        self.reset.setEnabled(editable)

    def _edited(self, value: str) -> None:
        self._value = value.strip()
        self._show_state()
        self.changed.emit(self.setting, self._value)

    def _style_problem(self) -> None:
        light = self.palette().color(QPalette.ColorRole.Window).lightness() > 128
        self.problem.setStyleSheet(f"color: {'#b71c1c' if light else '#ff7a7a'};")

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._style_problem()

    def _show_state(self) -> None:
        edited = not self.setting.same(self._value, self.setting.value)
        font = self.name.font()
        font.setBold(True)
        self.name.setFont(font)
        self.name.setText(f"{self.setting.name} •" if edited else self.setting.name)
        self.name.setToolTip("Not saved yet" if edited else "")
        problem = self.setting.problem(self._value) if edited else ""
        self.problem.setText(problem)
        self.problem.setVisible(bool(problem))
        self.reset.setVisible(self.setting.differs_from_default(self._value))


class _Title(QLabel):
    """A mod or section name that can be clicked to hide or show what is under it."""

    clicked = Signal()

    def __init__(self, scale: float) -> None:
        super().__init__()
        self._scale = scale
        self.name = ""
        self._can_fold = False
        self._double_click = False
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.apply_font()
        self.keep_colors()

    def apply_font(self) -> None:
        base = QApplication.font()
        point_size = base.pointSizeF()
        if point_size <= 0:
            return
        font = self.font()
        target = round(point_size * self._scale, 2)
        if abs(font.pointSizeF() - target) <= 0.01 and font.bold() and font.family() == base.family():
            return
        font.setFamily(base.family())
        font.setPointSizeF(target)
        font.setBold(True)
        self.setFont(font)

    def show_name(self, name: str, *, folded: bool | None) -> None:
        """Show ``name``, with an arrow unless ``folded`` is None."""
        self.name = name
        self._can_fold = folded is not None
        self.setText(name if folded is None else f"{'▸' if folded else '▾'}  {name}")
        self.setCursor(Qt.CursorShape.PointingHandCursor if self._can_fold else Qt.CursorShape.ArrowCursor)
        self.setToolTip("" if folded is None else "Click to expand" if folded else "Click to collapse")

    def keep_colors(self) -> None:
        # In a window that isn't selected, Fusion's highlight colors match the background.
        source, palette = QApplication.palette(), self.palette()
        for role in (QPalette.ColorRole.Highlight, QPalette.ColorRole.HighlightedText, QPalette.ColorRole.Accent):
            color = source.color(QPalette.ColorGroup.Active, role)
            for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive, QPalette.ColorGroup.Disabled):
                palette.setColor(group, role, color)
        if palette != self.palette():
            self.setPalette(palette)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        # The first click may have put another mod's name here.
        self._double_click = True

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._double_click:
            self._double_click = False
            return
        inside = self.rect().contains(event.position().toPoint())
        if self._can_fold and inside and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()


def _mod_title() -> _Title:
    title = _Title(1.5)
    title.setContentsMargins(10, 8, 10, 8)
    title.setAutoFillBackground(True)
    title.setBackgroundRole(QPalette.ColorRole.Highlight)
    title.setForegroundRole(QPalette.ColorRole.HighlightedText)
    return title


def _section_title() -> _Title:
    title = _Title(1.2)
    title.setContentsMargins(10, 18, 10, 4)
    title.setForegroundRole(QPalette.ColorRole.Accent)
    return title


class ConfigView(QWidget):
    """Edit the mod settings files of the selected pack."""

    copy_requested = Signal(list, bool)
    message = Signal(str)

    def __init__(self, parent: QWidget | None = None, *, is_running=game_process_running) -> None:
        super().__init__(parent)
        self._is_running = is_running
        self._config_dir: Path | None = None
        self._pack_name = ""
        self._owners: dict[str, str] | None = None
        self._files: list[ConfigFile] = []
        self._found: dict[str, list[Setting]] = {}
        self._names: dict[str, str] = {}
        self._stamp: object = None
        self._pending: dict[tuple[str, str, str], tuple[Setting, str]] = {}
        self._shown: list[Setting] = []
        self._rows: list[SettingRow] = []
        self._next = 0
        # What the page holds, in order: (file,), (file, section) and Setting. Rows are made as they are scrolled to.
        self._items: list[tuple[str, ...] | Setting] = []
        self._titles: dict[tuple[str, ...], _Title] = {}
        self._folds: set[tuple[str, ...]] = set()
        self._search_folds: set[tuple[str, ...]] = set()
        self._game_open = False

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search settings…")
        self.search.setClearButtonEnabled(True)
        self.changed_only = QCheckBox("Different from default")
        self.changed_only.setToolTip("Show only settings that differ from their defaults")
        self.fold_button = QPushButton("Collapse all")
        self.fold_button.clicked.connect(self._fold_all)
        self.copy_button = QPushButton("Copy to packs…")
        self.copy_button.clicked.connect(self._copy_shown)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self._filter)
        self.search.textChanged.connect(self._search_changed)
        self.changed_only.toggled.connect(self._filter)

        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.hide()
        self.mods = QListWidget()
        self.mods.setMinimumWidth(120)
        self.mods.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.mods.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.mods.currentItemChanged.connect(self._show_settings)
        self.mod_title = _mod_title()
        self.mod_title.clicked.connect(self._fold_current_mod)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # The scroll range is only right once new rows have been laid out, so look at it a moment later.
        self._more_timer = QTimer(self)
        self._more_timer.setSingleShot(True)
        self._more_timer.setInterval(30)
        self._more_timer.timeout.connect(self._load_more)
        self._more_timer.timeout.connect(self._show_mod_title)
        bar = self.scroll.verticalScrollBar()
        bar.valueChanged.connect(lambda _value: self._more_timer.start())
        bar.valueChanged.connect(self._show_mod_title)
        bar.rangeChanged.connect(lambda _low, _high: self._more_timer.start())
        self._page = QWidget()
        self._page_layout = QVBoxLayout(self._page)
        self.scroll.setWidget(self._page)

        self.status = QLabel()
        self.save_button = QPushButton("Save")
        self.save_button.clicked.connect(self.save)
        self.discard_button = QPushButton("Discard")
        self.discard_button.setToolTip("Go back to the saved settings")
        self.discard_button.clicked.connect(self.discard)

        top = QHBoxLayout()
        top.addWidget(self.search, 1)
        top.addWidget(self.changed_only)
        top.addWidget(self.fold_button)
        top.addWidget(self.copy_button)
        split = QSplitter()
        split.addWidget(self.mods)
        settings = QWidget()
        settings_layout = QVBoxLayout(settings)
        settings_layout.setContentsMargins(0, 0, 0, 0)
        settings_layout.setSpacing(0)
        settings_layout.addWidget(self.mod_title)
        settings_layout.addWidget(self.scroll, 1)
        split.addWidget(settings)
        split.setStretchFactor(1, 1)
        split.setChildrenCollapsible(False)
        split.setSizes([200, 600])
        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.discard_button)
        bottom.addWidget(self.save_button)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.notice)
        layout.addWidget(split, 1)
        layout.addLayout(bottom)

        self._poll = QTimer(self)
        self._poll.setInterval(GAME_POLL_MS)
        self._poll.timeout.connect(self._check_game)
        self._update_actions()

    def set_pack(self, name: str, config_dir: Path | None) -> None:
        """Show the settings in ``config_dir``; unsaved changes belong to the folder shown before."""
        self._pack_name = name
        if config_dir != self._config_dir:
            self._config_dir = config_dir
            self._owners = None
            self._pending.clear()
            self._stamp = None
        if self.isVisible():
            self.refresh()

    def set_owners(self, owners: dict[str, str]) -> None:
        """Say which mod in the pack each case-folded plugin GUID belongs to; other settings files are left out."""
        if owners == self._owners:
            return
        self._owners = dict(owners)
        self._stamp = None
        if self.isVisible():
            self.refresh()

    def is_ready(self) -> bool:
        return self._owners is not None

    def _belongs(self, file: ConfigFile) -> bool:
        guid = file_guid(file).casefold()
        return self._owners is not None and (guid == "bepinex" or guid in self._owners)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._more_timer.start()
        self._game_open = self._is_running()
        self._poll.start()
        self.refresh()

    def apply_appearance(self, contrast_mode: str) -> None:
        apply_view_contrast(self.mods, contrast_mode)
        for title in self.findChildren(_Title):
            title.apply_font()
            title.keep_colors()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            for title in self.findChildren(_Title):
                title.keep_colors()
        elif event.type() == QEvent.Type.FontChange:
            for title in self.findChildren(_Title):
                title.apply_font()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._poll.stop()

    def refresh(self) -> None:
        """Read the files again when they changed on disk, keeping unsaved changes."""
        stamp = _folder_stamp(self._config_dir)
        if stamp != self._stamp:
            self._stamp = stamp
            # Settings stay behind in the folder when a mod is removed or renamed.
            files = read_configs(self._config_dir) if self._config_dir else []
            self._files = [without_leftovers(file) for file in files if self._belongs(file)]
            current = {_key(setting): setting for file in self._files for setting in file.settings}
            # A file that can't be read right now may be readable again before the next save.
            unreadable = {file.path.name for file in self._files if file.error}
            gone = [key for key in self._pending if key not in current and key[0] not in unreadable]
            if gone:
                self.message.emit(f"Dropped {_count(len(gone), 'unsaved change')} to settings no longer in this pack")
            self._pending = {
                key: (current.get(key, old), value) for key, (old, value) in self._pending.items()
                if key[0] in unreadable or key in current and not current[key].same(value, current[key].value)
            }
            self._filter()
        self._update_actions()

    def files(self) -> list[ConfigFile]:
        return list(self._files)

    def has_changes(self) -> bool:
        return bool(self._pending)

    def value(self, setting: Setting) -> str:
        pending = self._pending.get(_key(setting))
        return pending[1] if pending else setting.value

    def show_mod(self, guid: str) -> bool:
        """Select the first settings file of the pack's mod ``guid``, its main plugin's when there is one."""
        self.refresh()
        owned = [file for file in self._files if (self._owners or {}).get(file_guid(file).casefold()) == guid]
        owned.sort(key=lambda file: file_guid(file).casefold() != guid.casefold())
        file = next(iter(owned), None)
        if file is None:
            return False
        self.search.clear()
        self.changed_only.setChecked(False)
        self._search_timer.stop()
        self._filter(select=file.path.name)
        return True

    def save(self) -> bool:
        """Write the unsaved changes; returns False when some remain."""
        if not self._pending:
            return True
        self._check_game()
        if self._game_open:
            QMessageBox.warning(
                self, "Close Sailwind first",
                "Sailwind is open and could overwrite these settings. Close it, then save again.",
            )
            return False
        problems = [
            f"{self._names.get(setting.file, setting.file)}  ›  {setting.name}: {setting.problem(value)}"
            for setting, value in self._pending.values() if setting.problem(value)
        ]
        if problems:
            QMessageBox.warning(self, "Could not save", "These settings need a different value:\n\n" + "\n".join(problems))
            return False
        by_file: dict[str, dict] = {}
        for key, (setting, value) in self._pending.items():
            by_file.setdefault(setting.file, {})[key] = value
        failed: list[str] = []
        count = 0
        for file, values in by_file.items():
            try:
                write_values(self._config_dir / file, {key[1:]: value for key, value in values.items()})
            except (OSError, ValueError) as exc:
                failed.append(f"{file}: {exc}")
                continue
            count += len(values)
            for key in values:
                del self._pending[key]
        position = self.scroll.verticalScrollBar().value()
        shown = self._next
        self._stamp = None
        self.refresh()
        self._restore_position(shown, position)
        if failed:
            QMessageBox.warning(self, "Could not save every setting", "\n".join(failed))
        if count:
            self.message.emit(f"Saved {_count(count, 'setting')} in {self._pack_name}")
        return not failed

    def discard(self) -> None:
        self._pending.clear()
        position, shown = self.scroll.verticalScrollBar().value(), self._next
        self._show_settings()
        self._restore_position(shown, position)

    def _restore_position(self, shown: int, position: int) -> None:
        while self._next < min(shown, len(self._items)):
            self._add_rows()
        self._lay_out_page()
        self.scroll.verticalScrollBar().setValue(position)

    def leave(self) -> bool:
        """Ask about unsaved changes; returns False when the user wants to stay."""
        if not self._pending or self._config_dir is None or not self._config_dir.is_dir():
            self._pending.clear()
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Unsaved settings")
        box.setText(f"Save the {_count(len(self._pending), 'changed setting')} in {self._pack_name}?")
        save = box.addButton("Save", QMessageBox.ButtonRole.AcceptRole)
        discard = box.addButton("Discard", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save)
        box.exec()
        if box.clickedButton() is save:
            return self.save()
        if box.clickedButton() is discard:
            self.discard()
            return True
        return False

    def _check_game(self) -> None:
        was_open, self._game_open = self._game_open, self._is_running()
        if self._game_open != was_open:
            # Mods may have written their settings while the game was open.
            self.refresh()
            self._update_actions()

    def _search_changed(self, text: str) -> None:
        # A search opens everything it finds; what was collapsed before comes back when it is cleared.
        self._search_folds.clear()
        if text.strip() and self.mods.currentRow() > 0:
            # A search covers the whole pack, whichever mod was open.
            blocked = self.mods.blockSignals(True)
            self.mods.setCurrentRow(0)
            self.mods.blockSignals(blocked)
        self._search_timer.start()

    def _matches(self) -> dict[str, list[Setting]]:
        words = self.search.text().casefold().split()
        changed_only = self.changed_only.isChecked()
        result: dict[str, list[Setting]] = {}
        for file in self._files:
            found = [
                setting for setting in file.settings
                if (not changed_only or setting.differs_from_default(self.value(setting)))
                and _contains(f"{file.name} {setting.section} {setting.name} {setting.description}", words)
            ]
            if found:
                result[file.path.name] = found
        return result

    def _filter(self, *_args, select: str | None = None) -> None:
        self._search_timer.stop()
        item = self.mods.currentItem()
        selected = select if select is not None else (item.data(Qt.ItemDataRole.UserRole) if item else "")
        self._found = self._matches()
        self.mods.blockSignals(True)
        self.mods.clear()
        everything = QListWidgetItem(f"All mods ({sum(map(len, self._found.values()))})")
        everything.setData(Qt.ItemDataRole.UserRole, "")
        self.mods.addItem(everything)
        self.mods.setCurrentItem(everything)
        for file in self._files:
            name = file.path.name
            if name not in self._found and not file.error:
                continue
            label = f"{file.name} ({len(self._found[name])})" if not file.error else f"{file.name} (unreadable)"
            row = QListWidgetItem(label)
            row.setData(Qt.ItemDataRole.UserRole, name)
            row.setToolTip(f"{name}\n{file.error}" if file.error else name)
            self.mods.addItem(row)
            if name == selected:
                self.mods.setCurrentItem(row)
        self.mods.blockSignals(False)
        self._show_settings()

    def _show_settings(self, *_args) -> None:
        item = self.mods.currentItem()
        name = item.data(Qt.ItemDataRole.UserRole) if item else ""
        self._shown = list(
            self._found.get(name, []) if name else (one for group in self._found.values() for one in group)
        )
        self._names = {file.path.name: file.name for file in self._files}
        self._build_page()
        self.scroll.verticalScrollBar().setValue(0)
        self._show_mod_title()
        self._update_actions()

    def _open_folds(self) -> set[tuple[str, ...]]:
        return self._search_folds if self.search.text().strip() else self._folds

    def _build_page(self) -> None:
        folds, one_mod = self._open_folds(), self._one_mod()
        self._items = []
        file = section = None
        # A file can have the same section in two places; show it once.
        groups: dict[str, dict[str, list[Setting]]] = {}
        for setting in self._shown:
            groups.setdefault(setting.file, {}).setdefault(setting.section, []).append(setting)
        for setting in (one for sections in groups.values() for group in sections.values() for one in group):
            if setting.file != file:
                file, section = setting.file, None
                self._items.append((file,))
            if (file,) in folds and not one_mod:
                continue
            if setting.section != section:
                section = setting.section
                if section:
                    self._items.append((file, section))
            if (file, section) not in folds:
                self._items.append(setting)
        self._rows = []
        self._titles = {}
        self._next = 0
        page = QWidget()
        self._page_layout = QVBoxLayout(page)
        self._page_layout.setSpacing(0)
        self._page_layout.addStretch(1)
        self._page = page
        self.scroll.setWidget(page)
        if self._items:
            self._add_rows()
        else:
            item = self.mods.currentItem()
            name = item.data(Qt.ItemDataRole.UserRole) if item else ""
            self._page_layout.insertWidget(0, _message(self._empty_text(name)))

    def _one_mod(self) -> bool:
        return self.mods.currentRow() > 0

    def _mod_keys(self) -> list[tuple[str, ...]]:
        return list(dict.fromkeys((setting.file,) for setting in self._shown))

    def _fold_all(self) -> None:
        folds, keys = self._open_folds(), self._mod_keys()
        if folds.issuperset(keys):
            files = {key[0] for key in keys}
            folds.difference_update([key for key in folds if key[0] in files])
        else:
            folds.update(keys)
        self._show_settings()

    def _fold_current_mod(self) -> None:
        key = self._current_mod()
        if key is not None:
            self._fold(key)

    def _fold(self, key: tuple[str, ...]) -> None:
        # Replacing the page deletes the title that was clicked, so let its click finish first.
        QTimer.singleShot(0, lambda: self._toggle_fold(key))

    def _toggle_fold(self, key: tuple[str, ...]) -> None:
        if self._search_timer.isActive():
            # The list is about to change to match the search, so this title is out of date.
            self._filter()
            return
        if key not in self._titles:
            return
        self._open_folds().symmetric_difference_update({key})
        bar = self.scroll.verticalScrollBar()
        offset = self._titles[key].y() - bar.value()
        self.scroll.setUpdatesEnabled(False)
        try:
            self._build_page()
            # Keep the title where it was clicked; one clicked in the bar above the list goes just under that bar.
            wanted = self._items.index(key) + ROWS_PER_PAGE
            while self._next < min(wanted, len(self._items)):
                self._add_rows()
            self._lay_out_page()
            title = self._titles[key]
            bar.setValue(title.y() - offset if offset >= 0 else title.y() + title.height())
        finally:
            self.scroll.setUpdatesEnabled(True)
        self._show_mod_title()
        self._update_actions()

    def _lay_out_page(self) -> None:
        """Size the page and its scroll range now instead of when Qt next gets to it."""
        self._page.show()
        # Rows measure themselves first, then the page, then the scroll area.
        for _pass in range(3):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest.value)

    def _empty_text(self, name: str) -> str:
        if self._config_dir is None:
            return "Select a pack to see its settings."
        if self._owners is None:
            return "Reading the mods in this pack…"
        error = next((file.error for file in self._files if file.path.name == name), "")
        if error:
            return f"This settings file could not be read: {error}"
        if not self._files:
            return "No settings yet. Mods create their settings the first time you play this pack."
        return "No settings match."

    def _load_more(self) -> None:
        bar = self.scroll.verticalScrollBar()
        if self.isVisible() and self._next < len(self._items) and bar.value() >= bar.maximum() - self.scroll.viewport().height():
            self._add_rows()

    def _add_rows(self) -> None:
        folds, one_mod = self._open_folds(), self._one_mod()
        for index in range(self._next, min(self._next + ROWS_PER_PAGE, len(self._items))):
            item = self._items[index]
            if isinstance(item, Setting):
                row = SettingRow(item, self.value(item))
                row.set_editable(not self._game_open)
                row.changed.connect(self._setting_changed)
                row.menu_requested.connect(self._show_menu)
                self._rows.append(row)
                self._add_widget(row)
                continue
            if len(item) == 1:
                title = _mod_title()
                if index:
                    after_title = isinstance(self._items[index - 1], tuple)
                    self._page_layout.insertSpacing(self._page_layout.count() - 1, 4 if after_title else 20)
                    title.show_name(self._names[item[0]], folded=None if one_mod else item in folds)
                else:
                    # The first mod's name is already above the list; this only marks where it starts.
                    title.name = self._names[item[0]]
                    title.setMaximumHeight(0)
            else:
                title = _section_title()
                title.show_name(item[1], folded=item in folds)
            title.clicked.connect(lambda key=item: self._fold(key))
            self._titles[item] = title
            self._add_widget(title)
        self._next = min(self._next + ROWS_PER_PAGE, len(self._items))
        # Collapsed titles can fit without a scroll bar, so nothing else would ask for the rest.
        self._more_timer.start()

    def _current_mod(self) -> tuple[str, ...] | None:
        top = self.scroll.verticalScrollBar().value()
        current, last = None, -1
        for key, title in self._titles.items():
            if len(key) > 1:
                continue
            # Rows that were just added sit at the top until they are laid out.
            if current is not None and not last < title.y() <= top:
                break
            current, last = key, title.y()
        return current

    def _show_mod_title(self, *_args) -> None:
        """Keep the name of the mod being looked at above the list while it scrolls."""
        key = self._current_mod()
        self.mod_title.setVisible(key is not None)
        if key is not None:
            self.mod_title.show_name(
                self._names[key[0]], folded=None if self._one_mod() else key in self._open_folds()
            )

    def _add_widget(self, widget: QWidget) -> None:
        self._page_layout.insertWidget(self._page_layout.count() - 1, widget)
        # Otherwise it counts as hidden, and takes no room, until Qt next handles events.
        widget.show()

    def _setting_changed(self, setting: Setting, value: str) -> None:
        if setting.same(value, setting.value):
            self._pending.pop(_key(setting), None)
        else:
            self._pending[_key(setting)] = setting, value
        self._update_actions()

    def _show_menu(self, setting: Setting, pos) -> None:
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        copy = menu.addAction("Copy to packs…")
        copy.setEnabled(self.copy_button.isEnabled())
        copy.triggered.connect(lambda: self._copy_one(_key(setting)))
        menu.popup(pos)

    def _copy_one(self, key: tuple[str, str, str]) -> None:
        self.refresh()
        setting = next((one for file in self._files for one in file.settings if _key(one) == key), None)
        if setting is not None:
            self.copy_requested.emit([setting], True)

    def _copy_shown(self) -> None:
        self.refresh()
        if self._search_timer.isActive():
            self._filter()
        chosen = self.mods.currentRow() > 0 or bool(self.search.text().strip()) or self.changed_only.isChecked()
        self.copy_requested.emit(list(self._shown), chosen)

    def _update_actions(self) -> None:
        pending = len(self._pending)
        for row in self._rows:
            row.set_editable(not self._game_open)
        self.notice.setText("Close Sailwind to adjust settings here")
        self.notice.setVisible(self._game_open and self._config_dir is not None)
        self.status.setText(_count(pending, "unsaved change") if pending else "")
        keys = self._mod_keys()
        self.fold_button.setVisible(not self._one_mod())
        self.fold_button.setEnabled(bool(keys))
        self.fold_button.setText("Expand all" if keys and self._open_folds().issuperset(keys) else "Collapse all")
        self.save_button.setEnabled(bool(pending) and not self._game_open)
        self.discard_button.setEnabled(bool(pending))
        self.copy_button.setEnabled(bool(self._shown) and not pending and not self._game_open)
        self.copy_button.setToolTip(
            "Save or discard your changes first" if pending
            else "Close Sailwind first" if self._game_open
            else "Copy the settings shown here to your other packs"
        )


def file_guid(file: ConfigFile) -> str:
    return file.guid or file.path.stem


def _key(setting: Setting) -> tuple[str, str, str]:
    return setting.file, setting.section, setting.name


def _folder_stamp(config_dir: Path | None) -> object:
    if config_dir is None or not config_dir.is_dir():
        return ()
    stamp = []
    for path in config_dir.iterdir():
        if path.suffix.lower() != ".cfg":
            continue
        try:
            info = path.stat()
        except OSError:
            continue
        stamp.append((path.name, info.st_mtime_ns, info.st_size))
    return config_dir, tuple(sorted(stamp))


def _contains(text: str, words: list[str]) -> bool:
    text = text.casefold()
    return all(word in text for word in words)


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _details(setting: Setting) -> str:
    parts = []
    if setting.default is not None:
        parts.append(f"Default: {setting.default or 'empty'}")
    if setting.low and setting.high:
        parts.append(f"From {setting.low} to {setting.high}")
    if setting.flags:
        parts.append(f"One or more of: {', '.join(setting.choices)}")
    return "  ·  ".join(parts)


def _message(text: str) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
    return label
