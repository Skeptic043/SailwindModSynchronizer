from __future__ import annotations

import logging
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from sailwind_mod_sync.catalog.mvc import find_entry
from sailwind_mod_sync.game.plugin_metadata import read_plugin_metadata
from sailwind_mod_sync.library.main_dll import (
    SKIP_GUID_PREFIXES,
    is_generic_folder_name,
    pick_main_dll,
    _tokens,
)
from sailwind_mod_sync.models import CatalogEntry, parse_mod_version, version_parts, version_text

log = logging.getLogger(__name__)

LOAD_RE = re.compile(r"Loading \[(.+?) (\d+(?:\.\d+){1,3})\]")
LOG_GUID_RE = re.compile(r"Plugin ([A-Za-z0-9_.]+) is loaded")
DLL_GUID_RE = re.compile(
    rb"(?:com|zzz|pr0skynesis|NatoriusG|DogEggz|dogeggz)\.[A-Za-z0-9_.]{2,80}"
)
LOOSE_GUID_RE = re.compile(rb"[A-Za-z][A-Za-z0-9_]{1,40}(?:\.[A-Za-z0-9_]{1,40}){1,6}")
DLL_VERSION_RE = re.compile(rb"(?:\d+\.){1,3}\d+")
SKIP_DLL_HINTS = ("bridge", "facepunch", "scripthandler")
_VERSION_SUFFIX = re.compile(r"[-_ ]v?\d+(?:\.\d+){0,3}$", re.IGNORECASE)
AUTO_MATCH_SCORE = 60
AUTO_MATCH_EXACT = 80
AUTO_MATCH_MARGIN = 15
# Discovery names plugins whose DLL declares no GUID with this prefix.
GUESSED_GUID_PREFIX = "local."
SUGGEST_SCORE = 12


class AmbiguousPluginError(ValueError):
    """A file or folder declares more than one plugin and cannot be one mod."""

    def __init__(
        self,
        message: str,
        *,
        candidates: tuple[DiscoveredPlugin, ...] = (),
        unit_name: str = "",
    ) -> None:
        super().__init__(message)
        self.candidates = candidates
        self.unit_name = unit_name


@dataclass
class DiscoveredPlugin:
    name: str
    guid: str
    version: str
    version_raw: str
    plugin_paths: list[Path]
    repo: str = ""
    source: str = ""
    declared_identity: bool = False
    declared_version: bool = False
    plugin_folder: str = ""


@dataclass(frozen=True)
class _DeclaredGroup:
    guid: str
    name: str
    version: str
    version_authoritative: bool


@dataclass(frozen=True)
class PluginScanResult:
    discovered: tuple[DiscoveredPlugin, ...]
    skipped_plugins: tuple[str, ...] = ()
    skipped_errors: tuple[AmbiguousPluginError, ...] = ()


def _dll_files(folder: Path) -> list[Path]:
    """The DLLs under ``folder`` in name order, so every platform sees them in the same order."""
    return sorted(folder.rglob("*.dll"), key=lambda path: str(path).lower())


def scan_plugins_dir(
    plugins_dir: Path,
    catalog: list[CatalogEntry] | None = None,
    log_path: Path | None = None,
    hints: tuple[str, ...] = (),
) -> PluginScanResult:
    catalog = catalog or []
    log_versions = parse_load_versions(log_path) if log_path and log_path.exists() else {}
    log_guids = parse_log_guids(log_path) if log_path and log_path.exists() else {}
    discovered: list[DiscoveredPlugin] = []
    skipped: list[str] = []
    skipped_errors: list[AmbiguousPluginError] = []
    if not plugins_dir.is_dir():
        return PluginScanResult(())
    for child in sorted(plugins_dir.iterdir(), key=lambda p: p.name.lower()):
        if child.name.startswith("."):
            continue
        if child.is_dir():
            dlls = _dll_files(child)
            if not dlls:
                continue
            name = child.name
        elif child.suffix.lower() == ".dll":
            name = child.stem
            dlls = [child]
        else:
            continue
        try:
            unit = _from_unit(name, [child], dlls, catalog, log_versions, log_guids, hints=hints)
        except AmbiguousPluginError as exc:
            log.warning("Skipping %s", exc)
            skipped.append(str(exc))
            skipped_errors.append(exc)
            continue
        if unit:
            discovered.append(unit)
    return PluginScanResult(tuple(discovered), tuple(skipped), tuple(skipped_errors))


def inspect_left_out_folder(folder: Path) -> tuple[DiscoveredPlugin | None, bool]:
    """Return the mod a plugin folder declares, if it is clear, and whether the folder only holds support DLLs."""
    dlls = _dll_files(folder)
    statuses = {read_plugin_metadata(dll).status for dll in dlls}
    if statuses and statuses <= {"managed-helper", "native"}:
        return None, True
    try:
        unit = _from_unit(folder.name, [folder], dlls, [], {}, {})
    except AmbiguousPluginError as exc:
        log.warning("Cannot tell which mod %s is: %s", folder.name, exc)
        return None, False
    return (unit if unit is not None and unit.declared_identity else None), False


def discover_local_file(
    path: Path,
    catalog: list[CatalogEntry] | None = None,
    hints: tuple[str, ...] = (),
    *, for_catalog: bool = False,
) -> list[DiscoveredPlugin]:
    catalog = catalog or []
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    suffix = path.suffix.lower()
    if suffix == ".dll":
        try:
            unit = _from_unit(path.stem, [path], [path], catalog, {}, {},
                              loose_guid=True, hints=hints)
        except AmbiguousPluginError as exc:
            for candidate in exc.candidates:
                _refine_local_identity(candidate, path)
            raise
        if unit is None:
            return []
        _refine_local_identity(unit, path)
        unit.plugin_folder = path.stem
        return [unit]
    if suffix == ".zip":
        return _discover_zip(path, catalog, hints=hints, for_catalog=for_catalog)
    raise ValueError(f"Unsupported file type: {path.suffix}. Use a .dll or .zip.")


def parse_load_versions(log_path: Path) -> dict[str, str]:
    text = log_path.read_text(encoding="utf-8", errors="ignore")
    versions: dict[str, str] = {}
    for match in LOAD_RE.finditer(text):
        versions[match.group(1)] = match.group(2)
    return versions


def parse_log_guids(log_path: Path) -> dict[str, str]:
    text = log_path.read_text(encoding="utf-8", errors="ignore")
    found: dict[str, str] = {}
    for match in LOG_GUID_RE.finditer(text):
        guid = match.group(1)
        found[_norm(guid.split(".")[-1])] = guid
    return found


def extract_guids(dll_path: Path, *, loose: bool = False) -> list[str]:
    try:
        data = dll_path.read_bytes()
    except OSError:
        return []
    seen: list[str] = []
    for match in DLL_GUID_RE.finditer(data):
        guid = match.group(0).decode("ascii", errors="ignore")
        if guid not in seen:
            seen.append(guid)
    if loose:
        for guid in _loose_guids(data):
            if guid not in seen:
                seen.append(guid)
    return seen


def _group_declared_plugins(inspected: list[tuple[Path, object]], unit_name: str) -> list[_DeclaredGroup]:
    by_guid: dict[str, list[tuple[Path, object]]] = {}
    for dll, result in inspected:
        for plugin in result.plugins:
            by_guid.setdefault(plugin.guid, []).append((dll, plugin))
    grouped: list[_DeclaredGroup] = []
    for guid, items in by_guid.items():
        assemblies = list(dict.fromkeys(dll for dll, _ in items))
        if len(assemblies) > 1:
            names = ", ".join(dll.name for dll in assemblies)
            raise AmbiguousPluginError(
                f"Duplicate plugin GUID {guid} found across multiple assemblies in {unit_name}: {names}.",
                unit_name=unit_name,
            )
        versions = list(dict.fromkeys(plugin.version for _, plugin in items))
        names = list(dict.fromkeys(plugin.name for _, plugin in items))
        if len(names) > 1:
            log.warning(
                "Plugin %s in %s declares multiple names (%s); using %s",
                guid,
                assemblies[0].name,
                ", ".join(names),
                names[0],
            )
        if len(versions) > 1:
            log.warning(
                "Plugin %s in %s declares conflicting versions (%s); ignoring declared version",
                guid,
                assemblies[0].name,
                ", ".join(versions),
            )
            grouped.append(_DeclaredGroup(guid=guid, name=names[0], version="", version_authoritative=False))
        else:
            grouped.append(_DeclaredGroup(guid=guid, name=names[0], version=versions[0], version_authoritative=True))
    return grouped


def _discovered_from_group(
    group: _DeclaredGroup,
    unit_name: str,
    paths: list[Path],
    catalog: list[CatalogEntry],
    log_versions: dict[str, str],
) -> DiscoveredPlugin:
    # Catalog associates a download source, never changes declared identity.
    entry = find_entry(catalog, group.guid)
    if group.version_authoritative:
        version = group.version
    else:
        version = _match_log_version(group.name, group.guid, log_versions) or _match_log_version(unit_name, group.guid, log_versions) or "0.0.0"
    return DiscoveredPlugin(
        name=group.name,
        guid=group.guid,
        version=version,
        version_raw=version,
        plugin_paths=list(paths),
        repo=entry.repo if entry else "",
        source=str(paths[0]),
        declared_identity=True,
        declared_version=group.version_authoritative,
    )


def _from_unit(
    name: str,
    paths: list[Path],
    dlls: list[Path],
    catalog: list[CatalogEntry],
    log_versions: dict[str, str],
    log_guids: dict[str, str],
    loose_guid: bool = False,
    hints: tuple[str, ...] = (),
) -> DiscoveredPlugin | None:
    inspected = [(dll, read_plugin_metadata(dll)) for dll in dlls]
    grouped = _group_declared_plugins(inspected, name)
    plugin = _primary_plugin(grouped, name, hints)
    if len(grouped) > 1 and plugin is None:
        identities = ", ".join(f"{item.name} ({item.guid})" for item in grouped)
        candidates = tuple(_discovered_from_group(item, name, paths, catalog, log_versions) for item in grouped)
        raise AmbiguousPluginError(
            f"Multiple plugin identities found in {name}: {identities}. "
            "Import a package containing one plugin per file or folder.",
            candidates=candidates,
            unit_name=name,
        )
    if plugin is not None:
        return _discovered_from_group(plugin, name, paths, catalog, log_versions)
    dlls = [dll for dll, result in inspected if result.status == "unsupported"]
    if not dlls:
        return None
    main_dlls = [path for path in dlls if not _skip_dll(path)]
    search_dlls = main_dlls or dlls
    all_hints = (name,) + hints if name else hints
    main_dll = pick_main_dll(search_dlls, hints=all_hints)
    dll_key = _norm(main_dll.stem) if main_dll else ""
    candidates: list[str] = []
    for dll in search_dlls:
        for guid in extract_guids(dll, loose=loose_guid):
            if guid not in candidates:
                candidates.append(guid)
    guid = _pick_guid(name, dll_key, candidates, catalog, log_guids)
    if not guid:
        guid = f"local.{_norm(name)}"
    guid, entry = apply_catalog_identity(name, guid, catalog)
    if is_generic_folder_name(name) and main_dll:
        name = main_dll.stem
    version = (
        _match_log_version(name, guid, log_versions)
        or "0.0.0"
    )
    return DiscoveredPlugin(
        name=name,
        guid=guid,
        version=version,
        version_raw=version if not version.startswith("v") else version,
        plugin_paths=paths,
        repo=entry.repo if entry else "",
        source=str(paths[0]),
    )


def _pick_guid(
    name: str,
    dll_key: str,
    candidates: list[str],
    catalog: list[CatalogEntry],
    log_guids: dict[str, str],
) -> str:
    name_key = _norm(name)
    log_guid = log_guids.get(name_key)
    if log_guid:
        return log_guid
    if not candidates:
        clear = clear_catalog_match(rank_catalog_matches(name, "", catalog))
        return clear.primary_guid if clear else ""

    def score(guid: str) -> int:
        guid_key = _norm(guid)
        tail = _norm(guid.split(".")[-1])
        points = 0
        if name_key and name_key in guid_key:
            points += 50
        if dll_key and dll_key in guid_key:
            points += 40
        if len(tail) >= 4 and (tail == name_key or tail in name_key or name_key in tail):
            points += 30
        if len(tail) >= 4 and (tail == dll_key or tail in dll_key or dll_key in tail):
            points += 20
        if tail in {"mod", "plugin", "core"}:
            points -= 8
        if find_entry(catalog, guid) and points >= 30:
            points += 10
        return points

    pool = [g for g in candidates if DLL_GUID_RE.match(g.encode("ascii", errors="ignore"))]
    if not pool:
        pool = candidates
    return max(pool, key=score)


def _match_log_version(name: str, guid: str, log_versions: dict[str, str]) -> str | None:
    name_tokens = _tokens(name)
    best: tuple[int, str] | None = None
    for log_name, version in log_versions.items():
        if _norm(log_name) == _norm(name) or _norm(log_name) == _norm(guid.split(".")[-1]):
            return version
        log_tokens = _tokens(log_name)
        if not name_tokens or not log_tokens:
            continue
        overlap = name_tokens & log_tokens
        if not overlap:
            continue
        score = len(overlap) * 10
        if name_tokens <= log_tokens:
            score += 25
        if log_tokens <= name_tokens:
            score += 5
        score -= abs(len(log_tokens) - len(name_tokens))
        if best is None or score > best[0]:
            best = (score, version)
    if best and best[0] >= 20:
        return best[1]
    return None


def apply_catalog_identity(
    name: str,
    guid: str,
    catalog: list[CatalogEntry],
) -> tuple[str, CatalogEntry | None]:
    entry = find_entry(catalog, guid)
    if entry is not None:
        return guid, entry
    ranked = rank_catalog_matches(name, guid, catalog)
    if not ranked:
        return guid, None
    score, matched = ranked[0]
    second = ranked[1][0] if len(ranked) > 1 else 0
    if second and score - second < AUTO_MATCH_MARGIN:
        return guid, None
    local = is_guessed_guid(guid)
    if score >= AUTO_MATCH_EXACT or (local and score >= AUTO_MATCH_SCORE):
        if guid in matched.guids or guid == matched.primary_guid:
            return guid, matched
        if local:
            return matched.primary_guid, matched
        return guid, None
    return guid, None


def is_guessed_guid(guid: str) -> bool:
    return guid.lower().startswith(GUESSED_GUID_PREFIX)


def declares_guid(folder: Path, guid: str) -> bool:
    """Return whether a DLL in ``folder`` declares ``guid`` in its BepInPlugin metadata.

    Without DLLs to read, a GUID counts as declared unless discovery guessed it.
    """
    dlls = _dll_files(folder) if folder.is_dir() else []
    if not dlls:
        return not is_guessed_guid(guid)
    return any(plugin.guid == guid for dll in dlls for plugin in read_plugin_metadata(dll).plugins)


def clear_catalog_match(ranked: list[tuple[int, CatalogEntry]]) -> CatalogEntry | None:
    """Return the top entry of ``rank_catalog_matches`` when it is an exact match well ahead of the next one."""
    if not ranked or ranked[0][0] < AUTO_MATCH_EXACT:
        return None
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < AUTO_MATCH_MARGIN:
        return None
    return ranked[0][1]


def rank_catalog_matches(
    name: str,
    guid: str,
    catalog: list[CatalogEntry],
    extra_names: list[str] | None = None,
) -> list[tuple[int, CatalogEntry]]:
    scored: list[tuple[int, CatalogEntry]] = []
    for entry in catalog:
        points = _catalog_match_score(name, guid, entry, extra_names)
        if points >= SUGGEST_SCORE:
            scored.append((points, entry))
    scored.sort(key=lambda item: (-item[0], item[1].name.lower()))
    return scored


def _catalog_match_score(
    name: str,
    guid: str,
    entry: CatalogEntry,
    extra_names: list[str] | None,
) -> int:
    if guid in entry.guids or guid == entry.primary_guid:
        return 100
    labels = [name, *(extra_names or [])]
    repo_key = _norm(entry.name)
    repo_slug = _norm(entry.repo.rstrip("/").split("/")[-1])
    tails = [_norm(item.split(".")[-1]) for item in entry.guids]
    tails.append(_norm(entry.primary_guid.split(".")[-1]))
    catalog_tokens = _tokens(entry.name) | _tokens(repo_slug)
    for item in entry.guids:
        catalog_tokens |= _tokens(item.split(".")[-1])
    guid_tail = _norm(guid.split(".")[-1]) if guid else ""
    points = 0
    if guid_tail and len(guid_tail) >= 4 and guid_tail in tails:
        points = max(points, 70)
    for raw in labels:
        key = _norm(raw)
        if not key:
            continue
        if key == repo_key or key == repo_slug:
            points = max(points, 85)
        if key in tails:
            points = max(points, 80)
        for tail in tails:
            if len(tail) >= 4 and tail != key and (tail in key or key in tail):
                points = max(points, 45)
        name_tokens = _tokens(raw)
        overlap = name_tokens & catalog_tokens
        if overlap:
            token_score = len(overlap) * 12
            if name_tokens and name_tokens <= catalog_tokens:
                token_score += 20
            if len(name_tokens) >= 2 and name_tokens <= catalog_tokens:
                token_score = max(token_score, 75)
            points = max(points, token_score)
    return points


def _label_keys(label: str) -> set[str]:
    text = (label or "").strip()
    if not text:
        return set()
    variants = [text]
    if "/" in text:
        tail = text.rstrip("/").rsplit("/", 1)[-1]
        if tail:
            variants.append(tail)
    keys: set[str] = set()
    for item in variants:
        base = re.sub(r"\.(?:zip|dll)$", "", item, flags=re.IGNORECASE)
        keys.add(_norm(base))
        stripped = _VERSION_SUFFIX.sub("", base).strip(" -_")
        if stripped:
            keys.add(_norm(stripped))
    return {key for key in keys if key}


def _plugin_keys(plugin) -> set[str]:
    tail = plugin.guid.rsplit(".", 1)[-1]
    return {key for key in (_norm(plugin.name), _norm(tail)) if key}


def _primary_plugin(declared, name: str, hints: tuple[str, ...]):
    """The plugin this folder is, when several plugins share one package.

    A package such as Dangerous Waters ships companion plugins in the same folder.
    The folder or archive name picks the mod those companions belong to. With no
    single match, the package stays ambiguous.
    """
    if len(declared) == 1:
        return declared[0]
    if not declared:
        return None
    labels: set[str] = set()
    for label in (name, *hints):
        labels |= _label_keys(label)
    matches = [plugin for plugin in declared if _plugin_keys(plugin) & labels]
    if len(matches) == 1:
        return matches[0]
    named: set[int] = set()
    for label in (name, *hints):
        named |= _named_in_label(declared, label)
    return declared[named.pop()] if len(named) == 1 else None


def _named_in_label(declared, label: str) -> set[int]:
    """Return the indexes of the plugins whose whole name appears in ``label``, such as Puffin in Puffin-Bundle-0.6.1.

    A name inside a longer one doesn't count: Better-Sails-Bundle names Better Sails, not Sails.
    """
    base = re.sub(r"\.(?:zip|dll)$", "", label, flags=re.IGNORECASE)
    words = [word for word in re.split(r"[^a-z0-9]+", base.lower()) if word]
    found = [
        (index, start, end)
        for index, keys in enumerate(map(_plugin_keys, declared))
        for start in range(len(words))
        for end in range(start + 1, len(words) + 1)
        if "".join(words[start:end]) in keys
    ]
    return {
        index for index, start, end in found
        if not any(s <= start and end <= e and e - s > end - start for _, s, e in found)
    }


def _skip_dll(path: Path) -> bool:
    stem = path.stem.lower()
    return any(hint in stem for hint in SKIP_DLL_HINTS)


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _discover_zip(
    path: Path,
    catalog: list[CatalogEntry],
    hints: tuple[str, ...] = (),
    *, for_catalog: bool = False,
) -> list[DiscoveredPlugin]:
    from sailwind_mod_sync.library.extract import (
        NoPluginDlls,
        normalize_plugin_archive,
        _find_bepinex_folders,
        _safe_extract,
        _strip_junk,
        _unwrap_single_root,
    )

    archive_hints = (path.stem,) + hints
    with tempfile.TemporaryDirectory(prefix="sms-import-") as tmp:
        root = Path(tmp) / "extracted"
        if for_catalog:
            # Use the same folder names as installation, including wrapped DLLs and renamed containers.
            try:
                normalize_plugin_archive(path, root)
            except NoPluginDlls:
                return []  # Releases can also contain documentation or assets.
            source = root
        else:
            root.mkdir()
            _safe_extract(path, root)
            _strip_junk(root)
            source = _unwrap_single_root(root)
            plugins, _patchers = _find_bepinex_folders(source)
            source = plugins or source
        scan = scan_plugins_dir(source, catalog=catalog, hints=archive_hints)
        if scan.skipped_plugins:
            if len(scan.skipped_errors) == 1 and not scan.discovered and scan.skipped_errors[0].candidates:
                err = scan.skipped_errors[0]
                for candidate in err.candidates:
                    _refine_local_identity(candidate, path)
                    candidate.plugin_paths = [path]
                    candidate.source = str(path)
                raise AmbiguousPluginError(str(err), candidates=err.candidates, unit_name=err.unit_name)
            raise AmbiguousPluginError("\n\n".join(scan.skipped_plugins))
        found = scan.discovered
        by_guid: dict[str, list[DiscoveredPlugin]] = {}
        for unit in found:
            if unit.declared_identity and unit.guid:
                by_guid.setdefault(unit.guid.casefold(), []).append(unit)
        duplicates = [units for units in by_guid.values() if len(units) > 1]
        if duplicates:
            messages = []
            for units in duplicates:
                sources = ", ".join(item.plugin_paths[0].name if item.plugin_paths else item.name for item in units)
                messages.append(
                    f"Duplicate plugin GUID {units[0].guid} found across multiple assemblies in {path.name}: {sources}."
                )
            raise AmbiguousPluginError("\n\n".join(messages), unit_name=path.name)
        refined: list[DiscoveredPlugin] = []
        for unit in found:
            dlls = []
            for item in unit.plugin_paths:
                if item.is_file() and item.suffix.lower() == ".dll":
                    dlls.append(item)
                elif item.is_dir():
                    dlls.extend(_dll_files(item))
            if dlls:
                extra = _from_unit(unit.name, unit.plugin_paths, dlls, catalog, {}, {},
                                   loose_guid=True, hints=archive_hints)
                if extra:
                    unit.guid = extra.guid
                    unit.repo = extra.repo or unit.repo
            _refine_local_identity(unit, path)
            if for_catalog:
                unit.plugin_folder = unit.plugin_paths[0].name
            unit.plugin_paths = [path]
            unit.source = str(path)
            refined.append(unit)
        return refined


def _refine_local_identity(unit: DiscoveredPlugin, path: Path) -> None:
    if not unit.declared_identity:
        dlls: list[Path] = []
        for item in unit.plugin_paths:
            if item.is_file() and item.suffix.lower() == ".dll":
                dlls.append(item)
            elif item.is_dir():
                dlls.extend(_dll_files(item))
        dll_version = None
        for dll in dlls:
            dll_version = _version_from_dll(dll, unit.guid)
            if dll_version:
                break
        # Words after a file name's version ("-thunderstore", "-test") are not part of it.
        file_parts = version_parts(path.stem)
        chosen = dll_version or (file_parts.core_text if file_parts else None)
        if chosen:
            unit.version = chosen
            unit.version_raw = chosen
    elif not unit.declared_version:
        # Conflicting declared versions in one assembly are not authoritative; use archive/file version if present.
        file_parts = version_parts(path.stem)
        if file_parts and file_parts.core_text:
            unit.version = file_parts.core_text
            unit.version_raw = file_parts.core_text
    prerelease = _file_prerelease(path, unit.version)
    if prerelease:
        unit.version = parse_mod_version(prerelease) or prerelease
        unit.version_raw = prerelease


def _file_prerelease(path: Path, version: str | None) -> str | None:
    """Return the prerelease in a file name such as "BetterDrag-1.4.1-beta.11.zip" when its numbers match ``version``.

    BepInPlugin versions are numbers only, so only the file name can say which prerelease a plugin is.
    """
    text = version_text(path.stem)
    parts = version_parts(text)
    if parts is None or not parts.prerelease:
        return None
    current = version_parts(version)
    return text if current is None or current.same_core(parts) else None


def _loose_guids(data: bytes) -> list[str]:
    found: list[str] = []
    for blob in (data, data.decode("utf-16-le", errors="ignore").encode("ascii", errors="ignore")):
        for match in LOOSE_GUID_RE.finditer(blob):
            guid = match.group(0).decode("ascii", errors="ignore")
            lower = guid.lower()
            if any(lower.startswith(prefix) for prefix in SKIP_GUID_PREFIXES):
                continue
            if guid.count(".") < 1:
                continue
            if guid not in found:
                found.append(guid)
    return found


def _version_from_dll(dll_path: Path, guid: str) -> str | None:
    try:
        data = dll_path.read_bytes()
    except OSError:
        return None
    windows: list[bytes] = []
    guid_ascii = guid.encode("ascii", errors="ignore")
    guid_utf16 = guid.encode("utf-16-le", errors="ignore")
    for needle in (guid_ascii, guid_utf16):
        if not needle:
            continue
        idx = data.find(needle)
        if idx >= 0:
            windows.append(data[idx : idx + 800])
    windows.append(data[:8192])
    for window in windows:
        for match in DLL_VERSION_RE.finditer(window):
            raw = match.group(0).decode("ascii", errors="ignore")
            if raw in {"0.0.0", "0.0.0.0", "1.0.0.0", "4.0.0.0"}:
                continue
            parsed = parse_mod_version(raw)
            if parsed and parsed.count(".") >= 1:
                return parsed
    return None

