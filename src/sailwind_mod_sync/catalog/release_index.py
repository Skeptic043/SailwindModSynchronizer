"""Shared GitHub-hosted release index for fast, tokenless routine update checks."""
from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sailwind_mod_sync.catalog.github import _has_mod_file, _is_mod_file, canonicalize_repo_url
from sailwind_mod_sync.constants import RELEASE_INDEX_URL, RELEASE_INDEX_MAX_AGE_SECONDS
from sailwind_mod_sync.fileutil import atomic_write_json
from sailwind_mod_sync.http_util import HttpClient, HttpError, ProgressFn
from sailwind_mod_sync.models import ReleaseAsset, RemoteRelease
from sailwind_mod_sync.paths import AppPaths

log = logging.getLogger(__name__)

RELEASE_INDEX_SCHEMA_VERSION = 1


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(text: str | None) -> datetime | None:
    raw = (text or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def serialize_release(release: RemoteRelease | None) -> dict[str, Any] | None:
    if release is None:
        return None
    assets = [
        {
            "name": asset.name,
            "download_url": asset.download_url,
            "size": int(asset.size or 0),
        }
        for asset in release.assets
        if _is_mod_file(asset)
    ]
    return {
        "tag": release.tag,
        "name": release.name,
        "html_url": release.html_url,
        "prerelease": bool(release.prerelease),
        "published_at": release.published_at,
        "assets": assets,
    }


def deserialize_release(data: Any) -> RemoteRelease | None:
    if not isinstance(data, dict):
        return None
    raw_assets = data.get("assets")
    assets = [
        ReleaseAsset(
            name=str(item.get("name") or ""),
            download_url=str(item.get("download_url") or ""),
            size=int(item.get("size") or 0),
        )
        for item in (raw_assets if isinstance(raw_assets, list) else [])
        if isinstance(item, dict) and item.get("download_url")
    ]
    tag = str(data.get("tag") or "")
    name = str(data.get("name") or tag)
    if not tag and not name:
        return None
    return RemoteRelease(
        tag=tag,
        name=name,
        assets=assets,
        html_url=str(data.get("html_url") or ""),
        prerelease=bool(data.get("prerelease")),
        published_at=str(data.get("published_at") or ""),
    )


def merge_release_index(
    previous: dict[str, Any] | None,
    scanned: dict[str, tuple[RemoteRelease | None, RemoteRelease | None]],
    catalog_repos: Iterable[str],
    *,
    now: datetime | None = None,
    prune_removed: bool = True,
) -> dict[str, Any]:
    """Merge freshly scanned releases into ``previous``, retaining last-known-good entries on failure."""
    stamp = format_utc(now or utc_now())
    prev_repos = previous.get("repos") if isinstance(previous, dict) and isinstance(previous.get("repos"), dict) else {}
    allowed: set[str] = set()
    for url in catalog_repos:
        try:
            allowed.add(canonicalize_repo_url(url).lower())
        except ValueError:
            continue

    merged: dict[str, Any] = {}
    for key, entry in prev_repos.items():
        norm = str(key).strip().lower()
        if not norm or not isinstance(entry, dict):
            continue
        if prune_removed and allowed and norm not in allowed:
            continue
        merged[norm] = entry

    for key, (stable, prerelease) in scanned.items():
        norm = str(key).strip().lower()
        if not norm:
            continue
        if stable is None:
            continue
        merged[norm] = {
            "checked_at": stamp,
            "stable": serialize_release(stable),
            "prerelease": serialize_release(prerelease),
        }

    return {
        "schema_version": RELEASE_INDEX_SCHEMA_VERSION,
        "generated_at": stamp,
        "repos": dict(sorted(merged.items())),
    }


def load_cached_release_index(paths: AppPaths) -> dict[str, Any] | None:
    if not paths.release_index_file.is_file():
        return None
    try:
        data = json.loads(paths.release_index_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return data if _is_valid_index(data) else None


def fetch_release_index(
    http: HttpClient,
    paths: AppPaths,
    *,
    url: str = RELEASE_INDEX_URL,
    progress: ProgressFn | None = None,
) -> dict[str, Any] | None:
    """Download the shared release index with ETag caching, falling back to cache or None on error."""
    if progress:
        progress("Fetching shared release index…")
    cached = load_cached_release_index(paths)
    etag = None
    if cached is not None and paths.release_index_etag_file.is_file():
        try:
            etag = paths.release_index_etag_file.read_text(encoding="utf-8").strip() or None
        except OSError:
            etag = None
    try:
        data, new_etag, not_modified = http.get_json(url, etag=etag)
    except HttpError as exc:
        log.info("Shared release index unavailable (%s): %s", url, exc)
        return cached
    except Exception as exc:
        log.info("Shared release index fetch failed (%s): %s", url, exc)
        return cached
    if not_modified and cached is not None:
        log.info("Shared release index 304 cache hit")
        return cached
    if not _is_valid_index(data):
        log.warning("Ignoring invalid shared release index payload from %s", url)
        return cached
    atomic_write_json(paths.release_index_file, data)
    if new_etag:
        paths.release_index_etag_file.parent.mkdir(parents=True, exist_ok=True)
        paths.release_index_etag_file.write_text(new_etag, encoding="utf-8")
    return data


def fresh_index_releases(
    index: dict[str, Any] | None,
    repo_urls: Iterable[str],
    *,
    max_age_seconds: int = RELEASE_INDEX_MAX_AGE_SECONDS,
    now: datetime | None = None,
) -> dict[str, tuple[RemoteRelease, RemoteRelease | None]]:
    """Return fresh, usable ``(stable, prerelease)`` entries from ``index`` for ``repo_urls``."""
    if not _is_valid_index(index):
        return {}
    repos = index["repos"]
    reference = now or utc_now()
    found: dict[str, tuple[RemoteRelease, RemoteRelease | None]] = {}
    for url in repo_urls:
        try:
            key = canonicalize_repo_url(url).lower()
        except ValueError:
            continue
        if key in found:
            continue
        entry = repos.get(key)
        if not isinstance(entry, dict):
            continue
        checked_at = parse_utc(entry.get("checked_at"))
        if checked_at is None:
            continue
        age = (reference - checked_at).total_seconds()
        if age > max_age_seconds:
            continue
        stable = deserialize_release(entry.get("stable"))
        if stable is None or not _has_mod_file(stable):
            continue
        prerelease = deserialize_release(entry.get("prerelease"))
        if prerelease is not None and not _has_mod_file(prerelease):
            prerelease = None
        found[key] = (stable, prerelease)
    return found


def _is_valid_index(data: Any) -> bool:
    return (
        isinstance(data, dict)
        and data.get("schema_version") == RELEASE_INDEX_SCHEMA_VERSION
        and isinstance(data.get("repos"), dict)
    )
