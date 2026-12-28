from __future__ import annotations

import json
import logging
from dataclasses import replace
from functools import lru_cache

from sailwind_mod_sync.catalog.github import canonicalize_repo_url
from sailwind_mod_sync.fileutil import atomic_write_json
from sailwind_mod_sync.models import CatalogEntry, catalog_mod_name, guid_family, version_id
from sailwind_mod_sync.paths import AppPaths

log = logging.getLogger(__name__)


def load_custom_catalog(paths: AppPaths) -> list[CatalogEntry]:
    path = paths.custom_catalog_file
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    entries: list[CatalogEntry] = []
    for item in data:
        entry = _entry_from_dict(item)
        if entry is not None:
            entries.extend(_split_multi_mod_entry(entry))
    return entries


def save_custom_catalog(paths: AppPaths, entries: list[CatalogEntry]) -> None:
    atomic_write_json(paths.custom_catalog_file, [_entry_to_dict(entry) for entry in entries])


def upsert_custom_entry(entries: list[CatalogEntry], incoming: CatalogEntry) -> list[CatalogEntry]:
    """Return ``entries`` with the entries of the same mod and repository as ``incoming`` replaced by it."""
    out: list[CatalogEntry] = []
    replaced = False
    incoming_guids = set(incoming.guids) | {incoming.primary_guid}
    incoming_repo = repo_key(incoming.repo)
    for entry in entries:
        overlap = incoming_guids & (set(entry.guids) | {entry.primary_guid})
        if overlap and repo_key(entry.repo) == incoming_repo:
            out.append(incoming)
            replaced = True
        else:
            out.append(entry)
    if not replaced:
        out.append(incoming)
    return out


def remove_custom_entry(entries: list[CatalogEntry], guid: str, repo: str = "") -> list[CatalogEntry]:
    """Return ``entries`` without those of ``guid``; with ``repo``, only those published from it are removed."""
    wanted = (guid or "").strip()
    return [
        entry
        for entry in entries
        if (wanted not in entry.guids and entry.primary_guid != wanted)
        or (repo and not same_repo(entry.repo, repo))
    ]


def overlay_entries(
    base: list[CatalogEntry],
    extra: list[CatalogEntry],
    *,
    mark_custom: bool = False,
) -> list[CatalogEntry]:
    """Return ``base`` plus the parts of ``extra`` it does not cover, sorted by name.

    A mod is covered when ``base`` lists it from the same repository; an ``extra`` entry without a repository
    is covered by any entry of its mod. Added entries of mods that ``base`` lists from another repository are
    marked ``alternate``. Entries of ``extra`` are copied, so the caller's lists stay unchanged.
    """
    sources = {(guid, repo_key(entry.repo)) for entry in base for guid in entry.guids}
    guids = {guid for guid, _ in sources}
    added: list[CatalogEntry] = []
    for entry in extra:
        repo = repo_key(entry.repo)
        leftover = [guid for guid in entry.guids if (guid, repo) not in sources and (repo or guid not in guids)]
        if not leftover:
            continue
        added.append(
            replace(
                entry,
                guids=leftover,
                primary_guid=entry.primary_guid if entry.primary_guid in leftover else leftover[0],
                custom=entry.custom or mark_custom,
                alternate=entry.alternate or any(guid in guids for guid in leftover),
            )
        )
        sources.update((guid, repo) for guid in leftover)
        guids.update(leftover)
    combined = list(base) + added
    combined.sort(key=lambda item: item.name.lower())
    return combined


def merge_with_custom(mvc: list[CatalogEntry], custom: list[CatalogEntry]) -> list[CatalogEntry]:
    return overlay_entries(mvc, custom, mark_custom=True)


def same_repo(left: str, right: str) -> bool:
    return repo_key(left) == repo_key(right) and bool(repo_key(left))


def source_key(entry: CatalogEntry) -> str:
    """Return a key that identifies ``entry`` by its mod and repository."""
    return f"{entry.primary_guid}|{repo_key(entry.repo)}"


def hidden_key(guid: str, repo: str = "") -> str:
    """Return the hidden-mods key of ``guid`` from ``repo``, or the bare GUID that covers all its sources."""
    return f"{guid}|{repo_key(repo)}" if repo_key(repo) else guid


def is_hidden(entry: CatalogEntry, hidden: set[str]) -> bool:
    """Return whether ``hidden`` hides ``entry``: by its own source key, or by a bare GUID of the mod."""
    if not hidden or entry.custom:
        return False
    if source_key(entry) in hidden:
        return True
    guids = {key.casefold() for key in hidden if "|" not in key}
    return any(guid.casefold() in guids for guid in entry.guids)


@lru_cache(maxsize=4096)
def repo_key(repo: str) -> str:
    """Return the canonical lower-case form of ``repo`` used to compare repositories, or "" when it is blank."""
    text = (repo or "").strip().rstrip("/")
    if not text:
        return ""
    try:
        text = canonicalize_repo_url(text)
    except ValueError:
        pass
    return text.lower()


def _entry_from_dict(data: object) -> CatalogEntry | None:
    if not isinstance(data, dict):
        return None
    repo = str(data.get("repo") or "").strip()
    guids_raw = data.get("guids") or []
    if not isinstance(guids_raw, list):
        guids_raw = []
    guids = [str(item).strip() for item in guids_raw if str(item).strip()]
    primary = str(data.get("primary_guid") or "").strip() or (guids[0] if guids else "")
    if not primary:
        return None
    if primary not in guids:
        guids.insert(0, primary)
    raw = data.get("latest_raw")
    raw_text = None if raw is None else str(raw).strip()
    version = version_id(raw_text or str(data.get("latest_version") or ""))
    name = (
        str(data.get("name") or "").strip()
        or repo.rstrip("/").split("/")[-1]
        or catalog_mod_name(primary)
    )
    folders_raw = data.get("plugin_folders") or []
    if not isinstance(folders_raw, list):
        folders_raw = []
    folders = [str(item).strip() for item in folders_raw if str(item).strip()]
    try:
        download_size = max(0, int(data.get("download_size") or 0))
    except (TypeError, ValueError):
        download_size = 0
    return CatalogEntry(
        repo=repo,
        guids=guids,
        primary_guid=primary,
        name=name,
        latest_raw=raw_text,
        published_at=str(data.get("published_at") or ""),
        download_size=download_size,
        latest_version=version,
        available=bool(version),
        custom=True,
        plugin_folders=folders,
    )


def _entry_to_dict(entry: CatalogEntry) -> dict:
    return {
        "repo": entry.repo,
        "guids": list(entry.guids),
        "primary_guid": entry.primary_guid,
        "name": entry.name,
        "latest_raw": entry.latest_raw,
        "published_at": entry.published_at,
        **({"download_size": int(entry.download_size)} if entry.download_size > 0 else {}),
        "latest_version": entry.latest_version,
        "plugin_folders": list(entry.plugin_folders),
    }


def _split_multi_mod_entry(entry: CatalogEntry) -> list[CatalogEntry]:
    groups: dict[str, list[str]] = {}
    for guid in entry.guids:
        groups.setdefault(guid_family(guid), []).append(guid)
    if len(groups) <= 1:
        return [entry]
    split: list[CatalogEntry] = []
    for guids in groups.values():
        primary = guids[0]
        if entry.primary_guid in guids:
            primary = entry.primary_guid
        split.append(
            CatalogEntry(
                repo=entry.repo,
                guids=list(guids),
                primary_guid=primary,
                name=catalog_mod_name(primary),
                latest_raw=entry.latest_raw,
                published_at=entry.published_at,
                download_size=entry.download_size,
                latest_version=entry.latest_version,
                available=entry.available,
                custom=True,
                plugin_folders=[],
            )
        )
    return split
