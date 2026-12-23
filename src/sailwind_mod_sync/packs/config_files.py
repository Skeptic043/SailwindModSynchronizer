"""Read and edit the BepInEx ``.cfg`` files in a pack without touching anything but the edited values."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sailwind_mod_sync.fileutil import atomic_write_bytes

Key = tuple[str, str]

_LINE = re.compile(r"[^\r\n]*(?:\r\n|\n|\r|$)")
_PLUGIN = re.compile(r"## Settings file was created by plugin (.+?)(?: v?\d[\w.+-]*)?$")
_GUID = re.compile(r"## Plugin GUID:\s*(\S+)$")
_RANGE = re.compile(r"# Acceptable value range: From (\S+) to (\S+)$")
_INTEGER_LIMITS = {
    "SByte": (-(2**7), 2**7 - 1), "Byte": (0, 2**8 - 1),
    "Int16": (-(2**15), 2**15 - 1), "UInt16": (0, 2**16 - 1),
    "Int32": (-(2**31), 2**31 - 1), "UInt32": (0, 2**32 - 1),
    "Int64": (-(2**63), 2**63 - 1), "UInt64": (0, 2**64 - 1),
}
_DECIMAL_TYPES = {"Single", "Double", "Decimal"}


@dataclass(frozen=True)
class Setting:
    file: str
    section: str
    name: str
    value: str
    description: str = ""
    type_name: str = ""
    default: str | None = None
    choices: tuple[str, ...] = ()
    flags: bool = False
    low: str = ""
    high: str = ""
    comments: tuple[str, ...] = ()

    @property
    def key(self) -> Key:
        return self.section, self.name

    @property
    def is_number(self) -> bool:
        return not self.choices and (self.type_name in _INTEGER_LIMITS or self.type_name in _DECIMAL_TYPES)

    @property
    def is_integer(self) -> bool:
        return self.type_name in _INTEGER_LIMITS

    def limits(self) -> tuple[Decimal | None, Decimal | None]:
        low, high = _number(self.low), _number(self.high)
        smallest, largest = _INTEGER_LIMITS.get(self.type_name, (None, None))
        return (
            low if low is not None or smallest is None else Decimal(smallest),
            high if high is not None or largest is None else Decimal(largest),
        )

    def same(self, left: str, right: str) -> bool:
        """True when BepInEx would read ``left`` and ``right`` as the same value."""
        if self.is_number:
            numbers = _number(left), _number(right)
            if None not in numbers:
                return numbers[0] == numbers[1]
        if self.type_name in ("Boolean", "Color"):
            return left.lower() == right.lower()
        return left == right

    def differs_from_default(self, value: str) -> bool:
        return self.default is not None and not self.same(value, self.default)

    def problem(self, value: str) -> str:
        """Why ``value`` can't be saved, or an empty string."""
        if self.is_number:
            number = _number(value)
            if number is None or (self.is_integer and not re.fullmatch(r"[+-]?\d+", value)):
                return "Enter a whole number" if self.is_integer else "Enter a number, such as 0.5"
            low, high = self.limits()
            if low is not None and number < low or high is not None and number > high:
                return f"Enter a number from {self.low or low} to {self.high or high}"
        if self.type_name == "Color" and not re.fullmatch(r"[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?", value):
            return "Enter a color such as FF8800FF"
        if self.flags and value != self.default and not re.fullmatch(r"-?\d+", value):
            known = {choice.casefold() for choice in self.choices}
            if any(part.strip().casefold() not in known for part in value.split(",")):
                return f"Use one or more of: {', '.join(self.choices)}"
        return ""


@dataclass
class ConfigFile:
    path: Path
    name: str
    guid: str = ""
    settings: list[Setting] = field(default_factory=list)
    error: str = ""


def _number(text: str) -> Decimal | None:
    try:
        number = Decimal(text) if text.isascii() and "_" not in text else None
    except InvalidOperation:
        return None
    return number if number is not None and number.is_finite() else None


def _lines(text: str) -> list[str]:
    """Split like .NET does, keeping line endings; ``str.splitlines`` also splits on characters a value may hold."""
    return [line for line in _LINE.findall(text) if line]


def _section(line: str) -> str | None:
    return line[1:-1] if line.startswith("[") and line.endswith("]") else None


def _decode(data: bytes) -> str:
    # The byte order mark stays in the text, so writing the text back keeps it.
    return data.decode("utf-8")


def _entries(text: str):
    """Yield ``(line index, section, name, value, comments)`` for each setting, reading lines as BepInEx does."""
    section = ""
    comments: list[str] = []
    for index, raw in enumerate(_lines(text)):
        line = raw.lstrip("\ufeff").strip()
        if line.startswith("#"):
            comments.append(line)
            continue
        found = _section(line)
        if found is not None:
            section, comments = found, []
        elif "=" in line:
            name, value = line.split("=", 1)
            yield index, section, name.strip(), value.strip(), tuple(comments)
            comments = []


def _setting(file: str, section: str, name: str, value: str, comments: tuple[str, ...]) -> Setting:
    description: list[str] = []
    details: dict = {}
    for line in comments:
        if line.startswith("##"):
            description.append(line[2:].strip())
        elif line.startswith("# Setting type:"):
            details["type_name"] = line.split(":", 1)[1].strip()
        elif line.startswith("# Default value:"):
            details["default"] = line.split(":", 1)[1].strip()
        elif line.startswith("# Acceptable values:"):
            details["choices"] = tuple(part.strip() for part in line.split(":", 1)[1].split(",") if part.strip())
        elif line.startswith("# Multiple values can be set"):
            details["flags"] = True
        elif match := _RANGE.match(line):
            details["low"], details["high"] = match.groups()
    return Setting(file, section, name, value, "\n".join(description).strip(), comments=comments, **details)


def parse_config(path: Path, text: str) -> ConfigFile:
    config = ConfigFile(path, "BepInEx" if path.name.lower() == "bepinex.cfg" else path.stem)
    for line in _lines(text)[:5]:
        line = line.lstrip("\ufeff").strip()
        if match := _PLUGIN.match(line):
            config.name = match[1]
        elif match := _GUID.match(line):
            config.guid = match[1]
    # BepInEx keeps the last of two settings with the same name.
    settings = {
        (section, name): _setting(path.name, section, name, value, comments)
        for _index, section, name, value, comments in _entries(text)
    }
    config.settings = list(settings.values())
    return config


def read_config(path: Path) -> ConfigFile:
    try:
        return parse_config(path, _decode(path.read_bytes()))
    except (OSError, UnicodeDecodeError) as exc:
        return ConfigFile(path, path.stem, error=str(exc))


def read_configs(config_dir: Path) -> list[ConfigFile]:
    """Read the mod settings files in ``config_dir``; files in subfolders belong to the mods that made them."""
    if not config_dir.is_dir():
        return []
    files = [read_config(path) for path in config_dir.iterdir() if path.suffix.lower() == ".cfg" and path.is_file()]
    return sorted((file for file in files if file.settings or file.error), key=lambda file: file.name.lower())


def without_leftovers(config: ConfigFile) -> ConfigFile:
    """Leave out settings the mod no longer has: BepInEx keeps their values, but writes no type for them."""
    used = [setting for setting in config.settings if setting.type_name]
    return replace(config, settings=used) if used else config


def write_values(path: Path, values: Mapping[Key, str], add: Iterable[Setting] = ()) -> None:
    """Set ``values`` in the file as it is now, leaving every other line alone.

    A setting the file doesn't have is added from ``add``, or refused when it isn't there either.
    """
    text = _decode(path.read_bytes()) if path.exists() else ""
    lines = _lines(text)
    found = {(section, name): index for index, section, name, _value, _comments in _entries(text)}
    extra = {setting.key: setting for setting in add}
    missing = [key for key in values if key not in found]
    unknown = [name for section, name in missing if (section, name) not in extra]
    if unknown:
        raise ValueError(f"{path.name} no longer has {', '.join(unknown)}")
    for key, value in values.items():
        if "\n" in value or "\r" in value:
            raise ValueError(f"{key[1]} must stay on one line")
        if key in found:
            raw = lines[found[key]]
            body = raw.rstrip("\r\n")
            before, after = body.split("=", 1)
            gap = after[: len(after) - len(after.lstrip())] or " "
            lines[found[key]] = f"{before}={gap}{value}{raw[len(body):]}"
    if missing:
        newline = "\r\n" if not text or "\r\n" in text else "\n"
        _insert(lines, [(extra[key], values[key]) for key in missing], newline)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Packs can share a file through a link; write to the file itself so they still do.
    atomic_write_bytes(path.resolve(), "".join(lines).encode("utf-8"))


def _insert(lines: list[str], settings: list[tuple[Setting, str]], newline: str) -> None:
    for setting, value in settings:
        block = [newline, *(comment + newline for comment in setting.comments), f"{setting.name} = {value}{newline}"]
        end = None
        inside = setting.section == ""
        for index, raw in enumerate(lines):
            found = _section(raw.lstrip("\ufeff").strip())
            if found is not None:
                if inside:
                    end = index
                    break
                inside = found == setting.section
        if end is not None:
            lines[end:end] = [*block[1:], newline]
            continue
        if lines and not lines[-1].endswith(("\r", "\n")):
            lines[-1] += newline
        if not inside:
            lines.extend([newline] if lines else [])
            lines.append(f"[{setting.section}]{newline}")
        lines.extend(block)


@dataclass
class CopyResult:
    changed: int = 0
    failed: list[str] = field(default_factory=list)


def plan_copy(config_dir: Path, settings: Iterable[Setting], has_mod: Callable[[str], bool]):
    """Return ``({file: [settings to write]}, [files left out])`` for copying ``settings`` into ``config_dir``.

    Settings that already have the same value there are left out of the first part. A mod in the pack that has
    no settings file yet gets one: BepInEx picks the values up the first time the mod runs. Files of mods the pack
    doesn't have are left out, even when an old settings file is still there.
    """
    by_file: dict[str, list[Setting]] = {}
    for setting in settings:
        by_file.setdefault(setting.file, []).append(setting)
    writes: dict[str, list[Setting]] = {}
    skipped: list[str] = []
    for file, wanted in by_file.items():
        path = config_dir / file
        if not has_mod(file):
            skipped.append(file)
            continue
        if not path.exists():
            current: dict[Key, Setting] = {}
        else:
            config = read_config(path)
            if config.error:
                # Left for the write to report, rather than looking like there was nothing to copy.
                writes[file] = wanted
                continue
            current = {setting.key: setting for setting in config.settings}
        differing = [
            setting for setting in wanted
            if setting.key not in current or not current[setting.key].same(current[setting.key].value, setting.value)
        ]
        if differing:
            writes[file] = differing
    return writes, skipped


def copy_settings(config_dir: Path, settings: Iterable[Setting], has_mod: Callable[[str], bool]) -> CopyResult:
    writes, _without = plan_copy(config_dir, settings, has_mod)
    result = CopyResult()
    for file, wanted in writes.items():
        try:
            write_values(config_dir / file, {setting.key: setting.value for setting in wanted}, add=wanted)
        except (OSError, ValueError) as exc:
            result.failed.append(f"{file}: {exc}")
        else:
            result.changed += len(wanted)
    return result
