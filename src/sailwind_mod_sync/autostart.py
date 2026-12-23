"""Start the app when the user signs in: a Run registry value on Windows, an XDG autostart file on Linux.

The entry itself is the only record of the setting, so the Settings checkboxes always
show what Windows or the desktop will actually do.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from sailwind_mod_sync.constants import APP_NAME
from sailwind_mod_sync.updater import install_dir, on_windows

TRAY_ARG = "--tray"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
LINUX_LAUNCHER = "sailwind-mod-sync"
DESKTOP_FILE = "sailwind-mod-sync.desktop"


def supported() -> bool:
    """Only a built copy has a stable command to start; a source checkout does not. macOS isn't covered yet."""
    return sys.platform != "darwin" and install_dir() is not None


def app_command(*, tray: bool, folder: Path | None = None, windows: bool | None = None) -> list[str]:
    folder = folder or install_dir()
    if folder is None:
        raise RuntimeError("Starting at sign-in needs the built app")
    windows = on_windows() if windows is None else windows
    program = Path(sys.executable).resolve() if windows else folder / LINUX_LAUNCHER
    return [str(program), TRAY_ARG] if tray else [str(program)]


def started_in_tray(argv: list[str]) -> bool:
    return TRAY_ARG in argv[1:]


def read_startup() -> tuple[bool, bool]:
    """(starts at sign-in, starts in the tray)

    An entry counts only when it starts this copy of the app and Windows or the
    desktop has not switched it off, so a moved folder or Task Manager's Disable
    shows as off and ticking the box again writes a fresh entry.
    """
    if not supported():
        return False, False
    command = _read_command()
    if not command or not _same_program(command[0], app_command(tray=False)[0]):
        return False, False
    return True, TRAY_ARG in command[1:]


def set_startup(enabled: bool, *, tray: bool) -> None:
    _write_command(app_command(tray=tray) if enabled else None)


def autostart_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "autostart"


def _same_program(left: str, right: str) -> bool:
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))


def _read_command() -> list[str] | None:
    if on_windows():
        return _read_run_value()
    path = autostart_dir() / DESKTOP_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    command = None
    for line in text.splitlines():
        if line.strip().lower() == "hidden=true":
            return None
        if line.startswith("Exec="):
            command = _parse_desktop_exec(line[len("Exec="):])
    return command


def _write_command(command: list[str] | None) -> None:
    if on_windows():
        _write_run_value(command)
        return
    path = autostart_dir() / DESKTOP_FILE
    if command is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    folder = Path(command[0]).parent
    path.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        f"Exec={_desktop_exec(command)}\n"
        f"Icon={folder / 'icon.png'}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n",
        encoding="utf-8",
    )


def _desktop_exec(command: list[str]) -> str:
    """Quote for a desktop entry's Exec key.

    Exec only understands double quotes, and its value is unescaped as a string
    before the quotes are read, so backslashes are doubled once more and ``%``
    (field codes) is written as ``%%``.
    """
    def quote(arg: str) -> str:
        for char in ("\\", '"', "`", "$"):
            arg = arg.replace(char, "\\" + char)
        return f'"{arg}"'

    value = " ".join(quote(arg) for arg in command)
    return value.replace("\\", "\\\\").replace("%", "%%")


def _parse_desktop_exec(value: str) -> list[str]:
    value = value.replace("\\\\", "\\")
    args: list[str] = []
    current: list[str] = []
    quoted = False
    started = False
    index = 0
    while index < len(value):
        char = value[index]
        if quoted and char == "\\" and index + 1 < len(value):
            current.append(value[index + 1])
            index += 2
            continue
        if char == '"':
            quoted = not quoted
            started = True
        elif char == " " and not quoted:
            if current or started:
                args.append("".join(current))
            current, started = [], False
        else:
            current.append(char)
        index += 1
    if current or started:
        args.append("".join(current))
    return [arg.replace("%%", "%") for arg in args]


def _read_run_value() -> list[str] | None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, APP_NAME)
    except OSError:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_KEY) as key:
            approval, _kind = winreg.QueryValueEx(key, APP_NAME)
    except OSError:
        approval = b""
    # Task Manager's Disable keeps the Run value and marks it here with an odd first byte.
    if isinstance(approval, bytes) and approval and approval[0] & 1:
        return None
    return _split_windows(str(value))


def _write_run_value(command: list[str] | None) -> None:
    import subprocess
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if command is None:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass
            return
        winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(command))
    # Ticking the box again should also undo a Disable from Task Manager.
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, APP_NAME)
    except OSError:
        pass


def _split_windows(value: str) -> list[str]:
    value = value.strip()
    if value.startswith('"'):
        end = value.find('"', 1)
        if end > 0:
            return [value[1:end], *value[end + 1:].split()]
    return value.split()
