from __future__ import annotations

from pathlib import Path

import pytest

from sailwind_mod_sync.models import PinnedMod
from sailwind_mod_sync.packs.config_files import copy_settings, parse_config, plan_copy, read_config, write_values

SAMPLE = """## Settings file was created by plugin Better Stoves 2 v1.4.0
## Plugin GUID: com.example.stoves

[Heat]

## How hot the stove gets.
## Higher burns food.
# Setting type: Single
# Default value: 0.5
# Acceptable value range: From 0 to 2
Warmth = 0.50

# Setting type: Boolean
# Default value: true
Smoke = false

[Look]

# Setting type: Color
# Default value: FFFFFFFF
Tint = FF8800FF

# Setting type: KeyCode
# Default value: A
# Acceptable values: A, B, C
Key = B

## A path = with an equals sign
# Setting type: String
# Default value:
Label = a = b  \u2028 c

Leftover = 3
""".replace("\n", "\r\n")


def _file(folder: Path, text: str = SAMPLE, name: str = "com.example.stoves.cfg") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(text.encode("utf-8"))
    return path


def _settings(path: Path) -> dict:
    return {setting.name: setting for setting in read_config(path).settings}


def test_parse_reads_types_limits_and_descriptions() -> None:
    config = parse_config(Path("com.example.stoves.cfg"), SAMPLE)
    settings = {setting.name: setting for setting in config.settings}
    assert (config.name, config.guid) == ("Better Stoves 2", "com.example.stoves")
    warmth = settings["Warmth"]
    assert warmth.description == "How hot the stove gets.\nHigher burns food."
    assert (warmth.section, warmth.type_name, warmth.low, warmth.high) == ("Heat", "Single", "0", "2")
    assert not warmth.differs_from_default(warmth.value)
    assert settings["Smoke"].differs_from_default("false")
    assert settings["Key"].choices == ("A", "B", "C")
    assert settings["Label"].default == ""
    assert settings["Label"].value == "a = b  \u2028 c"
    assert settings["Leftover"].default is None


@pytest.mark.parametrize(("name", "value", "ok"), [
    ("Warmth", "1.5", True), ("Warmth", "1e-2", True), ("Warmth", "3", False), ("Warmth", "0,5", False),
    ("Warmth", "", False), ("Warmth", "NaN", False), ("Tint", "00ff00", True), ("Tint", "green", False),
    ("Label", "", True), ("Count", "5", True), ("Count", "5.0", False), ("Count", "99999999999", False),
    ("Sides", "left, Right", True), ("Sides", "0", True), ("Sides", "Up", False),
])
def test_problem_reports_values_the_mod_would_reject(name: str, value: str, ok: bool) -> None:
    extra = """[More]
# Setting type: Int32
Count = 1
# Setting type: Sides
# Default value: 0
# Acceptable values: Left, Right
# Multiple values can be set at the same time by separating them with , (e.g. Debug, Warning)
Sides = Left
"""
    settings = {setting.name: setting for setting in parse_config(Path("x.cfg"), SAMPLE + extra).settings}
    assert (settings[name].problem(value) == "") is ok


def test_saving_changes_only_the_edited_value(tmp_path: Path) -> None:
    text = "\ufeff" + SAMPLE
    path = _file(tmp_path, text)
    write_values(path, {("Heat", "Warmth"): "1.25", ("Look", "Label"): ""})
    expected = text.replace("Warmth = 0.50", "Warmth = 1.25").replace("Label = a = b  \u2028 c", "Label = ")
    assert path.read_bytes().decode("utf-8") == expected


def test_saving_keeps_changes_made_since_the_file_was_read(tmp_path: Path) -> None:
    path = _file(tmp_path)
    path.write_bytes(path.read_bytes().replace(b"Smoke = false", b"Smoke = true"))
    write_values(path, {("Heat", "Warmth"): "1"})
    assert (_settings(path)["Smoke"].value, _settings(path)["Warmth"].value) == ("true", "1")


def test_saving_refuses_a_setting_that_is_gone(tmp_path: Path) -> None:
    path = _file(tmp_path)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="Missing"):
        write_values(path, {("Heat", "Missing"): "1", ("Heat", "Warmth"): "1"})
    assert path.read_bytes() == before


def test_a_repeated_setting_edits_the_one_the_game_uses(tmp_path: Path) -> None:
    path = _file(tmp_path, "[A]\nx = 1\nx = 2\n")
    write_values(path, {("A", "x"): "3"})
    assert path.read_text() == "[A]\nx = 1\nx = 3\n"


def test_an_unreadable_file_is_reported_and_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "bad.cfg"
    path.write_bytes(b"[A]\nx = \xff\n")
    assert read_config(path).error
    result = copy_settings(tmp_path, [_settings(_file(tmp_path / "s", "[A]\nx = 1\n", "bad.cfg"))["x"]], lambda _f: True)
    assert result.failed and path.read_bytes() == b"[A]\nx = \xff\n"


def test_copy_updates_adds_and_creates_but_skips_packs_without_the_mod(tmp_path: Path) -> None:
    chosen = [_settings(_file(tmp_path / "source"))[name] for name in ("Warmth", "Smoke", "Key")]

    other = _file(tmp_path / "other", "[Heat]\nWarmth = 2\nOther = 9\n\n[Tail]\nz = 1\n")
    before = other.read_bytes()
    result = copy_settings(other.parent, chosen, lambda _file: False)
    assert result.changed == 0 and other.read_bytes() == before
    result = copy_settings(other.parent, chosen, lambda _file: True)
    assert result.changed == 3
    text = other.read_text(encoding="utf-8")
    values = {(s.section, s.name): s.value for s in read_config(other).settings}
    assert values == {("Heat", "Warmth"): "0.50", ("Heat", "Other"): "9", ("Heat", "Smoke"): "false",
                      ("Tail", "z"): "1", ("Look", "Key"): "B"}
    assert text.count("[Heat]") == 1
    assert _settings(other)["Key"].choices == ("A", "B", "C")
    assert plan_copy(other.parent, chosen, lambda _file: True) == ({}, [])

    assert copy_settings(tmp_path / "never-ran", chosen, lambda _file: True).changed == 3
    assert _settings(tmp_path / "never-ran" / other.name)["Smoke"].value == "false"

    result = copy_settings(tmp_path / "without", chosen, lambda _file: False)
    assert result.changed == 0
    assert not (tmp_path / "without").exists()


@pytest.fixture
def editor(window, manager, monkeypatch, pump_until):
    app, main = window
    running = {"open": False}
    main.config_view._is_running = lambda: running["open"]
    monkeypatch.setattr("sailwind_mod_sync.ui.main_window.game_process_running", lambda: running["open"])
    pack_id = main.current_pack_id() or manager.packs.create("Main").id
    other = manager.packs.create("Other")
    manager.packs.upsert_mod(pack_id, PinnedMod(guid="com.example.stoves", version="1.4.0"))
    path = _file(main._config_dir(pack_id))
    main._reload_packs(select_id=pack_id)
    main.show()
    main.tabs.setCurrentWidget(main.config_view)
    manager.packs.upsert_mod(other.id, PinnedMod(guid="com.example.stoves", version="1.4.0"))
    pump_until(app, lambda: _read(main), 10)
    assert _read(main)
    yield app, main, path, other, running
    main.config_view._pending.clear()


def _read(main) -> bool:
    return main.config_view.is_ready() and not main._reading_plugins and not main._prefetch_timer.isActive()


def _row(view, name: str):
    return next(row for row in view._rows if row.setting.name == name)


def _answer(monkeypatch, label: str, meanwhile=lambda: None) -> list[str]:
    from PySide6.QtWidgets import QMessageBox

    asked: list[str] = []

    def answer(box):
        asked.append(box.text())
        meanwhile()
        box._answer = next(button for button in box.buttons() if button.text() == label)

    monkeypatch.setattr(QMessageBox, "exec", answer)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: box._answer)
    return asked


def test_showing_settings_changes_nothing(editor) -> None:
    _app, main, path, _other, _running = editor
    assert len(main.config_view._rows) == 5
    assert not main.config_view.has_changes()
    assert path.read_bytes().decode("utf-8") == SAMPLE


def test_edit_reset_discard_and_save(editor) -> None:
    app, main, path, _other, _running = editor
    view = main.config_view
    _row(view, "Smoke").reset.click()
    _row(view, "Warmth").set_value("9")
    assert not view.copy_button.isEnabled()
    assert _row(view, "Warmth").problem.text() == "Enter a number from 0 to 2"
    view.discard_button.click()
    assert not view.has_changes() and _row(view, "Warmth")._value == "0.50"

    _row(view, "Smoke").reset.click()
    _row(view, "Tint").set_value("112233FF")
    view.save_button.click()
    app.processEvents()
    expected = SAMPLE.replace("Smoke = false", "Smoke = true").replace("FF8800FF", "112233FF")
    assert path.read_bytes().decode("utf-8") == expected
    assert not view.has_changes()


def test_a_bad_value_is_not_saved(editor, monkeypatch) -> None:
    _app, main, path, _other, _running = editor
    warnings: list[str] = []
    monkeypatch.setattr("sailwind_mod_sync.ui.config_view.QMessageBox.warning", lambda *args: warnings.append(args[2]))
    _row(main.config_view, "Warmth").set_value("9")
    assert not main.config_view.save()
    assert "Better Stoves 2  ›  Warmth" in warnings[0] and path.read_bytes().decode("utf-8") == SAMPLE


def test_search_and_changed_only(editor) -> None:
    _app, main, _path, _other, _running = editor
    view = main.config_view
    view.search.setText("burns food")
    view._filter()
    assert [row.setting.name for row in view._rows] == ["Warmth"]
    view.search.clear()
    view.changed_only.setChecked(True)
    assert {row.setting.name for row in view._rows} == {"Smoke", "Tint", "Key", "Label"}


def test_editing_is_locked_while_the_game_is_open_and_reloads_after(editor, monkeypatch) -> None:
    app, main, path, _other, running = editor
    view = main.config_view
    monkeypatch.setattr("sailwind_mod_sync.ui.config_view.QMessageBox.warning", lambda *args: None)
    _row(view, "Warmth").set_value("1")
    running["open"] = True
    assert not view.save()
    assert not _row(view, "Warmth").editor.isEnabled() and not view.save_button.isEnabled()
    assert path.read_bytes().decode("utf-8") == SAMPLE
    path.write_bytes(path.read_bytes().replace(b"Smoke = false", b"Smoke = true "))
    running["open"] = False
    view._check_game()
    assert _row(view, "Smoke")._value == "true" and _row(view, "Warmth")._value == "1"
    assert view.save()
    assert _settings(path)["Warmth"].value == "1"


@pytest.mark.parametrize(("answer", "moved", "saved"), [
    ("Save", True, "1"), ("Discard", True, "0.50"), ("Cancel", False, "0.50"),
])
def test_switching_packs_asks_about_unsaved_changes(editor, monkeypatch, answer, moved, saved) -> None:
    app, main, path, other, _running = editor
    first = main.current_pack_id()
    # A background check can finish and reload the views while the question is open.
    asked = _answer(monkeypatch, answer, meanwhile=lambda: main._mod_scan_finished(None))
    _row(main.config_view, "Warmth").set_value("1")
    main._reload_packs(select_id=other.id)
    main._reload_views()
    app.processEvents()
    assert len(asked) == 1
    assert main.current_pack_id() == (other.id if moved else first)
    assert main.config_view.has_changes() is not moved
    assert main.config_view._config_dir == main._config_dir(main.current_pack_id())
    assert _settings(path)["Warmth"].value == saved


def test_cancel_keeps_the_window_open(editor, monkeypatch) -> None:
    _app, main, _path, _other, _running = editor
    _answer(monkeypatch, "Cancel")
    _row(main.config_view, "Warmth").set_value("1")
    assert not main.close()
    assert main.isVisible()


def test_edit_config_opens_the_mods_settings(editor, manager, monkeypatch) -> None:
    _app, main, path, _other, _running = editor
    _file(path.parent, "[A]\nx = 1\n", "aaa.cfg")
    main.config_view.set_owners({"com.example.stoves": "com.example.stoves", "aaa": "aaa"})
    main.tabs.setCurrentWidget(main.pack_view)
    main._edit_mod_config("com.example.stoves")
    assert main.tabs.currentWidget() is main.config_view
    assert {row.setting.file for row in main.config_view._rows} == {path.name}
    messages: list[str] = []
    monkeypatch.setattr("sailwind_mod_sync.ui.main_window.QMessageBox.information", lambda *args: messages.append(args[2]))
    main._edit_mod_config("com.example.unknown")
    assert messages


def test_copying_to_another_pack(editor, manager, monkeypatch, pump_until) -> None:
    from sailwind_mod_sync.ui import main_window as module

    app, main, path, other, _running = editor
    target = _file(main._config_dir(other.id), SAMPLE.replace("Smoke = false", "Smoke = true"))
    labels: list[str] = []

    class Chooser(module.CopySettingsDialog):
        def exec(self):
            from PySide6.QtCore import Qt

            assert not self.copy_button.isEnabled()
            for row in range(self.packs.topLevelItemCount()):
                item = self.packs.topLevelItem(row)
                labels.append((item.text(0), item.text(1)))
                item.setCheckState(0, Qt.CheckState.Checked)
            assert self.copy_button.isEnabled()
            return True

    monkeypatch.setattr(module, "CopySettingsDialog", Chooser)
    main.config_view.mods.setCurrentRow(1)
    main.config_view.copy_button.click()
    pump_until(app, lambda: not main._busy and target.read_bytes() == path.read_bytes())
    assert ("Other", "1 to change") in labels
    assert target.read_bytes() == path.read_bytes()


def test_rows_never_open_as_separate_windows(editor) -> None:
    from PySide6.QtCore import QEvent, QObject

    app, main, _path, _other, _running = editor
    shown: list[str] = []

    class Watcher(QObject):
        def eventFilter(self, watched, event):  # noqa: N802
            if event.type() == QEvent.Type.Show and watched.isWidgetType() and watched.isWindow():
                shown.append(type(watched).__name__)
            return False

    watcher = Watcher()
    app.installEventFilter(watcher)
    try:
        main.config_view._show_settings()
        app.processEvents()
    finally:
        app.removeEventFilter(watcher)
    assert main.config_view._rows and not shown


def test_long_lists_load_as_they_are_scrolled(editor, pump_until) -> None:
    app, main, path, _other, _running = editor
    view = main.config_view
    _file(path.parent, "[Many]\n" + "".join(f"## Words\ns{n} = {n}\n" for n in range(300)), "many.cfg")
    view.set_owners({"com.example.stoves": "com.example.stoves", "many": "many"})
    for _ in range(30):
        app.processEvents()
    assert view._next < 200
    bar = view.scroll.verticalScrollBar()

    def at_end() -> bool:
        bar.setValue(bar.maximum())
        return view._next == len(view._items)

    pump_until(app, at_end, 10)
    assert len(view._rows) == 305


def test_a_failed_save_keeps_the_changes_for_another_try(editor, monkeypatch) -> None:
    _app, main, path, _other, _running = editor
    warnings: list[str] = []
    monkeypatch.setattr("sailwind_mod_sync.ui.config_view.QMessageBox.warning", lambda *args: warnings.append(args[2]))
    view = main.config_view
    _row(view, "Warmth").set_value("1")
    real = Path.read_bytes

    def locked(self):
        if self.name == path.name:
            raise PermissionError("in use")
        return real(self)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", locked)
        assert not view.save()
    assert warnings and view.has_changes()
    assert view.save()
    assert _settings(path)["Warmth"].value == "1"


def test_copy_uses_the_saved_values_on_disk(editor) -> None:
    _app, main, path, _other, _running = editor
    view = main.config_view
    view.copy_requested.disconnect()
    copied: list = []
    view.copy_requested.connect(lambda settings, _checked: copied.append({s.name: s.value for s in settings}))
    path.write_bytes(path.read_bytes().replace(b"Warmth = 0.50", b"Warmth = 1.75"))
    view._copy_one((path.name, "Heat", "Warmth"))
    view._copy_shown()
    assert [values["Warmth"] for values in copied] == ["1.75", "1.75"]


def test_right_click_copy_waits_for_unsaved_changes(editor) -> None:
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QMenu

    _app, main, _path, _other, _running = editor
    view = main.config_view
    for edited in (False, True):
        if edited:
            _row(view, "Warmth").set_value("1")
        view._show_menu(_row(view, "Smoke").setting, QPoint(0, 0))
        menu = view.findChildren(QMenu)[-1]
        assert menu.actions()[0].isEnabled() is not edited
        menu.close()


def test_duplicate_asks_before_copying_the_pack(editor, manager, monkeypatch) -> None:
    _app, main, _path, _other, _running = editor
    monkeypatch.setattr("sailwind_mod_sync.ui.main_window.QInputDialog.getText", lambda *a, **k: ("Twin", True))
    asked = _answer(monkeypatch, "Save")
    _row(main.config_view, "Warmth").set_value("1")
    main._duplicate_pack()
    twin = next(pack for pack in manager.packs.list_packs() if pack.name == "Twin")
    assert len(asked) == 1
    assert _settings(main._config_dir(twin.id) / "com.example.stoves.cfg")["Warmth"].value == "1"


def test_copy_reports_packs_that_share_a_name(editor, monkeypatch) -> None:
    from sailwind_mod_sync.packs.config_files import CopyResult

    _app, main, _path, _other, _running = editor
    warnings: list[str] = []
    monkeypatch.setattr("sailwind_mod_sync.ui.main_window.QMessageBox.warning", lambda *args: warnings.append(args[2]))
    main._settings_copied([("Other", CopyResult(failed=["a.cfg: in use"])), ("Other", CopyResult(changed=2))])
    assert warnings == ["Other: a.cfg: in use"]
    assert "2 changed in Other" in main.statusBar().currentMessage()


def test_only_mods_in_the_pack_are_shown(editor, manager, pump_until) -> None:
    app, main, path, _other, _running = editor
    view = main.config_view
    old = SAMPLE.replace("com.example.stoves", "com.example.oldname")
    _file(path.parent, old, "com.example.oldname.cfg")
    _file(path.parent, "[Logging]\nEnabled = true\n", "BepInEx.cfg")
    view.refresh()
    assert {file.path.name for file in view.files()} == {path.name, "BepInEx.cfg"}

    # Adding a mod shows its settings; removing one hides them and leaves its file alone.
    pack_id = main.current_pack_id()
    manager.packs.upsert_mod(pack_id, PinnedMod(guid="com.example.OldName", version="1.0.0"))
    main._reload_views()
    pump_until(app, lambda: len(view.files()) == 3)
    manager.packs.remove_mod(pack_id, "com.example.stoves")
    main._reload_views()
    pump_until(app, lambda: len(view.files()) == 2)
    assert {file.path.name for file in view.files()} == {"com.example.oldname.cfg", "BepInEx.cfg"}
    assert path.exists()


def test_edit_config_waits_for_the_packs_mods_to_be_read(editor, pump_until) -> None:
    app, main, path, _other, _running = editor
    main.tabs.setCurrentWidget(main.pack_view)
    main.config_view._owners = None
    main.config_view._stamp = None
    main._edit_mod_config("com.example.stoves")
    assert main.tabs.currentWidget() is main.config_view and not main.config_view._rows
    main._reload_views()
    pump_until(app, lambda: main.config_view.mods.currentRow() == 1)
    assert {row.setting.file for row in main.config_view._rows} == {path.name}

    # Going to another tab while waiting drops the request.
    main._reload_views()
    main._edit_mod_config("com.example.stoves")
    main.tabs.setCurrentWidget(main.catalog_view)
    pump_until(app, lambda: _read(main) and not main._edit_when_ready)
    assert main.tabs.currentWidget() is main.catalog_view


def test_the_title_names_the_mod_being_looked_at(editor, pump_until) -> None:
    app, main, path, _other, _running = editor
    view = main.config_view
    _file(path.parent, "[A]\n" + "".join(f"s{n} = {n}\n" for n in range(40)), "zzz.cfg")
    view.set_owners({"com.example.stoves": "com.example.stoves", "zzz": "zzz"})
    assert view.mod_title.name == "Better Stoves 2"
    bar = view.scroll.verticalScrollBar()

    def at_end() -> bool:
        bar.setValue(bar.maximum())
        return view._next == len(view._items) and view.mod_title.name == "zzz"

    pump_until(app, at_end)
    assert view.mod_title.name == "zzz"
    bar.setValue(0)
    assert view.mod_title.name == "Better Stoves 2"


def test_settings_an_older_version_left_behind_are_hidden_but_kept(editor) -> None:
    _app, main, path, _other, _running = editor
    view = main.config_view
    assert "Leftover" not in {row.setting.name for row in view._rows}
    _row(view, "Warmth").set_value("1")
    assert view.save()
    assert _settings(path)["Leftover"].value == "3"


def test_installed_mods_keep_their_settings_after_the_cache_is_cleared(editor, manager, pump_until) -> None:
    from plugin_metadata_fixture import managed_dll

    app, main, path, _other, _running = editor
    pack_id = main.current_pack_id()
    folder = manager.packs.plugins_dir(pack_id) / "Fishing"
    folder.mkdir(parents=True)
    (folder / "Fishing.dll").write_bytes(managed_dll((("com.example.fishing", "Fishing", "1.0.0"),)))
    manager.packs.upsert_mod(pack_id, PinnedMod(guid="com.example82.fishing", version="1.0.0", plugin_folders=["Fishing"]))
    _file(path.parent, SAMPLE.replace("com.example.stoves", "com.example.fishing"), "com.example.fishing.cfg")
    main._reload_views()
    pump_until(app, lambda: len(main.config_view.files()) == 2)
    assert main.config_view.show_mod("com.example82.fishing")
    assert {row.setting.file for row in main.config_view._rows} == {"com.example.fishing.cfg"}


def test_a_failed_read_keeps_the_settings_shown(editor) -> None:
    _app, main, path, _other, _running = editor
    _row(main.config_view, "Warmth").set_value("1")
    main._pack_plugins_read(main.current_pack_id(), None)
    assert main.config_view.has_changes() and [file.path.name for file in main.config_view.files()] == [path.name]


def _two_mods(app, main, path) -> None:
    _file(path.parent, "".join(f"[Part {part}]\n" + "".join(f"s{n} = {n}\n" for n in range(20)) for part in "AB"), "zzz.cfg")
    main.config_view.set_owners({"com.example.stoves": "com.example.stoves", "zzz": "zzz"})
    _load_all(main.config_view)
    app.processEvents()


def _load_all(view) -> None:
    while view._next < len(view._items):
        view._add_rows()


def _click(app, title) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    QTest.mouseClick(title, Qt.MouseButton.LeftButton)
    for _ in range(5):
        app.processEvents()


def test_mods_and_sections_collapse(editor) -> None:
    app, main, path, _other, _running = editor
    view = main.config_view
    _two_mods(app, main, path)
    everything = len(view._rows)
    _row(view, "Warmth").set_value("1")

    _click(app, view._titles[(path.name, "Heat")])
    assert {"Warmth", "Smoke"}.isdisjoint(row.setting.name for row in view._rows) and _row(view, "Tint")
    # The bar above the list stands for the first mod.
    _click(app, view.mod_title)
    assert {row.setting.file for row in view._rows} == {"zzz.cfg"}
    assert view.mod_title.text() == "▸  Better Stoves 2"
    assert view.has_changes() and len(view._shown) == everything

    # A search looks inside collapsed mods, and they are still collapsed afterwards.
    view.search.setText("warmth")
    view._filter()
    assert [row.setting.name for row in view._rows] == ["Warmth"]
    view.search.clear()
    view._filter()
    assert {row.setting.file for row in view._rows} == {"zzz.cfg"}
    _click(app, view.mod_title)
    _click(app, view._titles[(path.name, "Heat")])
    _load_all(view)
    assert len(view._rows) == everything and _row(view, "Warmth")._value == "1"


def test_collapse_all_and_one_mod(editor) -> None:
    app, main, path, _other, _running = editor
    view = main.config_view
    _two_mods(app, main, path)
    view.fold_button.click()
    assert not view._rows and view.fold_button.text() == "Expand all"
    # Choosing a mod shows its settings even when it is collapsed among the others.
    view.mods.setCurrentRow(1)
    assert view._rows and view.mod_title.text() == "Better Stoves 2" and view.fold_button.isHidden()
    view.mods.setCurrentRow(0)
    view.fold_button.click()
    _load_all(view)
    assert len(view._titles) == 6 and view.fold_button.text() == "Collapse all"


def test_a_clicked_title_stays_where_it_is(editor) -> None:
    app, main, path, _other, _running = editor
    view = main.config_view
    _two_mods(app, main, path)
    bar = view.scroll.verticalScrollBar()
    key = ("zzz.cfg", "Part A")
    bar.setValue(view._titles[key].y() - 100)
    app.processEvents()
    _click(app, view._titles[key])
    assert view._titles[key].y() - bar.value() == 100
    _click(app, view._titles[key])
    assert view._titles[key].y() - bar.value() == 100
    # Collapsing a mod from the bar above the list, partway through its settings, keeps that mod in view.
    bar.setValue(view._titles[key].y() + 300)
    assert view.mod_title.name == "zzz"
    _click(app, view.mod_title)
    title = view._titles[("zzz.cfg",)]
    assert title.y() + title.height() >= bar.value() and title.y() < bar.value() + view.scroll.viewport().height()


def test_titles_keep_their_colors_in_a_window_that_is_not_selected(editor) -> None:
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication

    app, main, _path, _other, _running = editor
    original = QApplication.palette()
    palette = QPalette(original)
    for role in (QPalette.ColorRole.Highlight, QPalette.ColorRole.Accent):
        palette.setColor(QPalette.ColorGroup.Active, role, QColor("#123456"))
        palette.setColor(QPalette.ColorGroup.Inactive, role, palette.color(QPalette.ColorRole.Window))
    try:
        app.setPalette(palette)
        app.processEvents()
        view = main.config_view
        for title, role in ((view.mod_title, QPalette.ColorRole.Highlight),
                            (next(t for key, t in view._titles.items() if len(key) == 2), QPalette.ColorRole.Accent)):
            assert title.palette().color(QPalette.ColorGroup.Inactive, role).name() == "#123456"
    finally:
        app.setPalette(original)


def test_saving_and_discarding_keep_the_place_in_the_list(editor) -> None:
    app, main, path, _other, _running = editor
    view = main.config_view
    _two_mods(app, main, path)
    bar = view.scroll.verticalScrollBar()
    for finish in (view.save, view.discard):
        place = bar.maximum() // 2
        bar.setValue(place)
        row = next(row for row in view._rows if row.setting.name == "s3")
        row.set_value(row._value + "0")
        finish()
        app.processEvents()
        assert bar.value() == place
        _load_all(view)
        app.processEvents()


def test_every_collapsed_mod_is_listed_without_a_scroll_bar(editor, pump_until) -> None:
    app, main, path, _other, _running = editor
    view = main.config_view
    names = [f"mod{number:02}" for number in range(60)]
    for name in names:
        _file(path.parent, "[Main]\na = 1\n", f"{name}.cfg")
    main.resize(1000, 4000)
    main.show()
    view.set_owners({name: name for name in names})
    app.processEvents()
    view.fold_button.click()
    pump_until(app, lambda: view._next == len(view._items))
    assert len(view._titles) == 60 and not view.scroll.verticalScrollBar().maximum()


def test_a_section_in_two_places_is_shown_once(editor) -> None:
    app, main, path, _other, _running = editor
    view = main.config_view
    _file(path.parent, "[S]\na = 1\n[T]\nb = 1\n[S]\nc = 1\n", "twice.cfg")
    view.set_owners({"twice": "twice"})
    app.processEvents()
    assert [row.setting.name for row in view._rows] == ["a", "c", "b"]
    _click(app, view._titles[("twice.cfg", "S")])
    assert [row.setting.name for row in view._rows] == ["b"]


def test_clicking_a_title_just_after_clearing_a_search(editor) -> None:
    app, main, path, _other, _running = editor
    view = main.config_view
    _two_mods(app, main, path)
    view._toggle_fold(("zzz.cfg",))
    view.search.setText("s1")
    view._search_timer.stop()
    view._filter()
    view.search.clear()
    view._toggle_fold(("zzz.cfg", "Part A"))
    _load_all(view)
    assert {row.setting.file for row in view._rows} == {path.name}


def test_double_click_folds_one_mod_and_expand_all_opens_sections(editor) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app, main, path, _other, _running = editor
    view = main.config_view
    _two_mods(app, main, path)
    everything = len(view._items)
    clicks = []
    view.mod_title.clicked.connect(lambda: clicks.append(1))
    # What a real double-click sends: press, release, double-click, release.
    QTest.mouseClick(view.mod_title, Qt.MouseButton.LeftButton)
    QTest.mouseDClick(view.mod_title, Qt.MouseButton.LeftButton)
    QTest.mouseRelease(view.mod_title, Qt.MouseButton.LeftButton)
    app.processEvents()
    assert len(clicks) == 1

    view._folds = {("zzz.cfg", "Part A")}
    view._show_settings()
    view.fold_button.click()
    view.fold_button.click()
    assert not view._folds and len(view._items) == everything


def test_saving_through_a_link_keeps_the_link(tmp_path) -> None:
    shared = _file(tmp_path / "shared")
    link = tmp_path / "pack.cfg"
    try:
        link.symlink_to(shared)
    except OSError:
        pytest.skip("links can't be created here")
    write_values(link, {("Heat", "Warmth"): "1"})
    assert link.is_symlink() and "Warmth = 1" in shared.read_text(encoding="utf-8")


def test_copying_right_after_typing_a_search_offers_what_it_finds(editor) -> None:
    _app, main, _path, _other, _running = editor
    view = main.config_view
    asked = []
    view.copy_requested.disconnect()
    view.copy_requested.connect(lambda settings, chosen: asked.append(([s.name for s in settings], chosen)))
    view.search.setText("warmth")
    view.copy_button.click()
    assert asked == [(["Warmth"], True)]


def test_edits_to_a_removed_mod_are_reported(editor) -> None:
    _app, main, _path, _other, _running = editor
    view = main.config_view
    _row(view, "Warmth").set_value("1")
    view.set_owners({})
    assert not view.has_changes()
    assert main.statusBar().currentMessage() == "Dropped 1 unsaved change to settings no longer in this pack"


@pytest.mark.parametrize("name, value, other, same", [("Warmth", "0.50", "2", "0.5"), ("Tint", "FF8800FF", "00000000", "ff8800ff")])
def test_changing_a_setting_back_leaves_nothing_to_save(editor, name, value, other, same) -> None:
    _app, main, path, _other, _running = editor
    view = main.config_view
    assert _row(view, name).setting.value == value
    before = path.read_bytes()
    _row(view, name).set_value(other)
    assert view.has_changes()
    _row(view, name).set_value(same)
    assert not view.has_changes() and "•" not in _row(view, name).name.text()

    # The same goes when the file changes to match the edit.
    _row(view, name).set_value(other)
    view._pending = {key: (setting, same) for key, (setting, _value) in view._pending.items()}
    view._stamp = None
    view.refresh()
    assert not view.has_changes() and path.read_bytes() == before
