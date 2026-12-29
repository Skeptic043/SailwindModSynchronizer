from __future__ import annotations

import logging
import tempfile
import zipfile
from dataclasses import replace
from pathlib import Path

from sailwind_mod_sync.catalog.custom import same_repo
from sailwind_mod_sync.catalog.github import (
    GitHubDownloadError,
    download_release_asset,
    fetch_release,
    github_manual_download_help,
    list_releases,
    pick_release_asset,
    release_version,
    release_version_text,
)
from sailwind_mod_sync.catalog.thunderstore import download_bepinex_pack, latest_bepinex_version
from sailwind_mod_sync.constants import DEFAULT_BEPINEX_VERSION
from sailwind_mod_sync.http_util import HttpClient, ProgressFn
from sailwind_mod_sync.library.archives import RarToolMissing, needs_repack, repack_as_zip
from sailwind_mod_sync.library.extract import ExtractError, normalize_plugin_archive
from sailwind_mod_sync.library.special_mods import (
    FAIL_DOWNLOAD_ASSET,
    FAIL_DOWNLOAD_REPO,
    FAIL_DOWNLOAD_VERSION,
    artifact_needs_refetch,
    is_fail_download_guid,
    known_repo_for,
    release_asset_hints,
)
from sailwind_mod_sync.library.store import LibraryStore, artifact_source
from sailwind_mod_sync.models import ArtifactMeta, Companion

log = logging.getLogger(__name__)


def ensure_mod_artifact(
    store: LibraryStore,
    http: HttpClient,
    *,
    guid: str,
    repo: str,
    version: str | None = None,
    version_raw: str | None = None,
    plugin_folders: list[str] | None = None,
    progress: ProgressFn | None = None,
) -> ArtifactMeta:
    repo = (repo or "").strip() or (known_repo_for(guid) or "")
    log.info("ensure_mod_artifact guid=%s version=%s repo=%s", guid, version, repo)
    if is_fail_download_guid(guid):
        raise GitHubDownloadError(
            github_manual_download_help(
                asset_name=FAIL_DOWNLOAD_ASSET,
                download_url=(
                    f"{FAIL_DOWNLOAD_REPO}/releases/download/v{FAIL_DOWNLOAD_VERSION}/"
                    f"{FAIL_DOWNLOAD_ASSET}"
                ),
                release_url=f"{FAIL_DOWNLOAD_REPO}/releases/tag/v{FAIL_DOWNLOAD_VERSION}",
                repo_url=FAIL_DOWNLOAD_REPO,
                reason="Simulated incomplete download: got 12 of 52428800 bytes.",
            )
        )
    if version:
        key = store.artifact_key(guid, version, repo)
        cached = _reuse_or_filter_cache(store, guid, key, repo, plugin_folders)
        if cached is not None:
            return cached
        sibling = _from_sibling_download(store, guid, key, repo, version, plugin_folders)
        if sibling is not None:
            return sibling
        if artifact_needs_refetch(store, guid, key):
            log.info("Cached %s %s is incomplete; re-fetching official zip", guid, key)

    release = _fetch_needed_release(http, store, repo, version, version_raw, progress)
    remote_version = release_version(release) or version
    if not remote_version:
        raise RuntimeError(f"Could not parse version from {repo} tag {release.tag!r}")

    key = store.artifact_key(guid, remote_version, repo)
    cached = _reuse_or_filter_cache(store, guid, key, repo, plugin_folders)
    if cached is not None:
        log.info("Using cached artifact %s %s after release check", guid, key)
        return cached
    sibling = _from_sibling_download(store, guid, key, repo, remote_version, plugin_folders)
    if sibling is not None:
        return sibling

    repo_name = repo.rstrip("/").split("/")[-1]
    hints = (*release_asset_hints(guid), *(plugin_folders or ()))
    asset = pick_release_asset(release.assets, guid, repo_name, extra_hints=hints)
    log.info("Selected asset %s for %s from %s", asset.name, guid, repo)
    dest_dir = store.mod_dir(guid, key)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / asset.name
    if progress:
        progress(f"Downloading {asset.name}…")
    try:
        download_release_asset(
            http,
            asset,
            dest,
            progress=progress,
            release_url=release.html_url,
            repo_url=repo,
        )
        version_raw = release_version_text(release) or remote_version
        stored_name = asset.name
        if needs_repack(dest):
            # The library keeps zips: a .7z or .rar becomes a .zip of the same files.
            if progress:
                progress(f"Unpacking {asset.name}…")
            archive = dest
            dest = repack_as_zip(archive, archive.with_suffix(".zip"))
            archive.unlink(missing_ok=True)
            stored_name = dest.name
        if asset.name.lower().endswith(".dll"):
            return store.ingest_plugin_paths(
                guid,
                key,
                [dest],
                version_raw=version_raw,
                repo=repo,
                source_url=asset.download_url,
            )
        return store.ingest_mod_zip(
            guid,
            key,
            dest,
            version_raw=version_raw,
            repo=repo,
            source_url=asset.download_url,
            filename=stored_name,
            keep_folders=plugin_folders,
        )
    except (GitHubDownloadError, RarToolMissing):
        # A missing bsdtar isn't a download problem: downloading the file by hand wouldn't help.
        dest.unlink(missing_ok=True)
        raise
    except (zipfile.BadZipFile, ExtractError, OSError) as exc:
        dest.unlink(missing_ok=True)
        raise GitHubDownloadError(
            github_manual_download_help(
                asset_name=asset.name,
                download_url=asset.download_url,
                release_url=release.html_url,
                repo_url=repo,
                reason=str(exc).strip() or type(exc).__name__,
            )
        ) from exc


def ensure_bepinex(
    store: LibraryStore,
    http: HttpClient,
    version: str | None = None,
    progress: ProgressFn | None = None,
) -> tuple[str, Path]:
    resolved = version or DEFAULT_BEPINEX_VERSION
    if version is None:
        if progress:
            progress("Resolving BepInExPack…")
        try:
            resolved = latest_bepinex_version(http)
        except Exception:
            resolved = DEFAULT_BEPINEX_VERSION
    if not store.has_bepinex(resolved):
        log.info("BepInEx %s not in library; downloading", resolved)
        zip_path = store.bepinex_zip_path(resolved)
        download_bepinex_pack(http, zip_path, resolved, progress=progress)
        store.ingest_bepinex_zip(resolved, zip_path)
    else:
        log.info("Using cached BepInEx %s", resolved)
    return resolved, store.bepinex_extracted(resolved)


def _cached_artifact_usable(
    store: LibraryStore,
    guid: str,
    version: str,
    plugin_folders: list[str] | None = None,
) -> bool:
    if not store.has_mod(guid, version) or artifact_needs_refetch(store, guid, version):
        return False
    if not plugin_folders:
        return True
    meta = store.read_mod_meta(guid, version)
    if meta is None:
        return False
    have = {name.lower() for name in meta.plugin_folders}
    want = {name.lower() for name in plugin_folders if name}
    return bool(want) and have == want


def _reuse_or_filter_cache(
    store: LibraryStore,
    guid: str,
    version: str,
    repo: str,
    plugin_folders: list[str] | None,
) -> ArtifactMeta | None:
    if _cached_artifact_usable(store, guid, version, plugin_folders):
        existing = store.read_mod_meta(guid, version)
        if existing:
            log.info("Using cached artifact %s %s", guid, version)
            return existing
    if not plugin_folders or artifact_needs_refetch(store, guid, version):
        return None
    zip_path = store.mod_zip_path(guid, version)
    meta = store.read_mod_meta(guid, version)
    if meta is None or not zip_path.exists() or zip_path.suffix.lower() != ".zip":
        return None
    log.info("Re-extracting %s %s to keep folders %s", guid, version, plugin_folders)
    return store.ingest_mod_zip(
        guid,
        version,
        zip_path,
        version_raw=meta.version_raw,
        repo=repo or meta.repo,
        source_url=meta.source_url,
        filename=meta.filename,
        keep_folders=plugin_folders,
    )


def ensure_companion(
    store: LibraryStore, guid: str, key: str, companion: Companion, *, version: str, version_raw: str, repo: str,
) -> str:
    """Return the library key of ``companion`` from the download of ``guid`` ``key``, adding it to the library if needed.

    It gets a zip of its own folder only, so a large download isn't stored twice.
    """
    own_key = store.artifact_key(companion.guid, version, repo)
    if store.has_mod(companion.guid, own_key):
        return own_key
    meta = store.read_mod_meta(guid, key)
    with tempfile.TemporaryDirectory(prefix="sms-companion-") as tmp:
        root = Path(tmp) / "plugins"
        folders = normalize_plugin_archive(
            store.mod_zip_path(guid, key, meta), root, keep_folders=[companion.folder],
        )
        if folders != [companion.folder]:
            raise ExtractError(f"{companion.folder} is no longer in the download of {guid} {key}")
        log.info("Adding %s %s from the download of %s %s", companion.guid, version, guid, key)
        store.ingest_plugin_paths(
            companion.guid, own_key, [root / companion.folder], version_raw=version_raw, repo=repo,
            source_url=meta.source_url if meta else "",
        )
    return own_key


def _from_sibling_download(
    store: LibraryStore, guid: str, key: str, repo: str, version: str, plugin_folders: list[str] | None,
) -> ArtifactMeta | None:
    """Take ``guid`` from the download of another mod in the same release, when the library has one."""
    if store.has_mod(guid, key):
        return None
    wanted = {name.casefold() for name in plugin_folders or ()}
    for path in store.paths.library_mods.glob("*/*/metadata.json"):
        owner, owner_key = path.parent.parent.name, path.parent.name
        meta = store.read_mod_meta(owner, owner_key)
        if meta is None or meta.version != version or not same_repo(artifact_source(meta), repo):
            continue
        for companion in store.companions(owner, owner_key):
            if companion.guid.casefold() == guid.casefold() and {companion.folder.casefold()} == wanted:
                try:
                    ensure_companion(store, owner, owner_key, replace(companion, guid=guid), version=version,
                                     version_raw=meta.version_raw, repo=repo)
                except (zipfile.BadZipFile, ExtractError, OSError) as exc:
                    log.warning("Could not take %s from the download of %s: %s", guid, owner, exc)
                    return None
                return store.read_mod_meta(guid, key)
    return None


def _fetch_needed_release(http, store, repo, version, version_raw, progress):
    if not version:
        return fetch_release(http, repo, tag=None, paths=store.paths, progress=progress)

    tags: list[str] = []
    if version_raw:
        tags.append(version_raw)
    if not version.lower().startswith("v"):
        tags.append(f"v{version}")
    tags.append(version)
    seen: set[str] = set()
    last_error: Exception | None = None
    for tag in tags:
        if tag in seen:
            continue
        seen.add(tag)
        try:
            return fetch_release(http, repo, tag=tag, paths=store.paths, progress=progress)
        except Exception as exc:
            log.info("No release for %s tag %s: %s", repo, tag, exc)
            last_error = exc

    try:
        for candidate in list_releases(http, repo, limit=50, progress=progress):
            if release_version(candidate) == version:
                log.info("Matched %s version %s to release tag %s", repo, version, candidate.tag)
                return candidate
    except Exception as exc:
        log.info("Could not list releases for %s: %s", repo, exc)
    raise last_error or RuntimeError(f"No GitHub/GitLab release for {repo} {version}")
