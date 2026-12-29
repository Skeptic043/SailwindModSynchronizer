"""Read declared BepInEx identity without loading or executing input assemblies."""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

import dnfile
from dnfile.mdtable import MemberRefRow, MethodDefRow, TypeDefRow, TypeRefRow

MAX_DLL_BYTES = 32 * 1024 * 1024
MAX_ATTRIBUTE_BYTES = 64 * 1024
MAX_METADATA_ROWS = 1_000_000


@dataclass(frozen=True)
class PluginDependency:
    guid: str
    hard: bool
    minimum_version: str = ""


@dataclass(frozen=True)
class PluginMetadata:
    guid: str
    name: str
    version: str
    dependencies: tuple[PluginDependency, ...] = ()
    incompatibilities: tuple[str, ...] = ()
    dll: Path | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class MetadataResult:
    status: Literal["plugin", "managed-helper", "native", "unsupported"]
    plugins: tuple[PluginMetadata, ...] = ()
    read_failed: bool = False


def _compressed_uint(data: bytes, offset: int) -> tuple[int, int]:
    if offset >= len(data):
        raise ValueError("Truncated compressed integer")
    first = data[offset]
    if first < 0x80:
        return first, offset + 1
    count = 2 if first < 0xC0 else 4 if first < 0xE0 else 0
    if not count or offset + count > len(data):
        raise ValueError("Invalid compressed integer")
    value = first & (0x3F if count == 2 else 0x1F)
    for byte in data[offset + 1:offset + count]:
        value = (value << 8) | byte
    return value, offset + count


def _identity(blob: bytes) -> PluginMetadata:
    # ECMA-335 II.23.3: prolog, three SerStrings, zero named arguments.
    if len(blob) > MAX_ATTRIBUTE_BYTES or blob[:2] != b"\x01\x00":
        raise ValueError("Unsupported plugin attribute")
    offset = 2
    values: list[str] = []
    for _ in range(3):
        size, offset = _compressed_uint(blob, offset)
        end = offset + size
        if end > len(blob):
            raise ValueError("Truncated plugin attribute")
        values.append(blob[offset:end].decode("utf-8", errors="strict"))
        offset = end
    if blob[offset:] != b"\x00\x00":
        raise ValueError("Unsupported named plugin arguments")
    guid, name, version = values
    if not guid.strip() or not name.strip():
        raise ValueError("Empty plugin identity")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version):
        raise ValueError("Invalid BepInEx version")
    if any(int(part) > 2147483647 for part in version.split(".")):
        raise ValueError("Invalid BepInEx version")
    return PluginMetadata(guid, name, version)


# BepInEx DependencyFlags: HardDependency = 1, SoftDependency = 2.
_HARD_DEPENDENCY = 1


def _ser_strings(blob: bytes, count: int, tail: int = 0) -> tuple[list[str | None], bytes]:
    """Decode ``count`` SerStrings after the prolog and return them with the ``tail`` bytes that follow."""
    if blob[:2] != b"\x01\x00":
        raise ValueError("Unsupported attribute prolog")
    offset = 2
    values: list[str | None] = []
    for _ in range(count):
        if offset < len(blob) and blob[offset] == 0xFF:
            values.append(None)
            offset += 1
            continue
        size, offset = _compressed_uint(blob, offset)
        if offset + size > len(blob):
            raise ValueError("Truncated attribute string")
        values.append(blob[offset:offset + size].decode("utf-8", errors="strict"))
        offset += size
    rest = blob[offset:offset + tail]
    if len(rest) != tail or blob[offset + tail:] != b"\x00\x00":
        raise ValueError("Unsupported attribute arguments")
    return values, rest


def _dependency(signature: bytes, blob: bytes) -> PluginDependency | None:
    """Decode either BepInDependency constructor, or None for a shape this reader doesn't know."""
    if len(blob) > MAX_ATTRIBUTE_BYTES:
        return None
    try:
        if signature == b"\x20\x02\x01\x0e\x0e":  # (string guid, string minimumVersion): always hard.
            (guid, minimum), _ = _ser_strings(blob, 2)
            return PluginDependency(guid, True, minimum or "") if guid else None
        if signature.startswith(b"\x20\x02\x01\x0e\x11"):  # (string guid, DependencyFlags flags)
            (guid,), flags = _ser_strings(blob, 1, tail=4)
            if not guid:
                return None
            # BepInEx treats a dependency as hard whenever the HardDependency bit is set.
            return PluginDependency(guid, bool(int.from_bytes(flags, "little") & _HARD_DEPENDENCY))
    except ValueError:
        return None
    return None


def _incompatibility(signature: bytes, blob: bytes) -> str | None:
    if signature != b"\x20\x01\x01\x0e" or len(blob) > MAX_ATTRIBUTE_BYTES:
        return None
    try:
        (guid,), _ = _ser_strings(blob, 1)
    except ValueError:
        return None
    return guid or None


def folder_plugins(folder: Path) -> list[PluginMetadata]:
    """Return the plugins every DLL under ``folder`` declares."""
    return scan_folder(folder)[0]


def scan_folder(folder: Path, dlls: list[Path] | None = None) -> tuple[list[PluginMetadata], bool]:
    """Keep readable declarations but never cache a partial inventory."""
    plugins = []
    complete = folder.is_dir()
    if complete:
        if dlls is None:
            dlls = sorted(folder.rglob("*.dll"))
        for dll in dlls:
            result = read_plugin_metadata(dll)
            if result.read_failed:
                complete = False
            plugins.extend(replace(plugin, dll=dll) for plugin in result.plugins)
    return plugins, complete


def outside_dependencies(plugins: list[PluginMetadata]) -> list[PluginDependency]:
    """Return what ``plugins`` depend on that isn't one of them, such as the other mods a download needs."""
    own = {plugin.guid for plugin in plugins}
    return [dependency for plugin in plugins for dependency in plugin.dependencies if dependency.guid not in own]


def read_plugin_metadata(path: Path) -> MetadataResult:
    """Return declared type attributes, or a bounded classification for fallback.

    No external assembly resolution is needed for normal BepInPlugin attributes.
    A valid managed DLL without that attribute is support code, not a guessed mod.
    Multiple identities are returned intact for the caller to report ambiguity.
    """
    pe = None
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_DLL_BYTES + 1)
        if len(data) > MAX_DLL_BYTES:
            return MetadataResult("unsupported")
        pe = dnfile.dnPE(data=data, fast_load=True, clr_lazy_load=True)
        directories = pe.OPTIONAL_HEADER.DATA_DIRECTORY
        if len(directories) <= 14:
            return MetadataResult("unsupported")
        if directories[14].VirtualAddress == 0:
            return MetadataResult("native")
        pe.parse_data_directories(directories=[14])
        if pe.net is None or pe.net.mdtables is None:
            return MetadataResult("unsupported")
        tables = pe.net.mdtables
        if any(table.num_rows > MAX_METADATA_ROWS for table in tables.tables_list):
            return MetadataResult("unsupported")
        if tables.TypeDef is None:
            return MetadataResult("unsupported")
        attributes = tables.CustomAttribute
        if attributes is None:
            return MetadataResult("managed-helper")
        plugins: list[tuple[int, PluginMetadata]] = []
        dependencies: dict[int, list[PluginDependency]] = {}
        incompatibilities: dict[int, list[str]] = {}
        method_owners: dict[int, TypeDefRow] | None = None
        for attribute in attributes.rows:
            parent = attribute.Parent.row
            if parent is None:
                return MetadataResult("unsupported")
            if not isinstance(parent, TypeDefRow):
                continue
            constructor = attribute.Type.row
            if isinstance(constructor, MemberRefRow):
                declaring_type = constructor.Class.row
            elif isinstance(constructor, MethodDefRow):
                if method_owners is None:
                    method_owners = {id(method.row): owner for owner in tables.TypeDef.rows for method in owner.MethodList}
                declaring_type = method_owners.get(id(constructor))
            else:
                return MetadataResult("unsupported")
            if not isinstance(declaring_type, (TypeRefRow, TypeDefRow)):
                return MetadataResult("unsupported")
            name = (str(declaring_type.TypeNamespace), str(declaring_type.TypeName))
            if name == ("BepInEx", "BepInDependency"):
                # A dependency this reader can't decode is left out; it never hides the plugin itself.
                found = _dependency(constructor.Signature.value, attribute.Value.value)
                if found is not None:
                    dependencies.setdefault(id(parent), []).append(found)
                continue
            if name == ("BepInEx", "BepInIncompatibility"):
                found = _incompatibility(constructor.Signature.value, attribute.Value.value)
                if found is not None:
                    incompatibilities.setdefault(id(parent), []).append(found)
                continue
            if name != ("BepInEx", "BepInPlugin"):
                continue
            # HASTHIS, 3 parameters, void return, three System.String arguments.
            if str(constructor.Name) != ".ctor" or constructor.Signature.value != b"\x20\x03\x01\x0e\x0e\x0e":
                return MetadataResult("unsupported")
            plugins.append((id(parent), _identity(attribute.Value.value)))
        found_plugins = tuple(
            replace(
                plugin,
                dependencies=tuple(dependencies.get(owner, ())),
                incompatibilities=tuple(incompatibilities.get(owner, ())),
            )
            for owner, plugin in plugins
        )
        return MetadataResult("plugin", found_plugins) if found_plugins else MetadataResult("managed-helper")
    except OSError:
        return MetadataResult("unsupported", read_failed=True)
    except (ValueError, TypeError, AttributeError, IndexError, KeyError,
            OverflowError, struct.error, dnfile.PEFormatError, dnfile.errors.dnFormatError):
        return MetadataResult("unsupported")
    finally:
        if pe is not None:
            pe.close()
