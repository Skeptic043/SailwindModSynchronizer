from __future__ import annotations

import json
import os
import logging
import shutil
import tempfile
import threading
import zipfile
from collections.abc import Callable, Collection, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from itertools import chain
from pathlib import Path

from sailwind_mod_sync.catalog.custom import (
    load_custom_catalog,
    hidden_key,
    remove_custom_entry,
    repo_key,
    save_custom_catalog,
    same_repo,
    upsert_custom_entry,
)
from sailwind_mod_sync.catalog.github import (
    batch_latest_releases,
    canonicalize_repo_url,
    download_release_asset,
    fetch_readme,
    fetch_release,
    latest_releases,
    MOD_FILE_SUFFIXES,
    list_releases,
    parse_repo_url,
    pick_release_asset,
    release_download_size,
    release_version,
    release_version_text,
)
from sailwind_mod_sync.catalog.mvc import build_catalog, find_entry, load_cached_catalog, load_shared_catalog, refresh_catalog
from sailwind_mod_sync.catalog.release_index import fetch_release_index, fresh_index_releases
from sailwind_mod_sync.catalog.scanned import store_scanned_versions
from sailwind_mod_sync.config import AppConfig, load_config, save_config
from sailwind_mod_sync.constants import (
    DEFAULT_BEPINEX_VERSION, RELEASE_INDEX_MAX_AGE_SECONDS, REPLACED_FOLDERS_DIR, TOKENLESS_FALLBACK_MAX_REPOS,
    TOKENLESS_INDEX_MAX_AGE_SECONDS,
)
from sailwind_mod_sync.game.backup import BackupResult, RestoreResult, backup_bepinex_folder, inspect_bepinex_zip, restore_bepinex_folder
from sailwind_mod_sync.game.saves import (
    SaveRestoreResult,
    backup_saves_folder,
    default_saves_dir,
    inspect_saves_zip,
    restore_saves_folder,
)
from sailwind_mod_sync.constants import GAME_EXE_NAME
from sailwind_mod_sync.game.bepinex import (
    DOORSTOP_CONFIG, doorstop_config_text, doorstop_installed, install_doorstop, pack_preloader,
    read_doorstop_config, write_doorstop_config,
)
from sailwind_mod_sync.game.wait_window import linux_game_process_running, window_exists_for_image
from sailwind_mod_sync.game.detect import detect_game_path, resolve_game_dir
from sailwind_mod_sync.game.launch import launch_modded, launch_vanilla
from sailwind_mod_sync.fileutil import atomic_write_json, remove_folder, replace_path
from sailwind_mod_sync.game.plugin_metadata import (
    PluginDependency,
    PluginMetadata,
    scan_folder,
    outside_dependencies,
)
from sailwind_mod_sync.game.scan_plugins import (
    AmbiguousPluginError,
    DiscoveredPlugin,
    _primary_plugin,
    declares_guid,
    discover_local_file,
    inspect_left_out_folder,
    is_guessed_guid,
    scan_plugins_dir,
)
from sailwind_mod_sync.game.vr_settings import restore_flat_settings
from sailwind_mod_sync.http_util import HttpClient, HttpError, ProgressFn
from sailwind_mod_sync.library.aliases import load_aliases, save_aliases
from sailwind_mod_sync.library.archives import needs_repack, repack_as_zip
from sailwind_mod_sync.library.download import ensure_bepinex, ensure_companion, ensure_mod_artifact
from sailwind_mod_sync.library.hashing import dir_size
from sailwind_mod_sync.library.name_discovery import record_library_plugin_names
from sailwind_mod_sync.library.extract import ExtractError
from sailwind_mod_sync.library.special_mods import (
    PLAYER_MODEL_GUID,
    artifact_ready,
    is_coop_guid,
    coop_dll_search_path,
    is_mod_active,
    known_repo_for,
    release_asset_hints,
    tied_guids,
    tied_pack_guids,
    unlisted_mod_name,
)
from sailwind_mod_sync.library.store import LibraryStore, artifact_source, key_version, source_matches
from sailwind_mod_sync.logutil import log_duration, setup_logging
from sailwind_mod_sync.models import (
    ArtifactMeta,
    CatalogEntry,
    Companion,
    LibraryEntry,
    ModDetails,
    ModPack,
    PinnedMod,
    RemoteModInfo,
    catalog_mod_name,
    display_mod_name,
    is_newer,
    update_target,
    version_id,
    version_key,
)
from sailwind_mod_sync.packs.dependencies import (
    APPLY,
    DependencyPlan,
    Requirement,
    dependents_of,
    rule_requirements,
)
from sailwind_mod_sync.packs.plugins import PluginInventory, bundled
from sailwind_mod_sync.packs.resolution import Resolution, lost_requirements, satisfies, unmatched_problem
from sailwind_mod_sync.packs.history import (
    PackHistoryEntry,
    load_pack_history,
    record_pack_history_batch,
    rekey_pack_history,
    utc_timestamp,
)
from sailwind_mod_sync.packs.instance import (
    ensure_instance_bepinex,
    sync_pack_patchers,
    sync_pack_plugins,
)
from sailwind_mod_sync.packs.modpack import BulkRollbackError, PackStore
from sailwind_mod_sync.packs.plugin_files import (
    drop_record,
    ConflictResolver,
    FileConflict,
    FilePlan,
    ask_conflicts,
    baseline_from_package,
    load_baselines,
    overlay_kept_files,
    plan_mod_files,
    save_records,
)
from sailwind_mod_sync.packs.share import encode_pack_share, parse_share_text
from sailwind_mod_sync.paths import AppPaths

log = logging.getLogger(__name__)

# Asked with a mod's GUID and the plugin folders in its way that no mod of the pack owns; True moves them aside.
UnownedFolderResolver = Callable[[str, list[str]], bool]
# Asked with what adding a mod still needs: True adds those mods too, False adds the mod alone, None cancels.
DependencyResolver = Callable[[DependencyPlan], "bool | None"]
# Asked with the package name and candidate plugins when a package declares several mods; returns chosen GUID or None.
AmbiguousPluginResolver = Callable[[str, tuple[DiscoveredPlugin, ...]], "str | None"]
# Asked with the pack ID, a mod's GUID and another mod its download includes; True adds that mod to the pack too.
CompanionResolver = Callable[[str, str, Companion], bool]


class ChangeCancelled(Exception):
    """The player cancelled a change when asked; nothing was changed."""


class TokenAuthError(RuntimeError):
    """Raised when a configured GitHub token is rejected (HTTP 401)."""


@dataclass
class CacheClearResult:
    freed_bytes: int
    failures: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class GamePluginImportResult:
    pack: ModPack
    skipped_plugins: tuple[str, ...] = ()


class Manager:
    def __init__(
        self,
        paths: AppPaths | None = None,
        config: AppConfig | None = None,
        http: HttpClient | None = None,
    ) -> None:
        self.paths = paths or AppPaths()
        self.confirm_deferred: Callable[[str, str, str], bool] | None = None
        self.paths.ensure()
        self._setup_logging()
        self.config = config or load_config(self.paths)
        if not self.config.game_path:
            detected = detect_game_path()
            if detected:
                self.config.game_path = str(detected)
                self.save_config()
        self._owns_http = http is None
        self.http = http or HttpClient(self.config.token())
        self.library = LibraryStore(self.paths)
        self.packs = PackStore(self.paths)
        # Mods the last pack preparation left alone, as their saved folders don't match their package.
        self.unmatched_folders: list[str] = []
        self._plugin_cache_lock = threading.RLock()
        self._plugin_cache_write_lock = threading.Lock()
        self._plugin_cache: dict[tuple, list[PluginMetadata]] = {}
        self._disk_plugin_cache: dict[str, dict] = self._load_plugin_cache()
        self._plugin_cache_generation = 0
        self._plugin_cache_saved_generation = 0
        self.last_update_scan_checked = 0
        self.last_update_scan_skipped = 0
        self.last_update_scan_rate_limited = False
        self.aliases = load_aliases(self.paths)
        self.catalog: list[CatalogEntry] = load_cached_catalog(self.paths) or []
        default_pack = self.packs.ensure_default()
        if not self.config.last_pack_id or not self.packs.exists(self.config.last_pack_id):
            self.config.last_pack_id = default_pack.id
            self.save_config()
        if not self.config.catalog_sources_restored:
            self.restore_catalog_sources()
            self.config.catalog_sources_restored = True
            self.save_config()

    def close(self) -> None:
        self._save_plugin_cache()
        if self._owns_http:
            self.http.close()

    def save_config(self) -> None:
        save_config(self.paths, self.config)

    def reload_http(self) -> None:
        if self._owns_http:
            self.http.close()
            self.http = HttpClient(self.config.token())

    def game_dir(self) -> Path | None:
        return resolve_game_dir(self.config.game_path)

    def resolve_bepinex_folder(self, pack_id: str | None = None) -> tuple[Path, str]:
        game = self.game_dir()
        if game is not None:
            game_bepinex = game / "BepInEx"
            if game_bepinex.is_dir() and any(game_bepinex.iterdir()):
                return game_bepinex, "game"
        if pack_id and self.packs.exists(pack_id):
            pack_bepinex = self.packs.instance_dir(pack_id) / "BepInEx"
            if pack_bepinex.is_dir() and any(pack_bepinex.iterdir()):
                return pack_bepinex, "pack"
        raise FileNotFoundError(
            "No BepInEx folder found in the Sailwind directory or the selected ModPack."
        )

    def backup_bepinex(
        self,
        dest: Path,
        pack_id: str | None = None,
        source: Path | None = None,
        progress: ProgressFn | None = None,
    ) -> BackupResult:
        if source is None:
            source, _kind = self.resolve_bepinex_folder(pack_id)
        if progress:
            progress(f"Zipping {source}…")
        return backup_bepinex_folder(source, dest, progress=progress)

    def resolve_bepinex_restore_target(self, pack_id: str | None = None) -> tuple[Path, str]:
        game = self.game_dir()
        if game is not None:
            return game / "BepInEx", "game"
        if pack_id and self.packs.exists(pack_id):
            return self.packs.instance_dir(pack_id) / "BepInEx", "pack"
        raise FileNotFoundError("Set the Sailwind folder in Settings, or select a ModPack.")

    def restore_bepinex(
        self,
        archive: Path,
        pack_id: str | None = None,
        dest: Path | None = None,
        progress: ProgressFn | None = None,
    ) -> RestoreResult:
        inspect_bepinex_zip(archive)
        if dest is None:
            dest, _kind = self.resolve_bepinex_restore_target(pack_id)
        return restore_bepinex_folder(archive, dest, progress=progress)

    def saves_dir(self) -> Path:
        return default_saves_dir()

    def backup_saves(
        self,
        dest: Path,
        source: Path | None = None,
        progress: ProgressFn | None = None,
    ) -> BackupResult:
        if source is None:
            source = self.saves_dir()
        if progress:
            progress(f"Zipping {source}…")
        return backup_saves_folder(source, dest, progress=progress)

    def restore_saves(
        self,
        archive: Path,
        dest: Path | None = None,
        safety_dest: Path | None = None,
        progress: ProgressFn | None = None,
    ) -> SaveRestoreResult:
        inspect_saves_zip(archive)
        if dest is None:
            dest = self.saves_dir()
        if safety_dest is None:
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            safety_dest = self.paths.backups_dir / f"Saves-before-restore-{stamp}.zip"
        return restore_saves_folder(archive, dest, safety_dest=safety_dest, progress=progress)

    def refresh_catalog(self, progress: ProgressFn | None = None) -> list[CatalogEntry]:
        self.catalog = self.fetch_catalog(progress=progress)
        return self.catalog

    def fetch_catalog(self, progress: ProgressFn | None = None) -> list[CatalogEntry]:
        """Download the shared catalogs into the cache, record the plugin names of library mods they leave unnamed,
        and return the merged catalog without applying it."""
        catalog = refresh_catalog(self.paths, self.http, progress=progress)
        if self._record_library_plugin_names(catalog, progress):
            catalog = load_cached_catalog(self.paths) or catalog
        return catalog

    def _record_library_plugin_names(self, catalog: list[CatalogEntry], progress: ProgressFn | None) -> bool:
        try:
            return record_library_plugin_names(self.paths, catalog, self.library.list_mods(), progress=progress)
        except Exception as exc:
            log.warning("Could not read plugin names from the library: %s", exc)
            return False

    def _rebuild_catalog(self, custom: list[CatalogEntry]) -> None:
        self.catalog = build_catalog(self.paths, load_shared_catalog(self.paths), custom)

    def scan_updates(
        self,
        live: bool = False,
        progress: ProgressFn | None = None,
        *,
        use_index: bool = False,
        check_all: bool = False,
    ) -> dict[str, str]:
        """Return the latest known versions, looking for new releases first when ``live``.

        With ``use_index``, GitHub is asked only about repositories the shared release index lacks. Without a token,
        a long list of those is skipped unless ``check_all``.
        """
        if not self.catalog:
            self.refresh_catalog(progress=progress)
        latest: dict[str, str] = {}
        for entry in self.catalog:
            if entry.latest_raw:
                latest[entry.primary_guid] = entry.latest_raw
                for guid in entry.guids:
                    latest[guid] = entry.latest_raw
        if not live:
            return latest

        entries_by_repo: dict[str, list[CatalogEntry]] = {}
        repo_urls: list[str] = []
        for entry in self.catalog:
            try:
                canonical = canonicalize_repo_url(entry.repo)
            except ValueError:
                continue
            key = canonical.lower()
            if key not in entries_by_repo:
                entries_by_repo[key] = []
                repo_urls.append(canonical)
            entries_by_repo[key].append(entry)

        updated: list[CatalogEntry] = []
        self.last_update_scan_checked = 0
        self.last_update_scan_skipped = 0
        self.last_update_scan_rate_limited = False
        try:
            fetched: dict[str, tuple[object | None, object | None]] = {}
            indexed_keys: set[str] = set()
            remaining_urls = list(repo_urls)
            if use_index and remaining_urls:
                index = fetch_release_index(self.http, self.paths, progress=progress)
                max_age = RELEASE_INDEX_MAX_AGE_SECONDS if self.http.token else TOKENLESS_INDEX_MAX_AGE_SECONDS
                indexed = fresh_index_releases(index, remaining_urls, max_age_seconds=max_age)
                indexed_keys.update(indexed)
                fetched.update(indexed)
                remaining_urls = [url for url in remaining_urls if url.lower() not in fetched]
                if not check_all and not self.http.token and len(remaining_urls) > TOKENLESS_FALLBACK_MAX_REPOS:
                    log.info(
                        "Skipping direct live fallback for %s unindexed repositories without a GitHub token",
                        len(remaining_urls),
                    )
                    self.last_update_scan_skipped = len(remaining_urls)
                    remaining_urls = []
            if remaining_urls:
                def rate_limited() -> None:
                    self.last_update_scan_rate_limited = True

                try:
                    live_fetched = batch_latest_releases(
                        self.http,
                        remaining_urls,
                        paths=self.paths,
                        progress=progress,
                        fallback=latest_releases,
                        raise_on_401=bool(self.config.token()),
                        on_rate_limit=rate_limited,
                    )
                except HttpError as exc:
                    if exc.status_code == 401 and self.config.token():
                        raise TokenAuthError(
                            "Your GitHub token is invalid or expired (GitHub returned HTTP 401). "
                            "Fix it in Settings."
                        ) from exc
                    raise
                fetched.update(live_fetched)
                if self.last_update_scan_rate_limited:
                    self.last_update_scan_skipped = len(remaining_urls) - len(live_fetched)
            self.last_update_scan_checked = len(fetched)

            for key, (release, prerelease) in fetched.items():
                if release is None:
                    log.warning("Live update check found no release with a .zip or .dll for %s", key)
                    continue
                raw = release_version_text(release)
                prerelease_raw = release_version_text(prerelease) if prerelease else ""
                if not raw:
                    continue
                from_index = key in indexed_keys
                for entry in entries_by_repo.get(key, ()):
                    size = release_download_size(
                        release,
                        entry.primary_guid,
                        entry.repo,
                        (*release_asset_hints(entry.primary_guid), *entry.plugin_folders),
                    )
                    if from_index:
                        changed = False
                        if not (entry.available and entry.latest_raw and not is_newer(raw, entry.latest_raw)):
                            entry.published_at = release.published_at
                            entry.download_size = size
                            entry.latest_raw = raw
                            entry.latest_version = version_id(raw)
                            entry.available = bool(entry.latest_version)
                            changed = True
                        elif version_id(raw) == version_id(entry.latest_raw):
                            if release.published_at and entry.published_at != release.published_at:
                                entry.published_at = release.published_at
                                changed = True
                            if size > 0 and entry.download_size != size:
                                entry.download_size = size
                                changed = True
                        if entry.prerelease_raw and entry.latest_raw and not is_newer(entry.prerelease_raw, entry.latest_raw):
                            entry.prerelease_raw = ""
                            changed = True
                        if prerelease_raw and is_newer(prerelease_raw, entry.latest_raw or ""):
                            if not entry.prerelease_raw or is_newer(prerelease_raw, entry.prerelease_raw):
                                entry.prerelease_raw = prerelease_raw
                                changed = True
                        if entry.latest_raw:
                            latest[entry.primary_guid] = entry.latest_raw
                            for guid in entry.guids:
                                latest[guid] = entry.latest_raw
                        if changed:
                            updated.append(entry)
                    else:
                        latest[entry.primary_guid] = raw
                        for guid in entry.guids:
                            latest[guid] = raw
                        if release.published_at or version_id(entry.latest_raw) != version_id(raw):
                            entry.published_at = release.published_at
                        if size > 0 or version_id(entry.latest_raw) != version_id(raw):
                            entry.download_size = size
                        entry.latest_raw = raw
                        entry.latest_version = version_id(raw)
                        entry.available = bool(entry.latest_version)
                        entry.prerelease_raw = prerelease_raw
                        updated.append(entry)
        finally:
            if updated:
                store_scanned_versions(self.paths, updated)
        return latest

    def add_catalog_repo(
        self, repo_url: str, progress: ProgressFn | None = None, *,
        resolve_ambiguous_plugin: AmbiguousPluginResolver | None = None,
    ) -> list[CatalogEntry]:
        repo = canonicalize_repo_url(repo_url)
        ref = parse_repo_url(repo)
        if progress:
            progress(f"Checking {ref.full_path}…")
        release = fetch_release(self.http, repo, tag=None, paths=self.paths, progress=progress)
        version_raw = release_version_text(release)
        version = version_id(version_raw)
        assets = [
            asset
            for asset in release.assets
            if asset.name
            and asset.download_url
            and asset.name.lower().endswith(MOD_FILE_SUFFIXES)
            and "source" not in asset.name.lower()
        ]
        if not assets:
            names = ", ".join(asset.name for asset in release.assets if asset.name) or "none"
            raise FileNotFoundError(
                f"Release has no zip, dll, 7z or rar download (files: {names}). "
                "This GitHub release only has source code, or no files at all."
            )
        discovered = []
        by_asset: dict[str, set[str]] = {}
        known_bundles: list[CatalogEntry] = []
        with tempfile.TemporaryDirectory(prefix="sms-catalog-") as tmp:
            for index, asset in enumerate(assets):
                dest = Path(tmp) / (asset.name or f"artifact-{index}")
                if progress:
                    progress(f"Reading {asset.name}…")
                download_release_asset(
                    self.http,
                    asset,
                    dest,
                    progress=progress,
                    release_url=release.html_url,
                    repo_url=repo,
                )
                if needs_repack(dest):
                    dest = repack_as_zip(dest, dest.with_suffix(".zip"))
                hints = (ref.repo, asset.name or "")
                try:
                    found_in_asset = discover_local_file(dest, catalog=self.catalog, hints=hints, for_catalog=True)
                except AmbiguousPluginError as exc:
                    # A shared row can identify a whole folder even when its name matches neither DLL.
                    folder = exc.unit_name or dest.stem
                    matches = [
                        (entry, c) for entry in self.catalog if same_repo(entry.repo, repo)
                        for c in exc.candidates
                        if c.guid.casefold() in {g.casefold() for g in (entry.primary_guid, *entry.guids)}
                    ]
                    if len(matches) == 1 and not matches[0][0].custom:
                        entry, _ = matches[0]
                        if entry not in known_bundles:
                            known_bundles.append(entry)
                        continue
                    if len(matches) == 1 and folder in matches[0][0].plugin_folders:
                        _, selected = matches[0]
                    else:
                        selected = self._select_ambiguous_plugin(
                            asset.name, exc.candidates, guid=None, resolver=resolve_ambiguous_plugin, error=exc,
                        )
                    selected.plugin_folder = folder
                    found_in_asset = [selected]
                if not found_in_asset:
                    continue
                discovered.extend(found_in_asset)
                by_asset.setdefault(asset.name, set()).update(
                    u.guid.casefold() for u in found_in_asset if getattr(u, "guid", None)
                )
        custom = load_custom_catalog(self.paths)
        added: list[CatalogEntry] = []
        seen: set[str] = set()
        skipped: list[str] = []
        unavailable: list[str] = []
        for unit in discovered:
            guid = (getattr(unit, "guid", None) or "").strip()
            if not guid or guid in seen:
                continue
            folder = unit.plugin_folder
            existing = find_entry(self.catalog, guid, repo)
            if existing is not None and not existing.custom:
                skipped.append(existing.name or existing.primary_guid)
                continue
            if len(assets) > 1:
                chosen = pick_release_asset(
                    release.assets, guid, ref.repo,
                    extra_hints=(*release_asset_hints(guid), *([folder] if folder else [])),
                )
                if guid.casefold() not in by_asset.get(chosen.name, ()):
                    log.info("Skipping %s from %s because %s does not include it", guid, repo, chosen.name)
                    unavailable.append(f"{unit.name.strip() or guid} is not in {chosen.name}")
                    continue
            seen.add(guid)
            entry = CatalogEntry(
                repo=repo,
                guids=[guid],
                primary_guid=guid,
                name=unit.name.strip() or folder or catalog_mod_name(guid),
                latest_raw=version_raw,
                published_at=release.published_at,
                download_size=release_download_size(
                    release, guid, repo, (*release_asset_hints(guid), *([folder] if folder else [])),
                ),
                latest_version=version,
                available=bool(version),
                custom=True,
                plugin_folders=[folder] if folder else [],
            )
            custom = upsert_custom_entry(custom, entry)
            added.append(entry)
        if not added and known_bundles:
            return known_bundles
        if not added and not discovered:
            fallback = _guids_from_discovered([], ref)
            guid = fallback[0]
            entry = CatalogEntry(
                repo=repo,
                guids=fallback,
                primary_guid=guid,
                name=ref.repo,
                latest_raw=version_raw,
                published_at=release.published_at,
                download_size=release_download_size(release, guid, repo, release_asset_hints(guid)),
                latest_version=version,
                available=bool(version),
                custom=True,
            )
            custom = upsert_custom_entry(custom, entry)
            added.append(entry)
        if not added and unavailable:
            raise ValueError(
                f"Nothing was added from {repo}. {'; '.join(dict.fromkeys(unavailable))}, "
                "the file Mod Sync would download from this release."
            )
        if not added:
            known = ", ".join(dict.fromkeys(skipped))
            extra = f" as {known}" if known else ""
            raise ValueError(f"All plugins from {repo} are already in the catalog{extra}")
        save_custom_catalog(self.paths, custom)
        self._rebuild_catalog(custom)
        resolved: list[CatalogEntry] = []
        for entry in added:
            found = find_entry(self.catalog, entry.primary_guid, entry.repo)
            resolved.append(found or entry)
        log.info("Added %s catalog plugin(s) from %s", len(resolved), repo)
        return resolved

    def remove_catalog_repo(self, guid: str, repo: str = "") -> None:
        custom = remove_custom_entry(load_custom_catalog(self.paths), guid, repo)
        save_custom_catalog(self.paths, custom)
        self._rebuild_catalog(custom)
        log.info("Removed custom catalog entry %s", guid)

    def hide_catalog_mod(self, guid: str, repo: str = "") -> None:
        """Hide the catalog row of ``guid`` from ``repo``; without ``repo``, hide every shared row of the mod."""
        text = guid.strip()
        if not text:
            return
        key = hidden_key(text, repo)
        if key in self.config.hidden_catalog_mods:
            return
        self.config.hidden_catalog_mods.append(key)
        self.save_config()
        log.info("Hidden catalog mod %s", key)

    def unhide_catalog_mod(self, key: str) -> None:
        """Remove ``key``, a GUID or a GUID with its repository, from the hidden catalog mods."""
        hidden = [item for item in self.config.hidden_catalog_mods if item != key]
        if hidden == self.config.hidden_catalog_mods:
            return
        self.config.hidden_catalog_mods = hidden
        self.save_config()
        log.info("Unhid catalog mod %s", key)

    def restore_catalog_sources(self) -> list[CatalogEntry]:
        """Add custom catalog entries for the sources of catalog mods that packs or downloads use but the catalog lacks.

        Return the added entries, at most one per mod and repository, each at the newest version in use.
        """
        newest: dict[tuple[str, str], PinnedMod] = {}
        for pinned in self._pins_and_downloads():
            if not pinned.repo or find_entry(self.catalog, pinned.guid) is None:
                continue
            if find_entry(self.catalog, pinned.guid, pinned.repo) is not None:
                continue
            key = (pinned.guid, repo_key(pinned.repo))
            current = newest.get(key)
            if current is None or version_key(pinned.version) > version_key(current.version):
                newest[key] = pinned
        if not newest:
            return []
        custom = load_custom_catalog(self.paths)
        added = [self._catalog_entry_from_pin(pinned) for pinned in newest.values()]
        for entry in added:
            custom = upsert_custom_entry(custom, entry)
        save_custom_catalog(self.paths, custom)
        self._rebuild_catalog(custom)
        sources = ", ".join(f"{entry.primary_guid} from {entry.repo}" for entry in added)
        log.info("Restored %s catalog source(s): %s", len(added), sources)
        return added

    def _pins_and_downloads(self) -> list[PinnedMod]:
        pins = [pinned for pack in self.packs.list_packs() for pinned in pack.mods]
        for item in self.library.list_mods():
            source = artifact_source(item.meta)
            if source:
                pins.append(
                    PinnedMod(
                        guid=item.guid,
                        version=item.meta.version,
                        repo=source,
                        plugin_folders=list(item.meta.plugin_folders),
                        version_raw=item.meta.version_raw,
                    )
                )
        return pins

    def ensure_catalog_mods(self, mods: list[PinnedMod]) -> list[CatalogEntry]:
        if not self.catalog:
            self.catalog = load_cached_catalog(self.paths) or []
        custom = load_custom_catalog(self.paths)
        working = list(self.catalog)
        added: list[CatalogEntry] = []
        for pinned in mods:
            guid = (pinned.guid or "").strip()
            if not guid or unlisted_mod_name(guid) or find_entry(working, guid, pinned.repo) is not None:
                continue
            entry = self._catalog_entry_from_pin(pinned)
            custom = upsert_custom_entry(custom, entry)
            working.append(entry)
            added.append(entry)
        if not added:
            return []
        save_custom_catalog(self.paths, custom)
        self._rebuild_catalog(custom)
        resolved: list[CatalogEntry] = []
        for entry in added:
            resolved.append(find_entry(self.catalog, entry.primary_guid, entry.repo) or entry)
        log.info("Added %s imported mod(s) to the catalog", len(resolved))
        return resolved

    def _catalog_entry_from_pin(self, pinned: PinnedMod) -> CatalogEntry:
        meta = self.library.read_mod_meta(pinned.guid, self.library.pinned_key(pinned))
        repo = (pinned.repo or (meta.repo if meta else "") or "").strip()
        if repo:
            try:
                repo = canonicalize_repo_url(repo)
            except ValueError:
                pass
        folders = list(pinned.plugin_folders)
        if not folders and meta:
            folders = list(meta.plugin_folders)
        raw = (pinned.version_raw or pinned.version or "").strip() or None
        version = version_id(raw)
        name = folders[0] if folders else catalog_mod_name(pinned.guid)
        return CatalogEntry(
            repo=repo,
            guids=[pinned.guid],
            primary_guid=pinned.guid,
            name=name,
            latest_raw=raw,
            latest_version=version,
            available=bool(version),
            custom=True,
            plugin_folders=folders,
        )

    def mod_display_name(
        self,
        guid: str,
        *,
        alias: str | None = None,
        plugin_folders: list[str] | None = None,
        repo: str = "",
        library_entries: list[LibraryEntry] | None = None,
        packs: list[ModPack] | None = None,
    ) -> str:
        """Pass ``library_entries`` and ``packs`` when naming many mods, so the
        library and pack manifests are read once instead of once per mod."""
        catalog = find_entry(self.catalog, guid)
        folders = plugin_folders
        repo_url = repo
        if folders is None or not repo_url:
            entries = self.library.list_mods() if library_entries is None else library_entries
            for entry in entries:
                if entry.guid != guid:
                    continue
                if folders is None:
                    folders = list(entry.meta.plugin_folders)
                repo_url = repo_url or entry.meta.repo
                break
        if not repo_url:
            for pack in self.packs.list_packs() if packs is None else packs:
                pinned = pack.find_mod(guid)
                if pinned is None:
                    continue
                if folders is None:
                    folders = list(pinned.plugin_folders)
                repo_url = repo_url or pinned.repo
                break
        return display_mod_name(
            guid,
            alias=self.aliases.get(guid, "") if alias is None else alias,
            catalog_name=catalog.name if catalog else unlisted_mod_name(guid),
            catalog_shared=bool(catalog and len(catalog.guids) > 1),
            plugin_folders=folders,
            repo=repo_url or (catalog.repo if catalog else ""),
        )

    def set_mod_alias(self, guid: str, alias: str) -> str:
        guid = (guid or "").strip()
        if not guid:
            raise ValueError("Mod GUID is empty")
        text = (alias or "").strip()
        default = self.mod_display_name(guid, alias="")
        if not text or text == default:
            self.aliases.pop(guid, None)
        else:
            self.aliases[guid] = text
        save_aliases(self.paths, self.aliases)
        log.info("Set display alias for %s to %r", guid, self.aliases.get(guid, ""))
        return self.mod_display_name(guid)

    def local_mod_details(self, guid: str, version: str) -> ModDetails:
        meta = self.library.read_mod_meta(guid, version)
        if meta is None:
            raise FileNotFoundError(f"{guid} {version} is not in the library")
        installed = sorted(
            {entry.version for entry in self.library.list_mods() if entry.guid == guid},
            key=version_key,
            reverse=True,
        )
        catalog = find_entry(self.catalog, guid, meta.repo)
        name = self.mod_display_name(
            guid,
            plugin_folders=list(meta.plugin_folders),
            repo=meta.repo or (catalog.repo if catalog else ""),
        )
        pack_pins: list[tuple[str, str]] = []
        for pack in self.packs.list_packs():
            pinned = pack.find_mod(guid)
            if pinned:
                pack_pins.append((pack.name, pinned.version))
        size = 0
        for entry in self.library.list_mods():
            if entry.guid == guid and entry.version == version:
                size = entry.size_bytes
                break
        plugins = self._artifact_plugins(guid, version)
        required, optional, incompatible = self._declared_relations(plugins)
        return ModDetails(
            guid=guid,
            version=version,
            name=name,
            repo=meta.repo or (catalog.repo if catalog else ""),
            source_url=meta.source_url,
            filename=meta.filename,
            sha256=meta.sha256,
            downloaded_at=meta.downloaded_at,
            plugin_folders=list(meta.plugin_folders),
            size_bytes=size,
            installed_versions=installed,
            catalog_latest=(catalog.latest_raw if catalog else None),
            pack_pins=pack_pins,
            included_plugins=[f"{p.name} {p.version}" for p in bundled(guid, plugins, catalog)],
            required_mods=required,
            optional_mods=optional,
            incompatible_mods=incompatible,
        )

    def _declared_relations(self, plugins: list[PluginMetadata]) -> tuple[list[str], list[str], list[str]]:
        """Return the required, optional and incompatible mods ``plugins`` declare, by name.

        Plugins the download itself contains are left out, and a mod both required and optional is required.
        """
        hard: dict[str, str] = {}
        soft: set[str] = set()
        for dependency in outside_dependencies(plugins):
            if dependency.hard:
                hard[dependency.guid] = max(hard.get(dependency.guid, ""), dependency.minimum_version, key=version_key)
            else:
                soft.add(dependency.guid)
        soft -= set(hard)
        own = {plugin.guid for plugin in plugins}
        incompatible = {guid for plugin in plugins for guid in plugin.incompatibilities if guid not in own}
        library = self.library.list_mods()
        known = {entry.guid for entry in library}

        def label(guid: str, minimum: str = "") -> str:
            # Only a mod the catalog or library knows has a real name; otherwise the GUID says more than a guess.
            name = (self.mod_display_name(guid, library_entries=library)
                    if guid in known or find_entry(self.catalog, guid) else guid)
            text = guid if name == guid else f"{name} ({guid})"
            return f"{text}, {minimum} or newer" if minimum else text

        return (
            sorted((label(guid, minimum) for guid, minimum in hard.items()), key=str.casefold),
            sorted((label(guid) for guid in soft), key=str.casefold),
            sorted((label(guid) for guid in incompatible), key=str.casefold),
        )

    def catalog_mod_details(self, guid: str, repo: str = "") -> ModDetails:
        catalog = find_entry(self.catalog, guid, repo)
        if catalog is None:
            raise FileNotFoundError(f"{guid} is not in the catalog")
        guids = set(catalog.guids) | {catalog.primary_guid, guid}
        matches = [
            item
            for item in self.library.list_mods()
            if item.guid in guids and source_matches(item.meta, catalog.repo)
        ]
        if matches:
            newest = max(matches, key=lambda item: version_key(item.version))
            return self.local_mod_details(newest.guid, newest.version)
        pack_pins: list[tuple[str, str]] = []
        for pack in self.packs.list_packs():
            pinned = None
            for candidate in catalog.guids:
                pinned = pack.find_mod(candidate)
                if pinned is not None:
                    break
            if pinned:
                pack_pins.append((pack.name, pinned.version))
        return ModDetails(
            guid=catalog.primary_guid,
            version=catalog.latest_version or catalog.latest_raw or "",
            name=self.mod_display_name(catalog.primary_guid, repo=catalog.repo),
            repo=catalog.repo,
            source_url="",
            filename="",
            sha256="",
            downloaded_at="",
            plugin_folders=[],
            size_bytes=0,
            installed_versions=[],
            catalog_latest=catalog.latest_raw,
            pack_pins=pack_pins,
        )

    def fetch_remote_mod_info(self, repo: str, progress: ProgressFn | None = None) -> RemoteModInfo:
        info = RemoteModInfo()
        try:
            releases = list_releases(self.http, repo, limit=12, progress=progress)
            tags = [
                release_version_text(item)
                for item in releases
                if item.tag or item.name
            ]
            info.release_tags = tags
            info.latest_tag = tags[0] if tags else ""
        except Exception as exc:
            log.warning("Could not list releases for %s: %s", repo, exc)
            info.releases_error = str(exc).strip() or repr(exc)
        try:
            info.readme = fetch_readme(self.http, repo, progress=progress)
        except Exception as exc:
            log.warning("Could not fetch README for %s: %s", repo, exc)
            info.readme_error = str(exc).strip() or repr(exc)
        return info

    def install_mod(
        self,
        pack_id: str,
        guid: str,
        repo: str | None = None,
        version: str | None = None,
        version_raw: str | None = None,
        progress: ProgressFn | None = None,
        *,
        resolve_conflicts: ConflictResolver | None = None,
        resolve_unowned_folders: UnownedFolderResolver | None = None,
        resolve_dependencies: DependencyResolver | None = None,
        resolve_companions: CompanionResolver | None = None,
    ) -> PinnedMod:
        self.packs.check_recovery(pack_id)
        key, repo = self._cache_release(guid, repo, version, version_raw, progress)
        return self.add_library_mod_to_pack(
            pack_id,
            guid,
            key,
            repo=repo,
            progress=progress,
            resolve_conflicts=resolve_conflicts,
            resolve_unowned_folders=resolve_unowned_folders,
            resolve_dependencies=resolve_dependencies,
            resolve_companions=resolve_companions,
        )

    def _cache_release(self, guid: str, repo: str | None, version: str | None,
                       version_raw: str | None, progress: ProgressFn | None) -> tuple[str, str]:
        entry = find_entry(self.catalog, guid, repo or "")
        repo = repo or (entry.repo if entry else "") or (known_repo_for(guid) or "")
        if not repo:
            raise ValueError(f"No repository known for {guid}")
        if version is None and entry:
            version = entry.latest_version
            version_raw = version_raw or entry.latest_raw
        if not version and version_raw:
            version = version_id(version_raw)
        if progress:
            progress(f"Fetching {guid} from {repo}…")
        folders = list(entry.plugin_folders) if entry and entry.plugin_folders else None
        meta = ensure_mod_artifact(
            self.library,
            self.http,
            guid=guid,
            repo=repo,
            version=version,
            version_raw=version_raw,
            plugin_folders=folders,
            progress=progress,
        )
        return self.library.artifact_key(guid, meta.version, repo), repo

    def list_remote_mod_versions(
        self,
        repo: str,
        progress: ProgressFn | None = None,
    ) -> list[tuple[str, str, bool]]:
        """Return the version, version text and prerelease flag of the repository's recent releases."""
        releases = list_releases(self.http, repo, limit=40, progress=progress)
        rows: list[tuple[str, str, bool]] = []
        seen: set[str] = set()
        for item in releases:
            version = release_version(item)
            if not version or version in seen:
                continue
            seen.add(version)
            raw = release_version_text(item)
            rows.append((version, raw, item.prerelease))
        return rows

    def set_pack_mod_version(
        self,
        pack_id: str,
        guid: str,
        version: str,
        version_raw: str | None = None,
        *,
        repo: str = "",
        progress: ProgressFn | None = None,
        resolve_conflicts: ConflictResolver | None = None,
        resolve_unowned_folders: UnownedFolderResolver | None = None,
        resolve_dependencies: DependencyResolver | None = None,
        resolve_companions: CompanionResolver | None = None,
    ) -> PinnedMod:
        pack = self.packs.get(pack_id)
        pinned = pack.find_mod(guid)
        repo = repo or (pinned.repo if pinned else "") or None
        key = self.library.artifact_key(guid, version, repo or "")
        if self.library.has_mod(guid, key):
            return self.add_library_mod_to_pack(
                pack_id,
                guid,
                key,
                repo=repo,
                progress=progress,
                resolve_conflicts=resolve_conflicts,
                resolve_unowned_folders=resolve_unowned_folders,
                resolve_dependencies=resolve_dependencies,
                resolve_companions=resolve_companions,
            )
        return self.install_mod(
            pack_id,
            guid,
            repo=repo,
            version=version,
            version_raw=version_raw or version,
            progress=progress,
            resolve_conflicts=resolve_conflicts,
            resolve_unowned_folders=resolve_unowned_folders,
            resolve_dependencies=resolve_dependencies,
            resolve_companions=resolve_companions,
        )

    def add_library_mod_to_pack(
        self,
        pack_id: str,
        guid: str,
        key: str,
        *,
        repo: str | None = None,
        progress: ProgressFn | None = None,
        resolve_conflicts: ConflictResolver | None = None,
        resolve_unowned_folders: UnownedFolderResolver | None = None,
        required_by: str = "",
        resolve_dependencies: DependencyResolver | None = None,
        resolve_companions: CompanionResolver | None = None,
    ) -> PinnedMod:
        """Pin the library artifact ``key`` of ``guid`` on the pack and copy it into the pack's plugins.

        Review the proposed plugin set before pinning an enabled mod or replacing it.
        The caller may instead review a whole batch at once.
        Other mods in the download that this one requires or already gave the pack are pinned as their own mods,
        and ``resolve_companions`` is asked about the rest.
        """
        self.packs.check_recovery(pack_id)
        meta = self.library.read_mod_meta(guid, key)
        if meta is None:
            raise FileNotFoundError(f"{guid} {key} is not in the library")
        with self.packs.changes(pack_id):
            pack = self.packs.get(pack_id)
            previous = pack.find_mod(guid)
            # What the replaced version already offered isn't offered again. Read it before it can be recorded below.
            old = self.library.read_mod_meta(guid, self.library.pinned_key(previous)) if previous else None
            known = {item.guid.casefold() for item in old.companions or ()} if old else set()
            required, kept, others = self._sort_companions(
                pack, previous, guid, key, self.library.companions(guid, key),
            )
            # Required mods must be in the library before the review, or it would download them.
            ready = {companion: self._cache_companion(guid, key, companion) for companion in kept}
            for companion in list(required):
                try:
                    ready[companion] = self._cache_companion(guid, key, companion)
                except (zipfile.BadZipFile, ExtractError, OSError) as exc:
                    if previous and companion.folder in previous.plugin_folders:
                        raise
                    log.warning("Could not take %s from the download of %s: %s", companion.guid, guid, exc)
                    required.remove(companion)
            if resolve_dependencies is not None and (previous is None or previous.enabled):
                self.review_dependencies(
                    pack_id, self.dependency_plan(pack_id, guid, key), resolve_dependencies,
                    progress=progress, resolve_conflicts=resolve_conflicts, resolve_unowned_folders=resolve_unowned_folders,
                )
            for companion in (*required, *kept):
                self._pin_companion(
                    pack_id, guid, companion, ready[companion], required=companion in required, progress=progress,
                    resolve_conflicts=resolve_conflicts, resolve_unowned_folders=resolve_unowned_folders,
                )
            added = [*kept, *required]
            chosen = [
                companion for companion in others
                if resolve_companions is not None and companion.guid.casefold() not in known
                and (previous is None or previous.enabled) and resolve_companions(pack_id, guid, companion)
            ]
            if progress:
                progress(f"Adding {guid} {meta.version} to the pack…")
            pack = self.packs.get(pack_id)
            previous = pack.find_mod(guid)
            pinned = PinnedMod(
                guid=guid,
                version=meta.version,
                repo=repo or artifact_source(meta) or meta.repo,
                enabled=previous.enabled if previous else True,
                plugin_folders=list(meta.plugin_folders),
                version_raw=meta.version_raw,
            )
            self._change_pack_mod(
                pack_id, pinned, self.library.mod_extracted(guid, key),
                install=pinned.enabled, require_artifact=True, resolve_conflicts=resolve_conflicts, required_by=required_by,
                resolve_unowned_folders=resolve_unowned_folders,
            )
            def set_aside(name: str, folders: list[str]) -> bool:
                if resolve_unowned_folders(name, folders):
                    return True
                raise ChangeCancelled(f"Kept {', '.join(folders)}")

            for companion in chosen:
                try:
                    self.add_library_mod_to_pack(
                        pack_id, companion.guid, self._cache_companion(guid, key, companion), progress=progress,
                        resolve_conflicts=resolve_conflicts,
                        resolve_unowned_folders=set_aside if resolve_unowned_folders is not None else None,
                        resolve_dependencies=resolve_dependencies,
                    )
                except ChangeCancelled as exc:  # Raised before any change for this mod.
                    log.info("Did not add %s with %s: %s", companion.guid, guid, exc)
                else:
                    added.append(companion)
        # Without a catalog entry a mod gets no updates.
        pack = self.packs.get(pack_id)
        self.ensure_catalog_mods([pin for item in added if (pin := pack.find_mod(item.guid)) is not None])
        return pinned

    def _sort_companions(
        self, pack: ModPack, previous: PinnedMod | None, guid: str, key: str, companions: list[Companion],
        *, plugins: list[PluginMetadata] | None = None,
    ) -> tuple[list[Companion], list[Companion], list[Companion]]:
        """Split the other mods in a download into those ``guid`` requires, those it already gave the pack, and the rest."""
        if not companions:
            return [], [], []
        if plugins is None:
            plugins = self._artifact_plugins(guid, key)
        inside = {plugin.guid.casefold() for plugin in plugins}
        needs = {item.guid.casefold() for item in outside_dependencies(plugins) if item.hard}
        if is_coop_guid(guid):
            needs.add(PLAYER_MODEL_GUID.casefold())
        # The pack or the catalog may spell a GUID differently from the DLL.
        spelling = {name.casefold(): name for entry in self.catalog for name in entry.guids}
        spelling.update((pin.guid.casefold(), pin.guid) for pin in pack.mods)
        owners = self.plugin_owners(pack.id)
        folders = {name.casefold() for name in previous.plugin_folders} if previous else set()
        required, kept, others = [], [], []
        for companion in companions:
            wanted = companion.guid.casefold()
            if wanted in inside:
                continue
            companion = replace(companion, guid=spelling.get(wanted, companion.guid))
            owner = owners.get(wanted)
            if wanted in needs:
                required.append(companion)
            elif pack.find_mod(companion.guid) is None and (
                companion.folder.casefold() in folders or (previous is not None and owner == guid)
            ):
                kept.append(companion)
            elif owner is None:
                others.append(companion)
        return required, kept, others

    def _cache_companion(self, guid: str, key: str, companion: Companion) -> str:
        """Add ``companion`` from the download of ``guid`` ``key`` to the library and return its key.

        A mod with a repository of its own keeps its own version. Any other is versioned by the release it came in,
        as its catalog entry is, so that the next release is an update.
        """
        meta = self.library.read_mod_meta(guid, key)
        version, version_raw, repo = self._companion_release(meta, companion)
        return ensure_companion(
            self.library, guid, key, companion, version=version, version_raw=version_raw, repo=repo,
        )

    def _companion_release(self, meta: ArtifactMeta, companion: Companion) -> tuple[str, str, str]:
        """Return the version, version text and repository of ``companion`` from the download ``meta`` describes."""
        own_repo = self._companion_repo(companion)
        if own_repo and not same_repo(own_repo, meta.repo) and (declared := version_id(companion.version)):
            return declared, declared, own_repo
        return meta.version, meta.version_raw, meta.repo

    def _companion_repo(self, companion: Companion) -> str:
        entry = find_entry(self.catalog, companion.guid)
        return (entry.repo if entry else "") or known_repo_for(companion.guid) or ""

    def _pin_companion(
        self, pack_id: str, guid: str, companion: Companion, key: str, *, required: bool,
        progress: ProgressFn | None, resolve_conflicts: ConflictResolver | None,
        resolve_unowned_folders: UnownedFolderResolver | None, staged: LibraryStore | None = None,
    ) -> None:
        """Pin a companion of ``guid`` as its own mod.

        A newer pin stays. A required mod is enabled with an enabled or new ``guid``, and one added beside a
        disabled ``guid`` starts disabled too. A companion ``staged`` by an import enters the library with the
        pin, and replaces the files of a pin on the same library key, as importing that mod alone would.
        """
        pack = self.packs.get(pack_id)
        owner = pack.find_mod(guid)
        owner_enabled = owner is None or owner.enabled
        current = pack.find_mod(companion.guid)
        source = staged or self.library
        source_key = key_version(key) if staged else key
        meta = source.read_mod_meta(companion.guid, source_key)
        newer = meta is not None and (current is None or is_newer(meta.version, current.version))
        rebuilt = (
            staged is not None and current is not None and current.version == meta.version
            and self.library.pinned_key(current) == key
        )
        if newer or rebuilt:
            if current is not None and newer:
                self._confirm_dependency_update(pack, current, meta.version)
            pinned = PinnedMod(
                guid=companion.guid, version=meta.version,
                repo=artifact_source(meta) or meta.repo or (current.repo if rebuilt else ""),
                # Enable it in this change: an open change locks a library folder it replaces against a second one.
                enabled=current.enabled or (required and owner_enabled) if current else owner_enabled,
                plugin_folders=list(meta.plugin_folders), version_raw=meta.version_raw,
            )
            self._change_pack_mod(
                pack_id, pinned, source.mod_extracted(companion.guid, source_key), install=pinned.enabled,
                require_artifact=True, taken_from=guid, resolve_conflicts=resolve_conflicts,
                resolve_unowned_folders=resolve_unowned_folders,
                cache_target=self.library.mod_dir(companion.guid, key) if staged else None,
            )
            if progress:
                progress(f"Added {companion.name} {meta.version} to the pack…")
            current = pinned
        if required and current is not None and not current.enabled and owner_enabled:
            self._set_bulk_mod_enabled(pack_id, companion.guid, True, resolve_conflicts)

    def _load_plugin_cache(self) -> dict[str, dict]:
        path = self.paths.plugin_cache_file
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            log.warning("Could not read plugin cache %s: %s", path, exc)
            return {}
        if not isinstance(data, dict) or data.get("version") != 2:
            return {}
        entries = data.get("entries")
        return dict(entries) if isinstance(entries, dict) else {}

    def _save_plugin_cache(self) -> None:
        with self._plugin_cache_write_lock:
            with self._plugin_cache_lock:
                generation = self._plugin_cache_generation
                if generation == self._plugin_cache_saved_generation:
                    return
                payload = {"version": 2, "entries": dict(self._disk_plugin_cache)}
            try:
                atomic_write_json(self.paths.plugin_cache_file, payload)
            except OSError as exc:
                log.warning("Could not write plugin cache %s: %s", self.paths.plugin_cache_file, exc)
                return
            with self._plugin_cache_lock:
                self._plugin_cache_saved_generation = max(self._plugin_cache_saved_generation, generation)

    def _artifact_plugins(self, guid: str, key: str | None) -> list[PluginMetadata]:
        """Return the plugins the library artifact declares, cached across launches; none without an artifact."""
        if key is None:
            return []
        try:
            # A new download into the same folder rewrites metadata.json, which a stat notices without reading it.
            written = (self.library.mod_dir(guid, key) / "metadata.json").stat().st_mtime_ns
        except OSError:
            written = 0
        extracted = self.library.mod_extracted(guid, key)
        try:
            fingerprint = _artifact_fingerprint(written, extracted)
        except OSError:
            return scan_folder(extracted)[0]
        cache_key = (guid, key, fingerprint)
        disk_key = f"{guid}\0{key}"
        disk_fp = [written, [list(item) for item in fingerprint[1]]]
        with self._plugin_cache_lock:
            cached = self._plugin_cache.get(cache_key)
            if cached is not None:
                return cached
            entry = self._disk_plugin_cache.get(disk_key)
            if isinstance(entry, dict) and entry.get("fingerprint") == disk_fp:
                restored = _deserialize_plugins(entry.get("plugins"), extracted)
                if restored is not None:
                    self._plugin_cache[cache_key] = restored
                    return restored
            plugins, complete = scan_folder(extracted, [extracted / rel for rel, _, _ in fingerprint[1]])
            if not complete:
                return plugins
            self._plugin_cache[cache_key] = plugins
            self._disk_plugin_cache[disk_key] = {
                "fingerprint": disk_fp,
                "plugins": _serialize_plugins(plugins, extracted),
            }
            self._plugin_cache_generation += 1
            return plugins

    def _downloaded_key(self, pin: PinnedMod) -> str | None:
        """Return the library key of the pin's version, or None while it isn't downloaded."""
        key = self.library.pinned_key(pin)
        return key if self.library.has_mod(pin.guid, key) else None

    def pin_plugins(self, pack_id: str, pin: PinnedMod) -> list[PluginMetadata]:
        key = self._downloaded_key(pin)
        if not key and pin.enabled:
            return [p for name in pin.plugin_folders
                    for p in self._installed_plugins(self.packs.plugins_dir(pack_id) / name)]
        return self._artifact_plugins(pin.guid, key)

    def plugin_inventory(self, pack: ModPack) -> PluginInventory:
        plugins = {}
        included = {}
        for pin in pack.mods:
            declarations = self.pin_plugins(pack.id, pin)
            plugins[pin.guid] = declarations
            if len(declarations) > 1:
                entry = find_entry(self.catalog, pin.guid, pin.repo)
                if children := bundled(pin.guid, declarations, entry):
                    included[pin.guid] = children
        self._save_plugin_cache()
        return PluginInventory(pack, plugins, included)

    def plugin_owners(self, pack_id: str) -> dict[str, str]:
        return self.plugin_inventory(self.packs.get(pack_id)).owners()

    def _installed_plugins(self, folder: Path) -> list[PluginMetadata]:
        try:
            cache_key = (str(folder), "", folder.stat().st_mtime_ns)
        except OSError:
            return []
        with self._plugin_cache_lock:
            if cache_key not in self._plugin_cache:
                plugins, complete = scan_folder(folder)
                if not complete:
                    return plugins
                self._plugin_cache[cache_key] = plugins
            return self._plugin_cache[cache_key]

    def dependents(self, pack_id: str, guid: str, *, enabled_only: bool = False) -> list[str]:
        """Return the pins that depend on ``guid``, directly or through other pins, to offer removing or disabling.

        With ``enabled_only``, only enabled pins count, since disabling an already disabled mod changes nothing.
        """
        pack = self.packs.get(pack_id)
        inventory = self.plugin_inventory(pack)
        providers = inventory.providers()
        needs = {}
        for pin in pack.mods:
            if enabled_only and not pin.enabled:
                continue
            plugins = inventory.plugins[pin.guid]
            rules = rule_requirements([pin.guid, *(p.guid for p in plugins)], removal=True)
            required = [Requirement(d.guid, d.minimum_version) for d in outside_dependencies(plugins) if d.hard]
            needs[pin.guid] = []
            for req in required + rules:
                matches = [p for p in providers[req.guid.casefold()]
                           if not req.minimum_version or version_key(p.version) >= version_key(req.minimum_version)]
                active = [p for p in matches if p.enabled]
                owners = {p.pin_guid for p in (active or matches)}
                if not owners:
                    owners = {p.guid for p in pack.mods if p.guid.casefold() == req.guid.casefold()}
                if owners:
                    needs[pin.guid].append(owners)
        return dependents_of(guid, needs)

    def _catalog_guid(self, guid: str) -> str | None:
        entry = find_entry(self.catalog, guid)
        if entry is None:
            entry = next((item for item in self.catalog
                          if any(alias.casefold() == guid.casefold() for alias in item.guids)), None)
        if entry is None:
            # Mods only other mods need, like UUVR, are downloaded from a known repo instead of the catalog.
            return guid if known_repo_for(guid) else None
        return entry.primary_guid or guid

    def dependency_plan(self, pack_id: str, guid: str, key: str) -> DependencyPlan:
        return Resolution(self, pack_id, {guid: key}).solve(guid)

    def unmatched_package(self, pin: PinnedMod) -> Path | None:
        """A nonempty folder selection overrides discovery when syncing a profile."""
        key = self._downloaded_key(pin)
        if not key or not pin.plugin_folders:
            return None
        extracted = self.library.mod_extracted(pin.guid, key)
        if not extracted.is_dir():
            return None
        # Asset-only directories cannot satisfy the selection. Match the platform's path semantics.
        selected = {extracted / name for name in pin.plugin_folders}
        available = {path for path in extracted.iterdir() if path.is_dir()}
        if available and available <= selected:
            return None
        if not available.intersection(selected):
            return extracted
        # Some packages intentionally install a subset. A support DLL alone is not a plugin.
        plugins, complete = scan_folder(extracted)
        matching = [p for p in plugins if p.guid.casefold() == pin.guid.casefold()]
        if complete and any(selected.intersection(p.dll.parents) for p in (matching or plugins)):
            return None
        return extracted

    def _repair_package_folders(self, pack: ModPack) -> tuple[ModPack, list[str]]:
        """Correct each saved folder name with one clear match. Return the pack and the mods left alone."""
        unmatched = []
        for pin in pack.mods:
            if not is_mod_active(pack, pin):
                continue
            extracted = self.unmatched_package(pin)
            if extracted is None:
                continue
            folders = [path for path in extracted.iterdir() if path.is_dir()]
            plugins, complete = scan_folder(extracted)
            # Never guess which part of a bundle to install or replace a custom folder.
            if (not complete or len(folders) != 1 or len(plugins) != 1
                    or plugins[0].guid.casefold() != pin.guid.casefold()
                    or folders[0] not in plugins[0].dll.parents
                    or len(pin.plugin_folders) != 1 or tied_guids(pin.guid)
                    or (self.packs.plugins_dir(pack.id) / pin.plugin_folders[0]).exists()):
                log.warning("Leaving %s as it is: its saved plugin folders do not match the package", pin.guid)
                unmatched.append(pin.guid)
                continue
            try:
                self._change_pack_mod(
                    pack.id, replace(pin), extracted, install=True, require_artifact=True, repair=True,
                )
            except BulkRollbackError:
                raise
            except (OSError, ValueError) as exc:
                log.warning("Leaving %s as it is: could not correct its plugin folders: %s", pin.guid, exc)
                unmatched.append(pin.guid)
        return self.packs.get(pack.id), unmatched

    def imported_dependency_plan(self, pack_id: str, guids: Collection[str] | None = None) -> DependencyPlan:
        pack = self.packs.get(pack_id)
        roots = {pin.guid: self._downloaded_key(pin) or "" for pin in pack.mods
                 if pin.enabled and (guids is None or pin.guid in guids)}
        resolution = Resolution(self, pack_id, roots)
        plan = resolution.solve(pack.name)
        if plan.problems:
            plan = self._unblocked_plan(pack_id, plan)
        if guids is None:
            for guid in roots:
                if self.unmatched_package(pack.find_mod(guid)):
                    if (problem := unmatched_problem(guid)) not in [*plan.notes, *plan.problems]:
                        plan.notes.append(problem)
                elif not resolution.plugins[guid]:
                    plan.notes.append(f"{guid} has no readable plugin declarations")
        return plan

    def _unblocked_plan(self, pack_id: str, plan: DependencyPlan) -> DependencyPlan:
        """Offer the changes needed by mods without a problem, and only list the problems of the others."""
        needing = {reason.owner for reasons in plan.reasons.values() for reason in reasons}
        needing |= plan.disable.keys() | {plugin.owner for plugin in plan.disable.values()}
        fixes: DependencyPlan | None = None
        problems = list(plan.problems)
        clean: dict[str, str] = {}
        for guid, key in plan.roots.items():
            if guid not in needing:
                continue
            alone = Resolution(self, pack_id, {guid: key}).solve(guid)
            if alone.problems or not alone.changed_mods():
                continue
            # Fixes that work alone can still conflict with each other. Keep the first.
            together = Resolution(self, pack_id, {**clean, guid: key}).solve(plan.mod) if clean else None
            if together is not None and together.problems:
                problems.extend(together.problems)
                continue
            clean[guid] = key
            fixes = together
        if not clean:
            return plan
        fixes = fixes or Resolution(self, pack_id, clean).solve(plan.mod)
        fixes.notes = list(dict.fromkeys([*problems, *(
            f"{', '.join(dict.fromkeys(r.owner for r in plan.reasons[guid]))} requires {guid}, which is missing"
            for guid in plan.missing if guid not in fixes.missing
        )]))
        return fixes

    def affected_consumers(self, before: PluginInventory, changed: set[str]) -> list[str]:
        """Local imports may replace a cached DLL without changing its version or library key."""
        after = self.plugin_inventory(self.packs.get(before.pack.id))
        old = {p.guid: before.plugins[p.guid] for p in before.pack.mods if p.enabled}
        new = {p.guid: after.plugins[p.guid] for p in after.pack.mods if p.enabled}
        return list(dict.fromkeys(r.owner for r in lost_requirements(old, new, changed)))

    def departure_plan(self, pack_id: str, guid: str) -> DependencyPlan:
        resolution = Resolution(self, pack_id, {}, departing=guid)
        if tied_guids(guid) or not any(p.guid.casefold() != guid.casefold()
                                      for p in resolution.installed.get(guid, [])):
            return DependencyPlan(guid)
        return resolution.solve(guid)

    def change_bundle(self, pack_id: str, plan: DependencyPlan, operation: str, ask: DependencyResolver,
                      **options) -> bool:
        guid = plan.departing
        if not guid or tied_guids(guid) or operation not in ("remove", "disable"):
            raise ValueError("Invalid bundle change")
        with self.packs.changes(pack_id):
            before = self.plugin_inventory(self.packs.get(pack_id))
            if not self.review_dependencies(pack_id, plan, ask, **options):
                return False
            if operation == "remove":
                pin = self.packs.get(pack_id).find_mod(guid)
                extracted = self.library.mod_extracted(guid, self.library.pinned_key(pin))
                self._change_pack_mod(pack_id, replace(pin, enabled=False), extracted, install=False, remove=True)
            else:
                self._set_bulk_mod_enabled(pack_id, guid, False)
            affected = self.affected_consumers(before, {guid})
            if affected:
                raise ValueError("Replacement did not satisfy " + ", ".join(affected))
        return True

    def review_dependencies(
        self, pack_id: str, plan: DependencyPlan, ask: DependencyResolver, *,
        progress: ProgressFn | None = None, resolve_conflicts: ConflictResolver | None = None,
        resolve_unowned_folders: UnownedFolderResolver | None = None,
    ) -> bool:
        """Only cache approved downloads. Review the resulting graph before any pack writes."""
        fetched = set()
        while plan:
            answer = ask(plan)
            if answer is None:
                raise ChangeCancelled("Cancelled dependency changes")
            if not answer:
                return False
            if not plan.fetch:
                self.apply_dependency_plan(pack_id, plan, progress=progress, reviewed=True,
                                           resolve_conflicts=resolve_conflicts,
                                           resolve_unowned_folders=resolve_unowned_folders)
                return True
            for guid, release in plan.fetch.items():
                with _naming_dependency(guid):
                    if (guid, release) in fetched:
                        raise ValueError(f"{guid} could not be verified. No dependency changes applied.")
                    fetched.add((guid, release))
                    key, _ = self._cache_release(guid, release.repo, version_id(release.raw),
                                                 release.raw or None, progress)
                    if not satisfies(self._artifact_plugins(guid, key), plan.reasons[guid]):
                        raise ValueError(f"{guid} {release.raw} does not declare the required plugin and version. "
                                         "No dependency changes applied.")
            notes = plan.notes
            plan = Resolution(self, pack_id, plan.roots, plan.departing).solve(plan.mod)
            plan.notes = notes
        return False

    def apply_dependency_plan(
        self, pack_id: str, plan: DependencyPlan, *, add: bool = True, reviewed: bool = False,
        progress: ProgressFn | None = None, resolve_conflicts: ConflictResolver | None = None,
        resolve_unowned_folders: UnownedFolderResolver | None = None,
    ) -> None:
        if not add:
            return
        if plan.problems or plan.fetch or (plan.departing and plan.missing):
            raise ValueError("Resolve conflicts and verify downloads before applying this plan.")
        if plan.disable or plan.departing:
            current = Resolution(self, pack_id, plan.roots, plan.departing).solve(plan.mod)
            if current != plan:
                raise ValueError("Plugin copies changed since review. Check dependencies again.")
        pack = self.packs.get(pack_id)
        for guid in plan.update:
            pin = pack.find_mod(guid)
            if pin and not (reviewed and guid in plan.deferred):
                target = (self.library.read_mod_meta(guid, plan.cached[guid]).version if guid in plan.cached
                          else update_target(find_entry(self.catalog, guid, pin.repo), pin.version,
                                             prereleases=self.config.prerelease_updates))
                if target:
                    self._confirm_dependency_update(pack, pin, target)
        for guid, key in plan.cached.items():
            if not satisfies(self._artifact_plugins(guid, key), plan.reasons[guid]):
                raise ValueError(f"{guid} changed since review. Check dependencies again.")
        with self.packs.changes(pack_id):
            for guid in plan.disable:
                with _naming_dependency(guid):
                    self._set_bulk_mod_enabled(pack_id, guid, False)
            for guid in dict.fromkeys([*reversed(plan.visited), *plan.enable]):
                reason = ", ".join(dict.fromkeys(self.mod_display_name(r.owner) for r in plan.reasons.get(guid, [])))
                with _naming_dependency(guid):
                    if guid in plan.cached:
                        self.add_library_mod_to_pack(
                            pack_id, guid, plan.cached[guid], progress=progress, required_by=reason,
                            resolve_conflicts=resolve_conflicts, resolve_unowned_folders=resolve_unowned_folders,
                        )
                    if guid in plan.enable:
                        self._set_bulk_mod_enabled(pack_id, guid, True, resolve_conflicts, required_by=reason)

    def set_mod_repo(self, guid: str, repo: str, pack_id: str | None = None) -> str:
        """Set the repository of ``guid`` and return its canonical URL.

        With ``pack_id``, the pin of that pack changes and the pins of other packs change only when they have
        no repository; without it, every pin changes. Library artifacts downloaded from a repository keep it.
        """
        page = canonicalize_repo_url(repo)
        for pack in self.packs.list_packs():
            pinned = pack.find_mod(guid)
            if pinned is not None and _takes_repo(pack, pinned, pack_id):
                self.packs.check_recovery(pack.id)
        for pack in self.packs.list_packs():
            pinned = pack.find_mod(guid)
            if pinned is None or not _takes_repo(pack, pinned, pack_id):
                continue
            if not same_repo(pinned.repo, page):
                pinned.skipped_version = ""
            pinned.repo = page
            self.packs.save(pack)
        for entry in self.library.list_mods():
            if entry.guid != guid or artifact_source(entry.meta):
                continue
            meta = self.library.read_mod_meta(entry.guid, entry.version)
            if meta is None:
                continue
            meta.repo = page
            self.library.write_mod_meta(meta, entry.version)
        return page

    def _guid_change_problem(self, guid: str, version: str, entry: CatalogEntry, new_guid: str) -> str:
        """Return why ``guid`` must not take the catalog GUID ``new_guid``, or "" when it may.

        A GUID its own DLL declares is the mod's identity; only a guessed one can take the catalog's. A pack
        that already has ``new_guid`` would also lose that mod to this one.
        """
        name = entry.name or new_guid
        if declares_guid(self.library.mod_extracted(guid, version), guid):
            return (
                f"{guid} declares its own BepInEx GUID, and {name} is a different mod ({new_guid}). "
                "Pick the catalog entry with the same GUID, or paste the mod's own repository URL to link it."
            )
        holders = [pack.name for pack in self.packs.list_packs() if pack.find_mod(guid) and pack.find_mod(new_guid)]
        if holders:
            return (
                f"{name} ({new_guid}) is already in {', '.join(holders)}. "
                f"Associating {guid} with it would replace that mod."
            )
        return ""

    def associate_mod(
        self,
        guid: str,
        version: str,
        *,
        catalog_entry: CatalogEntry | None = None,
        repo: str = "",
        pack_id: str | None = None,
    ) -> str:
        """Link the library artifact ``guid`` ``version`` and its pins to a catalog entry or repository.

        Pins in other packs than ``pack_id`` keep a repository they already have. Return the mod's GUID,
        which becomes the catalog entry's when the artifact had a different one.
        """
        entry = catalog_entry
        page = ""
        if entry is None and repo:
            page = canonicalize_repo_url(repo)
            entry = next((item for item in self.catalog if same_repo(item.repo, page)), None)
            if entry is None:
                self.set_mod_repo(guid, page, pack_id)
                return guid
        if entry is None:
            raise ValueError("No catalog entry or repository to associate")
        page = canonicalize_repo_url(entry.repo)
        new_guid = guid if guid in entry.guids or guid == entry.primary_guid else entry.primary_guid
        problem = self._guid_change_problem(guid, version, entry, new_guid) if new_guid != guid else ""
        if problem and catalog_entry is not None:
            raise ValueError(problem)
        if problem:
            # A pasted repository URL links the repository only; the mod keeps its own GUID.
            self.set_mod_repo(guid, page, pack_id)
            return guid
        for pack in self.packs.list_packs():
            pinned = pack.find_mod(guid)
            if pinned is not None and (new_guid != guid or _takes_repo(pack, pinned, pack_id)):
                self.packs.check_recovery(pack.id)
        if self.library.has_mod(guid, version):
            self.library.rekey_mod(guid, version, new_guid, repo=page)
        elif self.library.has_mod(new_guid, version):
            meta = self.library.read_mod_meta(new_guid, version)
            if meta is not None:
                meta.repo = page
                self.library.write_mod_meta(meta, version)
        else:
            self.set_mod_repo(guid, page, pack_id)
        if new_guid != guid and guid in self.aliases:
            self.aliases[new_guid] = self.aliases.pop(guid)
            save_aliases(self.paths, self.aliases)
        for pack in self.packs.list_packs():
            pinned = pack.find_mod(guid)
            if pinned is None:
                continue
            takes_repo = _takes_repo(pack, pinned, pack_id)
            if takes_repo and not same_repo(pinned.repo, page):
                pinned.skipped_version = ""
            if new_guid == guid:
                if takes_repo:
                    pinned.repo = page
                    self.packs.save(pack)
                continue
            existing = pack.find_mod(new_guid)
            remaining = [mod for mod in pack.mods if mod.guid != guid]
            pinned.guid = new_guid
            if takes_repo:
                pinned.repo = page
            if existing is None:
                remaining.append(pinned)
            else:
                remaining = [mod for mod in remaining if mod.guid != new_guid]
                existing.version = pinned.version
                existing.version_raw = pinned.version_raw or existing.version_raw
                if takes_repo and not same_repo(existing.repo, page):
                    existing.skipped_version = ""
                existing.repo = page if takes_repo else existing.repo or pinned.repo
                existing.enabled = pinned.enabled
                existing.plugin_folders = list(pinned.plugin_folders or existing.plugin_folders)
                remaining.append(existing)
            remaining.sort(key=lambda mod: mod.guid.lower())
            pack.mods = remaining
            self.packs.save(pack)
            rekey_pack_history(self.packs.pack_dir(pack.id), guid, new_guid)
        return new_guid

    def missing_mods(self, pack: ModPack | None) -> list[PinnedMod]:
        if pack is None:
            return []
        return [mod for mod in pack.mods if not artifact_ready(self.library, mod.guid, self.library.pinned_key(mod))]

    def undownloadable_mods(self, pack: ModPack | None) -> list[PinnedMod]:
        """Return the pack's missing mods that preparing the pack cannot download, as no repository is known."""
        return [mod for mod in self.missing_mods(pack) if not self._download_repo(mod)]

    def _download_repo(self, pinned: PinnedMod) -> str:
        entry = find_entry(self.catalog, pinned.guid)
        return pinned.repo or (entry.repo if entry else "") or (known_repo_for(pinned.guid) or "")

    def library_versions(
        self,
        guid: str,
        repo: str = "",
        entries: list[LibraryEntry] | None = None,
        *,
        strict: bool = False,
    ) -> list[tuple[str, str]]:
        """Return ``(version, raw version)`` of the library artifacts of ``guid`` usable for ``repo``, newest first.

        ``entries`` is the library listing to search, read from the library when omitted. With ``strict``, only
        artifacts downloaded from ``repo`` count, leaving out files imported from elsewhere.
        """
        rows = [
            (item.meta.version, item.meta.version_raw or item.meta.version)
            for item in (self.library.list_mods() if entries is None else entries)
            if item.guid == guid
            and item.version == self.library.artifact_key(guid, item.meta.version, repo)
            and (not strict or same_repo(artifact_source(item.meta), repo))
        ]
        rows.sort(key=lambda pair: version_key(pair[0]), reverse=True)
        return rows

    def import_local_mod(
        self,
        path: Path,
        pack_id: str,
        progress: ProgressFn | None = None,
        *,
        guid: str | None = None,
        resolve_conflicts: ConflictResolver | None = None,
        resolve_unowned_folders: UnownedFolderResolver | None = None,
        resolve_ambiguous_plugin: AmbiguousPluginResolver | None = None,
        resolve_companions: CompanionResolver | None = None,
    ) -> PinnedMod:
        """Import a .dll, .zip, .7z or .rar mod file into the pack."""
        path = Path(path)
        options = dict(
            guid=guid, resolve_conflicts=resolve_conflicts, resolve_unowned_folders=resolve_unowned_folders,
            resolve_ambiguous_plugin=resolve_ambiguous_plugin, resolve_companions=resolve_companions,
        )
        if not needs_repack(path):
            return self._import_local_file(path, pack_id, progress, **options)
        # A .7z or .rar becomes a .zip of the same files, which imports like any other zip.
        self.packs.check_recovery(pack_id)
        with tempfile.TemporaryDirectory(prefix=".repack-", dir=self.paths.root, ignore_cleanup_errors=True) as temp:
            if progress:
                progress(f"Unpacking {path.name}…")
            zipped = repack_as_zip(path, Path(temp) / f"{path.stem}.zip")
            return self._import_local_file(zipped, pack_id, progress, source=str(path), **options)

    def _import_local_file(
        self,
        path: Path,
        pack_id: str,
        progress: ProgressFn | None = None,
        *,
        source: str | None = None,
        guid: str | None = None,
        resolve_conflicts: ConflictResolver | None = None,
        resolve_unowned_folders: UnownedFolderResolver | None = None,
        resolve_ambiguous_plugin: AmbiguousPluginResolver | None = None,
        resolve_companions: CompanionResolver | None = None,
    ) -> PinnedMod:
        self.packs.check_recovery(pack_id)
        if progress:
            progress(f"Reading {path.name}…")
        try:
            found = discover_local_file(path, self.catalog)
        except AmbiguousPluginError as exc:
            plugin = self._select_ambiguous_plugin(
                path.name, exc.candidates, guid=guid, resolver=resolve_ambiguous_plugin, error=exc,
            )
        else:
            if not found:
                raise ValueError(f"No plugin DLL found in {path.name}")
            if len(found) == 1:
                plugin = found[0]
            else:
                # A file imported for a missing mod can be a bundle named after another one.
                wanted = next((item for item in found if guid and item.guid.casefold() == guid.casefold()), None)
                picked = wanted or _primary_plugin(found, path.stem, ())
                if picked is not None:
                    plugin = picked
                else:
                    identities = ", ".join(f"{item.name} ({item.guid})" for item in found)
                    err = AmbiguousPluginError(
                        f"Multiple plugin identities found in {path.name}: {identities}. "
                        "Import a package containing one plugin per file or folder.",
                        candidates=tuple(found),
                        unit_name=path.name,
                    )
                    plugin = self._select_ambiguous_plugin(
                        path.name, tuple(found), guid=guid, resolver=resolve_ambiguous_plugin, error=err,
                    )
        pack = self.packs.get(pack_id)
        use_guid = guid or plugin.guid
        use_version = plugin.version
        use_raw = plugin.version_raw or plugin.version
        previous = pack.find_mod(use_guid)
        if previous and (not use_version or use_version in ("0", "0.0.0")):
            use_version = previous.version
            use_raw = previous.version_raw or previous.version
        use_repo = plugin.repo or (previous.repo if previous else "")
        cache_key = self.library.artifact_key(use_guid, use_version, use_repo)
        self._check_artifact_recovery(self.library.mod_dir(use_guid, cache_key))
        # Ingestion can clear an existing artifact before extraction fails.
        # Finish it off to the side, then commit cache and profile together.
        with tempfile.TemporaryDirectory(prefix=".import-", dir=self.paths.root, ignore_cleanup_errors=True) as temp:
            staging_library = LibraryStore(AppPaths(Path(temp)))
            source = source or str(path)
            if path.suffix.lower() == ".dll":
                if progress:
                    progress(f"Importing {use_guid} {use_version}…")
                meta = staging_library.ingest_plugin_paths(
                    use_guid,
                    cache_key,
                    [path],
                    version_raw=use_raw,
                    repo=use_repo,
                    source_url=source,
                )
            elif path.suffix.lower() == ".zip":
                if progress:
                    progress(f"Importing {use_guid} {use_version}…")
                meta = staging_library.ingest_mod_zip(
                    use_guid,
                    cache_key,
                    path,
                    version_raw=use_raw,
                    repo=use_repo,
                    source_url=source,
                    filename=path.name,
                )
                if keep := self._folders_for_imported_mod(
                    meta, staging_library.mod_extracted(use_guid, cache_key), plugin.guid,
                ):
                    meta = staging_library.ingest_mod_zip(
                        use_guid, cache_key, path, version_raw=use_raw, repo=use_repo, source_url=source,
                        filename=path.name, keep_folders=keep,
                    )
            else:
                raise ValueError(f"Unsupported file type: {path.suffix}. Use a .dll, .zip, .7z or .rar.")
            pinned = PinnedMod(
                guid=meta.guid,
                version=meta.version,
                repo=meta.repo,
                enabled=previous.enabled if previous else True,
                plugin_folders=list(meta.plugin_folders),
                version_raw=meta.version_raw,
            )
            extracted = staging_library.mod_extracted(meta.guid, cache_key)
            companions = list(meta.companions or ())
            if not companions:
                self._change_pack_mod(
                    pack_id, pinned, extracted,
                    install=pinned.enabled, require_artifact=True,
                    cache_target=self.library.mod_dir(meta.guid, cache_key),
                    resolve_conflicts=resolve_conflicts,
                    resolve_unowned_folders=resolve_unowned_folders,
                )
                return pinned
            added: list[Companion] = []
            with self.packs.changes(pack_id):
                pack = self.packs.get(pack_id)
                previous = pack.find_mod(use_guid)
                old = self.library.read_mod_meta(use_guid, self.library.pinned_key(previous)) if previous else None
                known = {item.guid.casefold() for item in old.companions or ()} if old else set()
                required, kept, others = self._sort_companions(
                    pack, previous, use_guid, cache_key, companions, plugins=scan_folder(extracted)[0],
                )

                ready = {
                    companion: self._stage_local_companion(staging_library, meta, cache_key, companion)
                    for companion in (*required, *kept)
                }

                def pin_companion(companion: Companion, unowned: UnownedFolderResolver | None) -> None:
                    key, staged = ready[companion]
                    self._pin_companion(
                        pack_id, use_guid, companion, key, required=companion in required, progress=progress,
                        resolve_conflicts=resolve_conflicts, resolve_unowned_folders=unowned, staged=staged,
                    )

                for companion in (*required, *kept):
                    pin_companion(companion, resolve_unowned_folders)
                added = [*kept, *required]
                chosen = [
                    companion for companion in others
                    if resolve_companions is not None and companion.guid.casefold() not in known
                    and (previous is None or previous.enabled) and resolve_companions(pack_id, use_guid, companion)
                ]
                # Installing the import moves its staged zip into the library, so take these from it first.
                for companion in chosen:
                    ready[companion] = self._stage_local_companion(staging_library, meta, cache_key, companion)
                self._change_pack_mod(
                    pack_id, pinned, extracted,
                    install=pinned.enabled, require_artifact=True,
                    cache_target=self.library.mod_dir(meta.guid, cache_key),
                    resolve_conflicts=resolve_conflicts,
                    resolve_unowned_folders=resolve_unowned_folders,
                )

                def set_aside(name: str, folders: list[str]) -> bool:
                    if resolve_unowned_folders(name, folders):
                        return True
                    raise ChangeCancelled(f"Kept {', '.join(folders)}")

                for companion in chosen:
                    try:
                        pin_companion(companion, set_aside if resolve_unowned_folders is not None else None)
                    except ChangeCancelled as exc:
                        log.info("Did not add %s with %s: %s", companion.guid, use_guid, exc)
                    else:
                        added.append(companion)
            pack = self.packs.get(pack_id)
            self.ensure_catalog_mods([pin for item in added if (pin := pack.find_mod(item.guid)) is not None])
            return pinned

    def _stage_local_companion(
        self, staging: LibraryStore, meta: ArtifactMeta, staged_key: str, companion: Companion,
    ) -> tuple[str, LibraryStore | None]:
        """Return the library key of a companion of an imported mod, and the staging library if its files are there.

        Outside the catalog a companion keeps its declared version, because the import has no release to follow.
        A copy the library downloaded from the mod's own release stays.
        """
        declared = version_id(companion.version)
        if declared and not self._companion_repo(companion):
            version, version_raw, repo = declared, companion.version, ""
        else:
            version, version_raw, repo = self._companion_release(meta, companion)
        key = self.library.artifact_key(companion.guid, version, repo)
        cached = self.library.read_mod_meta(companion.guid, key)
        if cached is not None and artifact_source(cached) and self.library.has_mod(companion.guid, key):
            return key, None
        ensure_companion(
            staging, meta.guid, staged_key, companion, version=key_version(key), version_raw=version_raw, repo=repo,
        )
        return key, staging

    def _folders_for_imported_mod(self, meta: ArtifactMeta, extracted: Path, declared_guid: str) -> list[str] | None:
        """Return only the imported mod's own folders when its archive also carries separate plugin folders.

        The pack can know the mod by another GUID than the ``declared_guid`` its DLL has.
        """
        own = {meta.guid.casefold(), declared_guid.casefold()}
        keep = []
        for name in meta.plugin_folders:
            plugin, support = inspect_left_out_folder(extracted / name)
            if support or plugin is None or any(
                item.guid.casefold() in own for item in scan_folder(extracted / name)[0]
            ):
                keep.append(name)
        return keep if keep and len(keep) < len(meta.plugin_folders) else None

    def _select_ambiguous_plugin(
        self,
        package_name: str,
        candidates: tuple[DiscoveredPlugin, ...],
        *,
        guid: str | None,
        resolver: AmbiguousPluginResolver | None,
        error: AmbiguousPluginError,
    ) -> DiscoveredPlugin:
        if not candidates:
            raise error
        if guid:
            matched = next((item for item in candidates if item.guid == guid), None)
            if matched is not None:
                return matched
            raise error
        if resolver is None:
            raise error
        picked = resolver(package_name, candidates)
        if not picked:
            raise ChangeCancelled(f"Cancelled importing {package_name}")
        matched = next((item for item in candidates if item.guid == picked), None)
        if matched is None:
            raise error
        return matched

    def set_update_preference(self, pack_id: str, guid: str, skipped: str, paused: bool) -> None:
        self.packs.check_recovery(pack_id)
        pack = self.packs.get(pack_id)
        pin = pack.find_mod(guid)
        if pin is None:
            raise ValueError(f"{guid} is no longer in this pack")
        pin.skipped_version = "" if paused else skipped
        pin.updates_paused = paused
        self.packs.save(pack)

    def _confirm_dependency_update(self, pack: ModPack, pin: PinnedMod, target: str) -> None:
        if pin.deferral(target) and not (
            self.confirm_deferred and self.confirm_deferred(pack.name, pin.guid, target)
        ):
            raise ChangeCancelled(f"Kept the deferred version of {pin.guid} in {pack.name}")

    def update_mod(
        self, pack_id: str, guid: str, progress: ProgressFn | None = None,
        *, resolve_conflicts: ConflictResolver | None = None, resolve_dependencies: DependencyResolver | None = None,
        resolve_companions: CompanionResolver | None = None,
        resolve_unowned_folders: UnownedFolderResolver | None = None,
    ) -> PinnedMod:
        pack = self.packs.get(pack_id)
        pinned = pack.find_mod(guid)
        entry = find_entry(self.catalog, guid, pinned.repo if pinned else "")
        repo = (pinned.repo if pinned else "") or (entry.repo if entry else "")
        version_raw = entry.latest_raw if entry else None
        version = entry.latest_version if entry else None
        if pinned is not None:
            target = update_target(entry, pinned.version, prereleases=self.config.prerelease_updates)
            if not target:
                return pinned
            if target != version_raw:
                version_raw, version = target, version_id(target)
        return self.install_mod(
            pack_id,
            guid,
            repo=repo,
            version=version,
            version_raw=version_raw,
            progress=progress,
            resolve_conflicts=resolve_conflicts, resolve_dependencies=resolve_dependencies,
            resolve_companions=resolve_companions, resolve_unowned_folders=resolve_unowned_folders,
        )

    def update_mods(
        self,
        pack_id: str,
        guids: list[str],
        progress: ProgressFn | None = None,
        *,
        resolve_conflicts: ConflictResolver | None = None,
        resolve_dependencies: DependencyResolver | None = None,
        resolve_companions: CompanionResolver | None = None,
        resolve_unowned_folders: UnownedFolderResolver | None = None,
    ) -> tuple[list[PinnedMod], list[str]]:
        """Update each mod of ``guids`` in the pack, carrying on past mods that fail.

        With ``resolve_dependencies``, the updates and what they need are reviewed together.
        Return the updated pins and a ``"guid: reason"`` line for each mod that could not be updated.
        """
        updated: list[PinnedMod] = []
        failures: list[str] = []
        staged = {}
        not_downloaded: set[str] = set()
        self.packs.check_recovery(pack_id)
        for index, guid in enumerate(guids, start=1):
            try:
                pin = self.packs.get(pack_id).find_mod(guid)
                if pin and (pin.updates_paused or pin.skipped_version) and not pin.offered_update(
                    find_entry(self.catalog, guid, pin.repo), prereleases=self.config.prerelease_updates,
                ):
                    continue
                if progress:
                    progress(f"Updating {guid} ({index}/{len(guids)})…")
                if resolve_dependencies and pin:
                    entry = find_entry(self.catalog, guid, pin.repo)
                    raw = pin.offered_update(entry, prereleases=self.config.prerelease_updates)
                    if raw:
                        staged[guid] = self._cache_release(guid, pin.repo, version_id(raw), raw, progress)
                else:
                    updated.append(self.update_mod(
                        pack_id, guid, progress=progress, resolve_conflicts=resolve_conflicts,
                        resolve_companions=resolve_companions, resolve_unowned_folders=resolve_unowned_folders,
                    ))
            except ChangeCancelled as exc:
                log.info("Did not update %s in pack %s: %s", guid, pack_id, exc)
            except Exception as exc:
                log.warning("Could not update %s in pack %s: %s", guid, pack_id, exc)
                failures.append(f"{guid}: {str(exc).strip() or type(exc).__name__}")
                not_downloaded.add(guid)
        if staged:
            done, failed = self._install_staged_updates(
                pack_id, staged, not_downloaded, resolve_dependencies,
                progress=progress, resolve_conflicts=resolve_conflicts, resolve_companions=resolve_companions,
                resolve_unowned_folders=resolve_unowned_folders,
            )
            updated.extend(done)
            failures.extend(failed)
        return updated, failures

    def _install_staged_updates(
        self, pack_id: str, staged: dict[str, tuple[str, str]], failed: set[str], ask: DependencyResolver, *,
        progress: ProgressFn | None, resolve_conflicts: ConflictResolver | None,
        resolve_companions: CompanionResolver | None = None,
        resolve_unowned_folders: UnownedFolderResolver | None = None,
    ) -> tuple[list[PinnedMod], list[str]]:
        """Install the downloaded updates ``staged`` maps to their library key and repository.

        Updates can need each other, so each attempt is applied as a whole. One that fails is undone and repeated
        without the mod that failed and the mods that need its update. ``failed`` names the updates that failed before.
        """
        staged = dict(staged)
        failures: list[str] = []
        failed = set(failed)
        answers: list[tuple[frozenset, bool | None]] = []
        chosen: dict[FileConflict, bool] = {}
        wanted: dict[tuple[str, str], bool] = {}
        set_aside: dict[tuple[str, ...], bool] = {}

        def ask_once(review: DependencyPlan) -> bool | None:
            nonlocal plan
            plan = review
            choices = review.choices()
            for seen, answer in answers:
                if choices <= seen or (answer is False and choices - {(APPLY,)} <= seen):
                    return answer
            answer = ask(review)
            answers.append((choices, answer))
            return answer

        def conflicts_once(conflicts: list[FileConflict]) -> set[FileConflict]:
            if new := [conflict for conflict in conflicts if conflict not in chosen]:
                use_new = set(resolve_conflicts(new) or ())
                chosen.update((conflict, conflict in use_new) for conflict in new)
            return {conflict for conflict in conflicts if chosen[conflict]}

        def companion_once(pack_id: str, guid: str, companion: Companion) -> bool:
            asked = (guid, companion.guid)
            if asked not in wanted:
                wanted[asked] = resolve_companions(pack_id, guid, companion)
            return wanted[asked]

        def unowned_once(guid: str, folders: list[str]) -> bool:
            asked = (guid, *folders)
            if asked not in set_aside:
                set_aside[asked] = resolve_unowned_folders(guid, folders)
            return set_aside[asked]

        def drop(guids: Collection[str], reason: str = "") -> None:
            for guid in [guid for guid in staged if guid in guids]:
                del staged[guid]
                failed.add(guid)
                if reason:
                    log.warning("Could not update %s in pack %s: %s", guid, pack_id, reason)
                    failures.append(f"{guid}: {reason}")

        def stopped_by(dependencies: Collection[str]) -> set[str]:
            """Return the staged updates that only work with a change to one of ``dependencies``."""
            wanted = set(dependencies)
            if not wanted:
                return set()
            return {
                guid for guid, key in roots.items()
                if wanted & Resolution(self, pack_id, {guid: key}).solve(guid).changed_mods()
            } or plan.roots_needing(wanted)

        resolver = conflicts_once if resolve_conflicts is not None else None
        while staged:
            pack = self.packs.get(pack_id)
            roots = {g: key for g, (key, _) in staged.items() if pack.find_mod(g).enabled}
            updating = ""
            updated: list[PinnedMod] = []
            plan = DependencyPlan(pack.name)
            try:
                plan = Resolution(self, pack_id, roots).solve(pack.name)
                held_back = failed & (plan.cached.keys() | plan.fetch.keys())
                if needing := stopped_by(held_back):
                    drop(needing, f"needs an update of {', '.join(sorted(held_back))} that wasn't installed")
                    continue
                with self.packs.changes(pack_id):
                    self.review_dependencies(pack_id, plan, ask_once, progress=progress, resolve_conflicts=resolver)
                    current = self.packs.get(pack_id)
                    for guid, (key, repo) in staged.items():
                        # Preserve the choice just approved for a previously disabled dependency.
                        if guid not in roots and current.find_mod(guid).enabled:
                            continue
                        updating = guid
                        updated.append(self.add_library_mod_to_pack(
                            pack_id, guid, key, repo=repo, progress=progress, resolve_conflicts=resolver,
                            resolve_companions=companion_once if resolve_companions is not None else None,
                            resolve_unowned_folders=unowned_once if resolve_unowned_folders is not None else None,
                        ))
                    updating = ""
                return updated, failures
            except ChangeCancelled as exc:
                if not updating:
                    return [], failures
                log.info("Did not update %s in pack %s: %s", updating, pack_id, exc)
                drop({updating})
            except BulkRollbackError:
                raise
            except Exception as exc:
                # A dependency that can't be changed only stops the updates that need it.
                stopped = {updating} if updating else stopped_by({exc.dependency} if hasattr(exc, "dependency") else ())
                drop(stopped or set(staged), str(exc).strip() or type(exc).__name__)
        return [], failures

    def updatable_guids(self, pack: ModPack) -> list[str]:
        """Return the GUIDs of ``pack``'s mods that Update all would update."""
        prereleases = self.config.prerelease_updates
        return [
            pinned.guid for pinned in pack.mods
            if pinned.offered_update(find_entry(self.catalog, pinned.guid, pinned.repo), prereleases=prereleases)
        ]

    def set_mod_enabled(
        self, pack_id: str, guid: str, enabled: bool, *, resolve_conflicts: ConflictResolver | None = None,
    ) -> ModPack:
        self.packs.check_recovery(pack_id)
        pack = self.packs.get(pack_id)
        targets = [guid, *sorted(tied_pack_guids(pack, (guid,)) - {guid})]
        for target in targets:
            self._set_bulk_mod_enabled(pack_id, target, enabled, resolve_conflicts)
        return self.packs.get(pack_id)

    def set_all_mods_enabled(
        self, pack_id: str, enabled: bool, progress: ProgressFn | None = None,
        *, on_changed: Callable[[str, bool], None] | None = None,
        resolve_conflicts: ConflictResolver | None = None,
    ) -> tuple[int, list[str]]:
        """Change only differing pins, committing each mod after its files succeed."""
        return self.set_mods_enabled(
            pack_id, enabled, progress=progress, on_changed=on_changed, resolve_conflicts=resolve_conflicts,
        )

    def set_mods_enabled(
        self, pack_id: str, enabled: bool, *, guids: set[str] | None = None,
        progress: ProgressFn | None = None,
        on_changed: Callable[[str, bool], None] | None = None,
        resolve_conflicts: ConflictResolver | None = None,
    ) -> tuple[int, list[str]]:
        self.packs.check_recovery(pack_id)
        pack = self.packs.get(pack_id)
        target_guids = tied_pack_guids(pack, guids) if guids is not None else None
        pending = [mod.guid for mod in pack.mods
                   if mod.enabled != enabled and (target_guids is None or mod.guid in target_guids)]
        failures: list[str] = []
        changed = 0
        verb = "Enabling" if enabled else "Disabling"
        for index, guid in enumerate(pending, 1):
            if progress:
                progress(f"{verb} mods: {index}/{len(pending)} — {pack.name}")
            try:
                self._set_bulk_mod_enabled(pack_id, guid, enabled, resolve_conflicts)
                changed += 1
                if on_changed:
                    on_changed(guid, enabled)
            except Exception as exc:
                log.exception("Could not change %s in %s", guid, pack_id)
                failures.append(f"{guid}: {exc}")
                # A failed rollback needs manual recovery; preserve its files and
                # stop instead of performing further writes to this profile.
                if isinstance(exc, BulkRollbackError):
                    break
        return changed, failures

    def pack_history(self, pack_id: str, *, guid: str = "") -> list[PackHistoryEntry]:
        """Return recorded history entries for ``pack_id`` (newest first), optionally for one mod."""
        entries = load_pack_history(self.packs.pack_dir(pack_id), guid=guid)
        resolved: list[PackHistoryEntry] = []
        for entry in entries:
            if entry.mod_name:
                resolved.append(entry)
                continue
            resolved.append(
                PackHistoryEntry(
                    timestamp=entry.timestamp,
                    action=entry.action,
                    guid=entry.guid,
                    mod_name=self.mod_display_name(entry.guid),
                    from_version=entry.from_version,
                    to_version=entry.to_version,
                )
            )
        return resolved

    def _record_pin_change_history(self, pack_id: str, previous: PinnedMod | None, pinned: PinnedMod,
                                   required_by: str = "") -> None:
        stamp = utc_timestamp()
        mod_name = self.mod_display_name(
            pinned.guid,
            plugin_folders=list(pinned.plugin_folders),
            repo=pinned.repo,
            library_entries=(),
        )
        new_version = pinned.version_raw or pinned.version
        events: list[PackHistoryEntry] = []
        if previous is None:
            events.append(
                PackHistoryEntry(
                    timestamp=stamp,
                    action="added",
                    guid=pinned.guid,
                    mod_name=mod_name,
                    to_version=new_version,
                )
            )
        else:
            if previous.version != pinned.version:
                events.append(
                    PackHistoryEntry(
                        timestamp=stamp,
                        action="updated",
                        guid=pinned.guid,
                        mod_name=mod_name,
                        from_version=previous.version_raw or previous.version,
                        to_version=new_version,
                    )
                )
            if previous.enabled != pinned.enabled:
                events.append(
                    PackHistoryEntry(
                        timestamp=stamp,
                        action="enabled" if pinned.enabled else "disabled",
                        guid=pinned.guid,
                        mod_name=mod_name,
                        to_version=new_version,
                    )
                )
        if events:
            record_pack_history_batch(self.packs.pack_dir(pack_id), [replace(e, required_by=required_by) for e in events])

    def _set_bulk_mod_enabled(
        self, pack_id: str, guid: str, enabled: bool, resolve_conflicts: ConflictResolver | None = None,
        *, required_by: str = "",
    ) -> None:
        pack = self.packs.get(pack_id)
        pinned = pack.find_mod(guid)
        if pinned is None:
            raise FileNotFoundError(guid)
        if pinned.enabled == enabled:
            return
        extracted = self.library.mod_extracted(guid, self.library.pinned_key(pinned))
        # A selection can precede installation. Only usable extracted files
        # can be staged here; retain missing selections and their folder names.
        install = enabled and extracted.is_dir() and any(extracted.rglob("*.dll"))
        pinned.enabled = enabled
        self._change_pack_mod(pack_id, pinned, extracted, install=install, resolve_conflicts=resolve_conflicts, required_by=required_by)

    def _set_aside_folders(self, pack_id: str, folders: list[Path]) -> None:
        """Move plugin folders no mod owned to a new dated ``replaced-folders`` folder of the profile."""
        parent = self.packs.pack_dir(pack_id) / REPLACED_FOLDERS_DIR
        parent.mkdir(parents=True, exist_ok=True)
        target = Path(tempfile.mkdtemp(prefix=datetime.now().strftime("%Y%m%d-%H%M%S-"), dir=parent))
        for folder in folders:
            replace_path(folder, target / folder.name)
            log.info("Moved plugin folder %s no mod owned in profile %s to %s", folder.name, pack_id, target)

    def _change_pack_mod(self, pack_id: str, pinned: PinnedMod, extracted: Path, **options) -> None:
        with self.packs.changes(pack_id) as group:
            marker, record = group.stack.enter_context(self._stage_mod_change(
                pack_id, pinned, extracted, group_id=group.identifier, step=len(group.markers) + 1, **options,
            ))
            group.markers.add(marker)
            group.after_commit.append(record)

    @contextmanager
    def _stage_mod_change(
        self, pack_id: str, pinned: PinnedMod, extracted: Path, *,
        group_id: str, step: int, install: bool, remove: bool = False, repair: bool = False,
        require_artifact: bool = False, required_by: str = "", cache_target: Path | None = None,
        taken_from: str = "",
        resolve_conflicts: ConflictResolver | None = None,
        resolve_unowned_folders: UnownedFolderResolver | None = None,
    ):
        """Stage files before replacing a pin, retaining backups if rollback fails.

        Files players and mods changed in the old folders are carried into the staged copy. A folder in
        the way that no mod of the pack owns is moved aside to ``replaced-folders`` when ``resolve_unowned_folders``
        allows it. Folders the mod ``taken_from`` owns become this mod's, with the files changed in them.
        """
        self.packs.check_recovery(pack_id)
        pack = self.packs.get(pack_id)
        previous = pack.find_mod(pinned.guid)
        if previous:
            pinned.updates_paused = previous.updates_paused
            skipped = previous.skipped_version
            source_changed = previous.repo != pinned.repo and not same_repo(previous.repo, pinned.repo)
            if skipped and (source_changed or version_key(pinned.version) >= version_key(skipped)):
                skipped = ""
            pinned.skipped_version = skipped
        if install or require_artifact or cache_target is not None:
            self._check_artifact_recovery(cache_target if cache_target is not None else extracted.parent)
        artifact_folders = (
            [item.name for item in extracted.iterdir() if item.is_dir()]
            if install or require_artifact else []
        )
        if require_artifact and not any(any((extracted / name).rglob("*.dll")) for name in artifact_folders):
            raise FileNotFoundError(f"No extracted plugin folders for {pinned.guid} {pinned.version}")
        folders = artifact_folders if install else []
        donor = pack.find_mod(taken_from) if taken_from and previous is None else None
        shipped_names = {name.casefold() for name in artifact_folders}
        taken = [name for name in donor.plugin_folders if name.casefold() in shipped_names] if donor else []
        if taken:
            donor.plugin_folders = [name for name in donor.plugin_folders if name not in taken]
        affected = set(previous.plugin_folders if previous else taken) | set(folders)
        if len({name.casefold() for name in artifact_folders}) != len(artifact_folders):
            raise ValueError("Plugin folder names differ only by case.")
        reserved = {"CON", "PRN", "AUX", "NUL"} | {
            f"{prefix}{i}" for prefix in ("COM", "LPT") for i in range(1, 10)
        }
        if any(not name or name in (".", "..") or Path(name).name != name
               or name != name.rstrip(" .") or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name)
               or name.split(".", 1)[0].upper() in reserved for name in affected | set(artifact_folders)):
            raise ValueError("Invalid plugin folder name.")
        plugins = self.packs.plugins_dir(pack_id)
        pack_dir = self.packs.pack_dir(pack_id)
        if (pack_dir.resolve() != self.paths.packs_dir.resolve() / pack_dir.name
                or plugins.resolve() != pack_dir.resolve() / "instance" / "BepInEx" / "plugins"):
            raise ValueError("Linked profile folders cannot be changed.")
        affected_names = {folder.casefold() for folder in affected}
        overlaps = sorted({(name, other.guid) for other in pack.mods if other.guid != pinned.guid
                           for name in other.plugin_folders
                           if name.casefold() in affected_names})
        if overlaps:
            owners = ", ".join(f"{name} belongs to {self.mod_display_name(guid)} ({guid})" for name, guid in overlaps)
            raise ValueError(f"Plugin folders are shared with another mod: {owners}. Remove or change that mod first.")
        if any((plugins / name).resolve() != plugins.resolve() / name for name in affected):
            raise ValueError("Linked plugin folders cannot be changed.")
        # Use the actual old spelling once when a new artifact changes only case.
        present = sorted(
            item.name for item in plugins.iterdir() if item.name.casefold() in affected_names
        ) if plugins.is_dir() else []
        if len({name.casefold() for name in present}) != len(present):
            raise ValueError("Existing plugin folder names differ only by case.")
        if self.packs.manifest_path(pack_id).resolve() != pack_dir.resolve() / "modpack.json":
            raise ValueError("Linked profile manifests cannot be changed.")
        owned = {name.casefold() for name in (previous.plugin_folders if previous else taken)}
        untracked = [name for name in present if name.casefold() not in owned]
        if untracked:
            if resolve_unowned_folders is None or not resolve_unowned_folders(pinned.guid, untracked):
                raise ValueError(
                    "Plugin folders are not owned by any mod in this pack: " + ", ".join(untracked)
                    + ". Move or delete them in the profile's plugins folder, then try again."
                )
            # They move with the transaction's backups, so a failed change restores them.
            log.info("Setting aside unowned plugin folders of profile %s: %s", pack_id, ", ".join(untracked))
        if folders and any(path.is_symlink() or path.resolve() != path.absolute()
                           for path in chain((extracted,), extracted.rglob("*"))):
            raise ValueError("Linked library files cannot be installed.")
        work = Path(tempfile.mkdtemp(prefix=".bulk-", dir=self.packs.pack_dir(pack_id)))
        staged = work / "staged"
        backup = work / "backup"
        cache_backup = work / "library-backup"
        cache_source = extracted.parent if cache_target is not None else None
        cache_present = cache_target is not None and cache_target.exists()
        cache_installed = False
        moved: list[str] = []
        installed: list[str] = []
        preserve = False
        committed = False
        try:
            staged.mkdir()
            backup.mkdir()
            # Copy before touching the profile. Large files stay off the UI thread.
            for name in folders:
                shutil.copytree(extracted / name, staged / name)
            # Files in folders no mod owned are not this mod's to carry over.
            files = self._plan_carried_files(pack_id, previous, pinned.guid, extracted if install else None,
                                             folders, [name for name in present if name not in untracked],
                                             replace(donor, plugin_folders=taken) if taken else None)
            overlay_kept_files(files, ask_conflicts([files], resolve_conflicts), staged)
            # Kept files can also remain in a folder the new package dropped, or of a disabled mod.
            # The pin keeps owning such a folder, so a later version or removal can still replace it.
            kept_only = sorted(item.name for item in staged.iterdir() if item.name not in folders)
            if remove and kept_only:
                raise ValueError("This mod has files to preserve. Disable it instead or move those files first.")
            folders = [*folders, *kept_only]
            if folders:
                plugins.mkdir(parents=True, exist_ok=True)
            manifest = work / "modpack.json"
            original_manifest = self.packs.manifest_path(pack_id).read_bytes()
            (work / "original-modpack.json").write_bytes(original_manifest)
            if install or require_artifact:
                shipped = {name.casefold() for name in artifact_folders}
                pinned.plugin_folders = [
                    *artifact_folders, *(name for name in kept_only if name.casefold() not in shipped),
                ]
            if previous is None:
                pinned.added_at = datetime.now(timezone.utc).isoformat()
            else:
                pinned.added_at = previous.added_at
                pinned.updated_at = previous.updated_at
                if previous.version != pinned.version:
                    pinned.updated_at = datetime.now(timezone.utc).isoformat()
            if repair:
                # Later pins win shared files during sync. Retain the imported order.
                pack.mods = [pinned if mod.guid == pinned.guid else mod for mod in pack.mods]
            else:
                pack.mods = [mod for mod in pack.mods if mod.guid != pinned.guid]
                if not remove:
                    pack.mods.append(pinned)
                pack.mods.sort(key=lambda mod: mod.guid.lower())
            planned_manifest = (json.dumps(pack.to_dict(), indent=2) + "\n").encode("utf-8")
            manifest.write_bytes(planned_manifest)
            (work / "planned-modpack.json").write_bytes(planned_manifest)
            # Write all recovery facts before the first profile mutation. File
            # presence remains meaningful even if interrupted between renames.
            plan = {
                "pack_id": pack_id, "guid": pinned.guid, "enabled": pinned.enabled,
                "group_id": group_id, "step": step,
                "profile_plugins": str(plugins),
                "profile_manifest": str(self.packs.manifest_path(pack_id)),
                "originally_present": present,
                "affected_folders": sorted(affected), "install_folders": folders,
            }
            if cache_target is not None:
                plan.update(library_artifact=str(cache_target), library_backup=str(cache_backup),
                            library_originally_present=cache_present)
            (work / "transaction.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
            marker = work / "recovery-required.txt"
            marker.write_text(
                f"Interrupted mod change: {pinned.guid} in profile {pack_id}.\n"
                f"Group {group_id}, step {step}. Check all .bulk-* folders with this group ID.\n"
                "Restore unresolved steps in descending order, highest step first. Do not play between steps.\n"
                "Do not play or change this profile until recovery is complete. Close the synchronizer first.\n"
                f"Before recovery, make a separate copy of this entire profile, including {work.name}.\n"
                "transaction.json records affected folders, which existed before the change, and which were to be installed.\n"
                "original-modpack.json and planned-modpack.json are the exact before/after manifest snapshots.\n"
                "Compare the profile's modpack.json with both snapshots: matching the original means its selection was not committed; "
                "matching the planned means it was committed. Neither match means later changes or damage: stop and seek help. "
                "A manifest match alone does not prove the plugin files are consistent.\n"
                "To restore the original state, inspect each affected folder in transaction.json:\n"
                "Case-only renames alias one folder on Windows. Remove a replacement spelling only when its "
                "original backup exists, before restoring that backup. Never remove an alias already restored.\n"
                "- If originally present and backup/<folder> exists, preserve any current plugin folder separately, "
                "then restore that backup folder to profile_plugins/<folder>.\n"
                "- If originally present but no backup exists, do not delete or replace the current folder. "
                "It may not have been moved yet, or may already have been restored. Verify it against a known-good copy; "
                "if missing or uncertain, stop and seek help.\n"
                "- If originally absent, preserve and remove any newly created profile_plugins/<folder>.\n"
                "Leave every unaffected folder alone. After the original folders are restored and verified, "
                "replace the profile manifest with original-modpack.json.\n"
                "Only after verifying both files and manifest may you remove recovery-required.txt and restart the synchronizer. "
                "Keep the separate copy until the recovered profile has been tested. Deleting the marker alone is not a repair.\n",
                encoding="utf-8",
            )
            if cache_target is not None:
                with marker.open("a", encoding="utf-8") as instructions:
                    instructions.write(
                        "This local import also changes the library artifact recorded in transaction.json. "
                        "Before restarting or preparing any profile that uses it, restore its original cache: "
                        "if library_backup exists, preserve/remove the current library_artifact and move that "
                        "backup back to library_artifact. If originally present without a backup, leave the "
                        "current artifact alone and verify it as it may already be restored. If originally "
                        "absent, preserve/remove the newly created artifact. Keep the separate copy until verified.\n"
                    )
            preserve = True
            try:
                for name in present:
                    target = plugins / name
                    if target.exists():
                        replace_path(target, backup / name)
                        moved.append(name)
                if cache_target is not None:
                    cache_target.parent.mkdir(parents=True, exist_ok=True)
                    if cache_present:
                        replace_path(cache_target, cache_backup)
                    replace_path(cache_source, cache_target)
                    cache_installed = True
                for name in folders:
                    replace_path(staged / name, plugins / name)
                    installed.append(name)
                # Atomic replacement also avoids a truncated manifest on save failure.
                replace_path(manifest, self.packs.manifest_path(pack_id))

                def record():
                    if install:
                        save_records(pack_dir, [(files, self.library.pinned_key(pinned))],
                                     asked=resolve_conflicts is not None)
                    if remove:
                        record_pack_history_batch(pack_dir, [PackHistoryEntry(
                            timestamp=utc_timestamp(), action="removed", guid=pinned.guid,
                            mod_name=self.mod_display_name(pinned.guid, plugin_folders=previous.plugin_folders,
                                                           repo=previous.repo),
                            from_version=previous.version_raw or previous.version,
                        )])
                        drop_record(pack_dir, pinned.guid)
                    else:
                        self._record_pin_change_history(pack_id, previous, pinned, required_by)

                yield marker, record
                committed = True
                preserve = False
            except BulkRollbackError:
                # A later rollback failed. Preserve earlier snapshots for manual recovery.
                raise
            except Exception as original:
                try:
                    for name in installed:
                        remove_folder(plugins / name)
                    for name in moved:
                        replace_path(backup / name, plugins / name)
                    if cache_target is not None:
                        # Backup presence also covers a rename that succeeded
                        # before an exception was reported to the caller.
                        if cache_backup.exists():
                            if cache_target.exists():
                                remove_folder(cache_target)
                            replace_path(cache_backup, cache_target)
                        elif not cache_present and (cache_installed or not cache_source.exists()):
                            if cache_target.exists():
                                remove_folder(cache_target)
                    active_manifest = self.packs.manifest_path(pack_id)
                    if active_manifest.read_bytes() != original_manifest:
                        restored_manifest = work / "restore-modpack.json"
                        restored_manifest.write_bytes(original_manifest)
                        replace_path(restored_manifest, active_manifest)
                except Exception as rollback:
                    preserve = True
                    raise BulkRollbackError(
                        f"{original}; recovery failed: {rollback}. Backup retained at {work}. "
                        f"Close the synchronizer and follow {marker} before playing."
                    ) from rollback
                preserve = False
                raise
        finally:
            kept_in_backup: list[str] = []
            if committed and not preserve and untracked:
                try:
                    self._set_aside_folders(pack_id, [backup / name for name in untracked])
                except OSError:
                    # The change is done; what could not move stays in its backup, which is then kept.
                    kept_in_backup = [name for name in untracked if (backup / name).exists()]
                    log.warning("Could not move %s out of %s", ", ".join(kept_in_backup), backup, exc_info=True)
            if not preserve:
                # A cleanup failure must not undo an already committed change.
                try:
                    note = "Completed or rolled back. Cleanup only.\n"
                    if kept_in_backup:
                        note = (
                            f"Completed. Plugin folders no mod owned are kept in backup/: {', '.join(kept_in_backup)}; "
                            f"any others are in {REPLACED_FOLDERS_DIR}. Move them out before deleting this folder.\n"
                        )
                    (work / "recovery-resolved.txt").write_text(note, encoding="utf-8")
                except OSError:
                    log.warning("Could not mark completed mod change at %s", work, exc_info=True)
                try:
                    (work / "recovery-required.txt").unlink(missing_ok=True)
                except OSError:
                    log.warning("Could not remove completed recovery marker at %s", work, exc_info=True)
                try:
                    if not kept_in_backup:
                        shutil.rmtree(work)
                except OSError:
                    log.warning("Could not remove bulk staging folder %s", work, exc_info=True)

    def _plan_carried_files(
        self, pack_id: str, previous: PinnedMod | None, guid: str, extracted: Path | None,
        folders: list[str], present: list[str], donor: PinnedMod | None = None,
    ) -> FilePlan:
        previous = previous or donor
        baseline = load_baselines(self.packs.pack_dir(pack_id)).get(donor.guid if donor else guid)
        if baseline is None and previous is not None:
            # Packs prepared before the record existed match the previously pinned package.
            key = self.library.pinned_key(previous)
            if self.library.has_mod(previous.guid, key):
                baseline = baseline_from_package(
                    self.library.mod_extracted(previous.guid, key), previous.plugin_folders,
                )
        return plan_mod_files(guid, extracted, folders, self.packs.plugins_dir(pack_id), present, baseline)

    def bulk_recovery_path(self, pack_id: str) -> Path | None:
        return self.packs.recovery_path(pack_id)

    def _artifact_recovery_paths(self) -> dict[Path, Path]:
        """Index retained cache transactions by their exact artifact directory."""
        artifacts: dict[Path, Path] = {}
        for marker in self.paths.packs_dir.glob("*/.bulk-*/recovery-required.txt"):
            if (marker.parent / "recovery-resolved.txt").exists():
                continue
            try:
                plan = json.loads((marker.parent / "transaction.json").read_text(encoding="utf-8"))
                if not isinstance(plan, dict):
                    raise ValueError("Recovery facts must be an object")
                recorded = plan.get("library_artifact")
                if recorded is None:
                    continue  # Ordinary bulk-enable changes do not modify the cache.
                if not isinstance(recorded, str) or not Path(recorded).is_absolute():
                    raise ValueError("Recovery artifact path must be absolute")
            except (OSError, ValueError):
                log.warning("Could not read library recovery facts at %s", marker.parent, exc_info=True)
                continue
            artifacts[Path(recorded)] = marker
        return artifacts

    def _check_artifact_recovery(self, artifact_dir: Path, recovery: dict[Path, Path] | None = None) -> None:
        """Do not reuse a shared cache whose retained transaction needs recovery."""
        recovery = self._artifact_recovery_paths() if recovery is None else recovery
        artifact_dir = artifact_dir.absolute()
        if artifact_dir in recovery:
            marker = recovery[artifact_dir]
            raise BulkRollbackError(f"This library artifact needs recovery before it can be used. See {marker}")

    def prepare_pack(
        self, pack_id: str, progress: ProgressFn | None = None,
        *, resolve_conflicts: ConflictResolver | None = None,
    ) -> Path:
        self.packs.check_recovery(pack_id)
        pack = self.packs.get(pack_id)
        with log_duration(log, f"prepare pack {pack_id} ({pack.name})"):
            if progress:
                progress("Preparing BepInEx…")
            bx_version, bx_extracted = ensure_bepinex(
                self.library,
                self.http,
                version=pack.bepinex or DEFAULT_BEPINEX_VERSION,
                progress=progress,
            )
            if pack.bepinex != bx_version:
                pack.bepinex = bx_version
                self.packs.save(pack)
            if progress:
                progress("Installing BepInEx into the pack…")
            instance = self.packs.instance_dir(pack_id)
            preloader = ensure_instance_bepinex(instance, bx_extracted)
            self.resolve_pack_artifacts(pack_id, progress=progress, resolve_conflicts=resolve_conflicts)
            sync_pack_patchers(self.packs.get(pack_id), instance / "BepInEx" / "patchers", self.library)
            return preloader

    def resolve_pack_artifacts(
        self, pack_id: str, progress: ProgressFn | None = None,
        *, resolve_conflicts: ConflictResolver | None = None, sync_plugins: bool = True,
    ) -> None:
        """Cache the pack's mods in the library; with sync_plugins, also copy them into its instance."""
        self.packs.check_recovery(pack_id)
        pack = self.packs.get(pack_id)
        recovery = self._artifact_recovery_paths()
        for pinned in pack.mods:
            if pinned.enabled:
                effective_repo = pinned.repo or self._download_repo(pinned)
                key = self.library.artifact_key(pinned.guid, pinned.version, effective_repo)
                self._check_artifact_recovery(self.library.mod_dir(pinned.guid, key), recovery)
        total = len(pack.mods)
        missing = 0
        log.info("Resolving %s mod(s) for pack %s (%s)", total, pack_id, pack.name)
        for index, pinned in enumerate(pack.mods, start=1):
            if progress:
                progress(f"Resolving {pinned.guid} ({index}/{total})…")
            if not pinned.repo:
                pinned.repo = self._download_repo(pinned)
                if pinned.repo:
                    log.info("Filled repo for %s: %s", pinned.guid, pinned.repo)
            key = self.library.pinned_key(pinned)
            if artifact_ready(self.library, pinned.guid, key):
                log.info("Library hit %s %s", pinned.guid, key)
                meta = self.library.read_mod_meta(pinned.guid, key)
                if meta and not pinned.plugin_folders:
                    pinned.plugin_folders = list(meta.plugin_folders)
                continue
            if not pinned.repo:
                missing += 1
                log.warning(
                    "Leaving %s %s as missing: not in the library and no repo",
                    pinned.guid,
                    pinned.version,
                )
                if progress:
                    progress(f"Missing {pinned.guid} — import a file later")
                continue
            try:
                log.info(
                    "Fetching %s %s from %s",
                    pinned.guid,
                    pinned.version,
                    pinned.repo,
                )
                ensure_mod_artifact(
                    self.library,
                    self.http,
                    guid=pinned.guid,
                    repo=pinned.repo,
                    version=pinned.version,
                    version_raw=pinned.version_raw or pinned.version,
                    plugin_folders=pinned.plugin_folders or None,
                    progress=progress,
                )
            except Exception as exc:
                missing += 1
                log.warning(
                    "Leaving %s %s as missing: %s",
                    pinned.guid,
                    pinned.version,
                    exc,
                )
                if progress:
                    progress(f"Missing {pinned.guid} — import a file later")
                continue
            meta = self.library.read_mod_meta(pinned.guid, self.library.pinned_key(pinned))
            if meta and not pinned.plugin_folders:
                pinned.plugin_folders = list(meta.plugin_folders)
        self.packs.save(pack)
        if sync_plugins:
            pack, self.unmatched_folders = self._repair_package_folders(pack)
            plugins = self.packs.plugins_dir(pack_id)
            plugins.mkdir(parents=True, exist_ok=True)
            sync_pack_plugins(
                pack, plugins, self.library, self.packs.pack_dir(pack_id), resolve_conflicts,
                leave=self.unmatched_folders,
            )
        log.info("Resolved pack %s: %s missing of %s", pack_id, missing, total)

    def play(
        self, pack_id: str, progress: ProgressFn | None = None,
        *, resolve_conflicts: ConflictResolver | None = None,
    ):
        game_dir = self.game_dir()
        if game_dir is None:
            raise FileNotFoundError("Sailwind.exe not found. Set the game path in Settings.")
        log.info("Play pack %s from %s", pack_id, game_dir)
        preloader = self.prepare_pack(pack_id, progress=progress, resolve_conflicts=resolve_conflicts)
        pack = self.packs.get(pack_id)
        _, bx_extracted = ensure_bepinex(
            self.library,
            self.http,
            version=pack.bepinex or DEFAULT_BEPINEX_VERSION,
            progress=progress,
        )
        search_path = coop_dll_search_path(pack, self.packs.plugins_dir(pack_id))
        if progress:
            progress("Installing Doorstop into the game folder…")
        restore_flat_settings(game_dir)
        if not doorstop_installed(game_dir):
            install_doorstop(game_dir, bx_extracted, preloader, dll_search_path=search_path)
        else:
            write_doorstop_config(game_dir, preloader, dll_search_path=search_path)
        if progress:
            progress("Launching Sailwind…")
        self.config.last_pack_id = pack_id
        self.save_config()
        log.info("Launching Sailwind with pack %s preloader %s", pack_id, preloader)
        return launch_modded(game_dir, preloader, dll_search_path=search_path)

    def play_vanilla(self):
        game_dir = self.game_dir()
        if game_dir is None:
            raise FileNotFoundError("Sailwind.exe not found. Set the game path in Settings.")
        log.info("Launching vanilla Sailwind from %s via Steam", game_dir)
        write_doorstop_config(game_dir, enabled=False)
        restore_flat_settings(game_dir)
        return launch_vanilla(game_dir)

    def pack_doorstop_config(self, pack_id: str, *, enabled: bool = True) -> str | None:
        """The doorstop_config.ini text that points the game at ``pack_id``, or None if the pack is not prepared."""
        instance = self.packs.instance_dir(pack_id)
        preloader = pack_preloader(instance)
        if enabled and not preloader.exists():
            return None
        pack = self.packs.get(pack_id)
        search = coop_dll_search_path(pack, self.packs.plugins_dir(pack_id)) if enabled else None
        return doorstop_config_text(preloader if enabled else None, dll_search_path=search, enabled=enabled)

    def _sailwind_running(self) -> bool:
        if os.name == "nt":
            return window_exists_for_image(GAME_EXE_NAME)
        return linux_game_process_running()

    def install_pack(
        self, pack_id: str, progress: ProgressFn | None = None,
        *, resolve_conflicts: ConflictResolver | None = None,
    ) -> None:
        """Make ``pack_id`` the modpack that every Steam launch of Sailwind loads, without launching it."""
        if self._sailwind_running():
            raise RuntimeError("Close Sailwind before installing a modpack to the base game.")
        game_dir = self.game_dir()
        if game_dir is None:
            raise FileNotFoundError("Sailwind.exe not found. Set the game path in Settings.")
        preloader = self.prepare_pack(pack_id, progress=progress, resolve_conflicts=resolve_conflicts)
        pack = self.packs.get(pack_id)
        missing = self.missing_mods(pack)
        if missing:
            names = ", ".join(mod.guid for mod in missing)
            raise RuntimeError(f"Can't install {pack.name}: these mods aren't downloaded yet: {names}")
        text = self.pack_doorstop_config(pack_id)
        if text is None:
            raise RuntimeError(f"Can't install {pack.name}: its BepInEx files are not ready.")
        if progress:
            progress("Pointing the base game at this modpack…")
        if not doorstop_installed(game_dir):
            _, bx_extracted = ensure_bepinex(
                self.library, self.http,
                version=pack.bepinex or DEFAULT_BEPINEX_VERSION, progress=progress,
            )
            install_doorstop(
                game_dir, bx_extracted, preloader,
                dll_search_path=coop_dll_search_path(pack, self.packs.plugins_dir(pack_id)),
            )
        (game_dir / DOORSTOP_CONFIG).write_text(text, encoding="utf-8")
        self.config.installed_pack_id = pack_id
        self.save_config()
        log.info("Installed pack %s to the base game", pack_id)

    def uninstall_pack(self) -> None:
        """Stop Steam launches from loading the installed modpack. The pack's files are kept."""
        game_dir = self.game_dir()
        if game_dir is not None and doorstop_installed(game_dir):
            write_doorstop_config(game_dir, enabled=False)
        self.config.installed_pack_id = ""
        self.save_config()
        log.info("Uninstalled the modpack from the base game")

    def on_pack_deleted(self, pack_id: str) -> None:
        """Call before deleting a pack: an installed pack is uninstalled first."""
        if self.config.installed_pack_id == pack_id:
            self.uninstall_pack()

    def restore_installed_config(self) -> bool:
        """Point the game back at the installed modpack. Call after Play has started Sailwind."""
        pack_id = self.config.installed_pack_id
        if not pack_id:
            return False
        game_dir = self.game_dir()
        if game_dir is None or not doorstop_installed(game_dir) or not self.packs.exists(pack_id):
            return False
        text = self.pack_doorstop_config(pack_id)
        if text is None:
            return False
        (game_dir / DOORSTOP_CONFIG).write_text(text, encoding="utf-8")
        log.info("Restored the base-game install to pack %s", pack_id)
        return True

    def launch_installed_pack(
        self, progress: ProgressFn | None = None,
        *, resolve_conflicts: ConflictResolver | None = None,
    ):
        """Launch through Steam with the installed modpack. It is prepared again first, as Play does."""
        pack_id = self.config.installed_pack_id
        if not pack_id or not self.packs.exists(pack_id):
            raise RuntimeError("No modpack is installed to the base game.")
        return self.play(pack_id, progress=progress, resolve_conflicts=resolve_conflicts)

    def check_installed_config(self) -> str | None:
        """At startup: return a message if the base-game install is broken, after repairing what can be repaired."""
        pack_id = self.config.installed_pack_id
        if not pack_id:
            return None
        if not self.packs.exists(pack_id):
            self.uninstall_pack()
            return "The modpack installed to the base game was deleted, so Steam launches run vanilla."
        game_dir = self.game_dir()
        if game_dir is None:
            return None
        pack = self.packs.get(pack_id)
        if not doorstop_installed(game_dir):
            return f"{pack.name} is installed to the base game, but Doorstop is missing from the game folder. Install it again."
        expected = self.pack_doorstop_config(pack_id)
        if expected is None:
            return f"{pack.name} is installed to the base game, but its files are not ready. Install it again."
        if read_doorstop_config(game_dir) == expected:
            return None
        self.restore_installed_config()
        return f"Restored {pack.name} as the base-game install after the game folder changed."

    def export_pack(
        self,
        pack_id: str,
        dest: Path,
        bundle: bool = False,
        include_context: bool = False,
        progress: ProgressFn | None = None,
    ) -> Path:
        if bundle and not include_context:
            return self.packs.export_bundle(pack_id, dest, self.library, progress=progress)
        if bundle:
            self.packs.check_recovery(pack_id)
            # Cache everything first so the bundle installs without GitHub or Thunderstore.
            pack = self.packs.get(pack_id)
            bx_version, _ = ensure_bepinex(
                self.library,
                self.http,
                version=pack.bepinex or DEFAULT_BEPINEX_VERSION,
                progress=progress,
            )
            if pack.bepinex != bx_version:
                pack.bepinex = bx_version
                self.packs.save(pack)
            # The bundle is built from the library, so leave the instance's plugins alone:
            # a running game has DLLs there loaded, and Windows won't let them be replaced.
            self.resolve_pack_artifacts(pack_id, progress=progress, sync_plugins=False)
            return self.packs.export_bundle(pack_id, dest, self.library, include_context=True, progress=progress)
        return self.packs.export_json(pack_id, dest)

    def share_pack_text(self, pack_id: str) -> str:
        return encode_pack_share(self.packs.get(pack_id))

    def mod_list_text(self, pack_id: str) -> str:
        pack = self.packs.get(pack_id)
        if not pack.mods:
            return ""
        library_entries = self.library.list_mods()
        packs = [pack]
        entries: list[tuple[str, bool]] = []
        for mod in pack.mods:
            name = self.mod_display_name(
                mod.guid,
                plugin_folders=mod.plugin_folders or None,
                repo=mod.repo,
                library_entries=library_entries,
                packs=packs,
            )
            entries.append((name, mod.enabled))
        entries.sort(key=lambda item: (item[0].casefold(), item[0]))
        lines = [pack.name]
        for name, enabled in entries:
            lines.append(f"- {name}" if enabled else f"- {name} (disabled)")
        return "\n".join(lines)

    def export_mod_list(self, pack_id: str, dest: Path) -> Path:
        text = self.mod_list_text(pack_id)
        if not text:
            raise ValueError("Pack has no mods to export")
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text + "\n", encoding="utf-8")
        return dest

    def import_pack(self, path: Path, progress: ProgressFn | None = None) -> ModPack:
        path = Path(path)
        with log_duration(log, f"import pack {path}"):
            if progress:
                progress("Reading pack file…")
            pack = self.packs.import_file(path, self.library)
            log.info(
                "Imported recipe %s (%s) with %s mod(s) from %s",
                pack.id,
                pack.name,
                len(pack.mods),
                path,
            )
            return self._finish_imported_pack(pack, progress)

    def import_pack_text(self, text: str, progress: ProgressFn | None = None) -> ModPack:
        payload = parse_share_text(text)
        with log_duration(log, "import pack from clipboard"):
            if progress:
                progress("Reading pack…")
            pack = self.packs.import_manifest(payload)
            log.info(
                "Imported recipe %s (%s) with %s mod(s) from clipboard",
                pack.id,
                pack.name,
                len(pack.mods),
            )
            return self._finish_imported_pack(pack, progress)

    def _finish_imported_pack(self, pack: ModPack, progress: ProgressFn | None) -> ModPack:
        if progress:
            progress(f"Resolving {len(pack.mods)} mods…")
        self.resolve_pack_artifacts(pack.id, progress=progress)
        pack = self.packs.get(pack.id)
        added = self.ensure_catalog_mods(pack.mods)
        if added and progress:
            progress(f"Added {len(added)} catalog item(s) from the pack…")
        return pack

    def import_game_plugins(
        self,
        pack_name: str = "Current game",
        plugins_dir: Path | None = None,
        progress: ProgressFn | None = None,
    ) -> GamePluginImportResult:
        game_dir = self.game_dir()
        if plugins_dir is None:
            if game_dir is None:
                raise FileNotFoundError("Sailwind.exe not found. Set the game path in Settings.")
            plugins_dir = game_dir / "BepInEx" / "plugins"
        if not plugins_dir.is_dir():
            raise FileNotFoundError(f"No plugins folder at {plugins_dir}")
        if not self.catalog:
            self.catalog = load_cached_catalog(self.paths) or []
        log_path = plugins_dir.parent / "LogOutput.log"
        if progress:
            progress(f"Scanning {plugins_dir}…")
        scan = scan_plugins_dir(plugins_dir, catalog=self.catalog, log_path=log_path)
        discovered = scan.discovered
        if not discovered:
            if scan.skipped_plugins:
                raise ValueError("No plugins imported. Skipped:\n\n" + "\n\n".join(scan.skipped_plugins))
            raise FileNotFoundError(f"No BepInEx plugins found in {plugins_dir}")
        pack = self.packs.create(pack_name)
        import_stamp = utc_timestamp()
        imported_history: list[PackHistoryEntry] = []
        for plugin in discovered:
            if progress:
                progress(f"Importing {plugin.name} ({plugin.guid} {plugin.version})…")
            if not self.library.has_mod(plugin.guid, plugin.version):
                self.library.ingest_plugin_paths(
                    plugin.guid,
                    plugin.version,
                    plugin.plugin_paths,
                    version_raw=plugin.version_raw,
                    repo=plugin.repo,
                    source_url=plugin.source,
                )
            meta = self.library.read_mod_meta(plugin.guid, plugin.version)
            folders = list(meta.plugin_folders) if meta else [path.name for path in plugin.plugin_paths]
            self.packs.upsert_mod(
                pack.id,
                PinnedMod(
                    guid=plugin.guid,
                    version=plugin.version,
                    repo=plugin.repo,
                    enabled=True,
                    plugin_folders=folders,
                    version_raw=plugin.version_raw,
                    added_at=import_stamp,
                ),
            )
            imported_history.append(
                PackHistoryEntry(
                    timestamp=import_stamp,
                    action="added",
                    guid=plugin.guid,
                    mod_name=self.mod_display_name(
                        plugin.guid,
                        plugin_folders=folders,
                        repo=plugin.repo,
                    ),
                    to_version=plugin.version_raw or plugin.version,
                )
            )
        record_pack_history_batch(self.packs.pack_dir(pack.id), imported_history)
        self.prepare_pack(pack.id, progress=progress)
        if game_dir is not None:
            _copy_matching_configs(
                game_dir / "BepInEx" / "config",
                self.packs.instance_dir(pack.id) / "BepInEx" / "config",
                {plugin.guid for plugin in discovered},
            )
        self.config.last_pack_id = pack.id
        self.save_config()
        return GamePluginImportResult(self.packs.get(pack.id), scan.skipped_plugins)

    def prune_library(self) -> int:
        pinned: set[tuple[str, str]] = set()
        for pack in self.packs.list_packs():
            for mod in pack.mods:
                pinned.add((mod.guid, self.library.pinned_key(mod)))
        return self.library.prune_unused(pinned)

    def cache_targets(self, *, include_imported: bool = False) -> list[Path]:
        """Return the existing files and folders of data the app can download again.

        Packs, settings, custom catalog entries, backups and display names are never included. Mods imported
        from files are included only with ``include_imported``, as they may not be downloadable.
        """
        paths = self.paths
        targets = [
            paths.modlist_file,
            paths.versions_file,
            paths.extra_modlist_file,
            paths.extra_versions_file,
            paths.scanned_versions_file,
            paths.etag_dir,
            paths.library_bepinex,
            paths.updates_dir,
        ]
        if paths.plugin_cache_file.is_file():
            targets.append(paths.plugin_cache_file)
        targets.extend(
            entry.path for entry in self.library.list_mods() if include_imported or artifact_source(entry.meta)
        )
        return [target for target in targets if target.exists()]

    def cache_size(self, *, include_imported: bool = False) -> int:
        return sum(dir_size(target) for target in self.cache_targets(include_imported=include_imported))

    def imported_mods_size(self) -> int:
        """Return the size of the library's mods that were imported from files rather than downloaded."""
        return sum(entry.size_bytes for entry in self.library.list_mods() if not artifact_source(entry.meta))

    def clear_cache(self, progress: ProgressFn | None = None, *, include_imported: bool = False) -> CacheClearResult:
        """Delete the data the app can download again and rebuild the catalog from what is left.

        With ``include_imported``, mods imported from files are deleted too. Files that cannot be deleted are
        skipped and reported in the result.
        """
        result = CacheClearResult(freed_bytes=0)
        for target in self.cache_targets(include_imported=include_imported):
            if target == self.paths.plugin_cache_file:
                continue
            if progress:
                progress(f"Deleting {target.relative_to(self.paths.root)}…")
            size = dir_size(target)
            try:
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            except OSError as exc:
                log.warning("Could not delete cached %s: %s", target, exc)
                result.failures.append(f"{target}: {exc}")
                continue
            result.freed_bytes += size
        with self._plugin_cache_write_lock, self._plugin_cache_lock:
            cache = self.paths.plugin_cache_file
            if cache.is_file():
                try:
                    size = cache.stat().st_size
                    cache.unlink()
                    result.freed_bytes += size
                except OSError as exc:
                    result.failures.append(f"{cache}: {exc}")
            self._disk_plugin_cache.clear()
            self._plugin_cache.clear()
            self._plugin_cache_generation = self._plugin_cache_saved_generation = 0
        self._remove_empty_mod_folders()
        self.paths.ensure()
        self.catalog = load_cached_catalog(self.paths) or []
        self.config.last_catalog_refresh = ""
        self.save_config()
        log.info("Cleared %s bytes of cached data, %s failure(s)", result.freed_bytes, len(result.failures))
        return result

    def _remove_empty_mod_folders(self) -> None:
        if not self.paths.library_mods.is_dir():
            return
        for guid_dir in self.paths.library_mods.iterdir():
            if guid_dir.is_dir() and not any(guid_dir.iterdir()):
                guid_dir.rmdir()

    def _setup_logging(self) -> None:
        setup_logging(self.paths.log_file)


def _takes_repo(pack: ModPack, pinned: PinnedMod, pack_id: str | None) -> bool:
    return pack_id is None or pack.id == pack_id or not pinned.repo


@contextmanager
def _naming_dependency(guid: str):
    """Record on an error which dependency it stopped, so the caller knows what else it affects."""
    try:
        yield
    except Exception as exc:
        if not hasattr(exc, "dependency"):
            exc.dependency = guid
        raise


def _copy_matching_configs(source: Path, dest: Path, guids: set[str]) -> None:
    if not source.is_dir():
        return
    dest.mkdir(parents=True, exist_ok=True)
    bepinex_cfg = source / "BepInEx.cfg"
    if bepinex_cfg.exists():
        shutil.copy2(bepinex_cfg, dest / "BepInEx.cfg")
    wanted = {guid.lower() for guid in guids}
    for cfg in source.glob("*.cfg"):
        stem = cfg.stem.lower()
        if stem in wanted:
            shutil.copy2(cfg, dest / cfg.name)


def _artifact_fingerprint(metadata_mtime: int, extracted: Path) -> tuple[int, tuple[tuple[str, int, int], ...]]:
    dlls: list[tuple[str, int, int]] = []
    if extracted.is_dir():
        for dll in sorted(extracted.rglob("*.dll")):
            st = dll.stat()
            dlls.append((dll.relative_to(extracted).as_posix(), st.st_size, st.st_mtime_ns))
    return (metadata_mtime, tuple(dlls))


def _serialize_plugins(plugins: list[PluginMetadata], extracted: Path) -> list[dict]:
    rows: list[dict] = []
    for plugin in plugins:
        rel: str | None = None
        if plugin.dll is not None:
            try:
                rel = plugin.dll.relative_to(extracted).as_posix()
            except ValueError:
                rel = None
        rows.append({
            "guid": plugin.guid,
            "name": plugin.name,
            "version": plugin.version,
            "dependencies": [[d.guid, d.hard, d.minimum_version] for d in plugin.dependencies],
            "incompatibilities": list(plugin.incompatibilities),
            "dll": rel,
        })
    return rows


def _deserialize_plugins(raw: object, extracted: Path) -> list[PluginMetadata] | None:
    if not isinstance(raw, list):
        return None
    plugins: list[PluginMetadata] = []
    try:
        for item in raw:
            if not isinstance(item, dict):
                return None
            deps_raw = item.get("dependencies", [])
            incomp_raw = item.get("incompatibilities", [])
            if not isinstance(deps_raw, list) or not isinstance(incomp_raw, list):
                return None
            deps_list: list[PluginDependency] = []
            for d in deps_raw:
                if not isinstance(d, list) or len(d) < 2 or not isinstance(d[1], bool):
                    return None
                deps_list.append(PluginDependency(str(d[0]), d[1], str(d[2]) if len(d) > 2 else ""))
            incompats = tuple(str(x) for x in incomp_raw)
            rel = item.get("dll")
            if rel is None:
                dll = None
            else:
                if not isinstance(rel, str):
                    return None
                rel_path = Path(rel)
                if rel_path.is_absolute() or ".." in rel_path.parts:
                    return None
                dll = extracted / rel_path
            plugins.append(PluginMetadata(
                guid=str(item["guid"]),
                name=str(item["name"]),
                version=str(item["version"]),
                dependencies=tuple(deps_list),
                incompatibilities=incompats,
                dll=dll,
            ))
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return plugins


def _guids_from_discovered(discovered, ref) -> list[str]:
    guids: list[str] = []
    for unit in discovered:
        guid = (getattr(unit, "guid", None) or "").strip()
        if guid and guid not in guids:
            guids.append(guid)
    real = [guid for guid in guids if not is_guessed_guid(guid)]
    if real:
        return real
    if guids:
        return guids
    host = "github" if getattr(ref, "is_github", True) else "gitlab"
    return [f"{host}.{ref.full_path.replace('/', '.')}"]
