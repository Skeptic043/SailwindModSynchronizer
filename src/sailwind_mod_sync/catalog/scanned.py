from __future__ import annotations

import json
from dataclasses import replace

from sailwind_mod_sync.catalog.custom import repo_key
from sailwind_mod_sync.fileutil import atomic_write_json
from sailwind_mod_sync.models import CatalogEntry, is_newer, version_id
from sailwind_mod_sync.paths import AppPaths

ScannedVersions = dict[tuple[str, str], tuple[str, str, str, int]]
"""The release version, newer prerelease, publication time and download size update scans found, keyed by mod GUID and repository key."""


def _parse_size(raw: object) -> int:
    try:
        value = int(raw or 0)
    except (TypeError, ValueError):
        return 0
    return value if value > 0 else 0


def load_scanned_versions(paths: AppPaths) -> ScannedVersions:
    """Return the release versions and prereleases update scans found."""
    try:
        data = json.loads(paths.scanned_versions_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, list):
        return {}
    scanned: ScannedVersions = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        guid = str(item.get("guid") or "").strip()
        repo = repo_key(str(item.get("repo") or ""))
        version = str(item.get("version") or "").strip()
        prerelease = str(item.get("prerelease") or "").strip()
        if guid and repo and version:
            scanned[(guid, repo)] = (
                version,
                prerelease,
                str(item.get("published_at") or ""),
                _parse_size(item.get("download_size")),
            )
    return scanned


def store_scanned_versions(paths: AppPaths, entries: list[CatalogEntry]) -> None:
    """Record the latest versions of ``entries`` as found by an update scan, replacing earlier records of them."""
    scanned = load_scanned_versions(paths)
    for entry in entries:
        if entry.latest_raw:
            scanned[(entry.primary_guid, repo_key(entry.repo))] = (
                entry.latest_raw, entry.prerelease_raw, entry.published_at, max(0, int(entry.download_size or 0)),
            )
    payload = [
        {"guid": guid, "repo": repo, "version": version,
         **({"prerelease": prerelease} if prerelease else {}),
         **({"published_at": published} if published else {}),
         **({"download_size": size} if size > 0 else {})}
        for (guid, repo), (version, prerelease, published, size) in sorted(scanned.items())
    ]
    atomic_write_json(paths.scanned_versions_file, payload)


def apply_scanned_versions(entries: list[CatalogEntry], scanned: ScannedVersions) -> list[CatalogEntry]:
    """Return ``entries`` with the scanned version of each source where the catalog has none or an older one,
    and the scanned prerelease where it is still newer than that version."""
    if not scanned:
        return entries
    return [_with_scanned_version(entry, scanned) for entry in entries]


def _with_scanned_version(entry: CatalogEntry, scanned: ScannedVersions) -> CatalogEntry:
    repo = repo_key(entry.repo)
    found = next((scanned[(guid, repo)] for guid in entry.guids if (guid, repo) in scanned), None)
    if found is None:
        return entry
    raw, prerelease, published, size = found
    if not (entry.available and entry.latest_raw and not is_newer(raw, entry.latest_raw)):
        version = version_id(raw)
        entry = replace(
            entry,
            latest_raw=raw,
            latest_version=version,
            available=bool(version),
            published_at=published,
            download_size=size,
        )
    elif version_id(raw) == version_id(entry.latest_raw):
        updates: dict[str, object] = {}
        if published:
            updates["published_at"] = published
        if size > 0:
            updates["download_size"] = size
        if updates:
            entry = replace(entry, **updates)
    if prerelease and is_newer(prerelease, entry.latest_raw or ""):
        entry = replace(entry, prerelease_raw=prerelease)
    return entry
