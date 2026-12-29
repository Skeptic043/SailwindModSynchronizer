from __future__ import annotations

import io
import json
import logging
import re
import shutil
import zipfile
from uuid import uuid4
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from collections.abc import Callable
from pathlib import Path

from sailwind_mod_sync.constants import DEFAULT_BEPINEX_VERSION, DEFAULT_PACK_NAME
from sailwind_mod_sync.http_util import ProgressFn
from sailwind_mod_sync.models import ModPack, PinnedMod
from sailwind_mod_sync.packs.plugin_files import drop_record, record_dir
from sailwind_mod_sync.paths import AppPaths, sanitize_segment

log = logging.getLogger(__name__)

PACK_FILENAME = "modpack.json"
BUNDLE_BEPINEX_DIR = "bepinex"
BUNDLE_CONFIG_DIR = "config"
SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(name: str) -> str:
    slug = SLUG_RE.sub("-", name.strip().lower()).strip("-")
    return slug or "pack"


class BulkRollbackError(RuntimeError):
    """An incomplete mod change retained recovery files for the user."""


@dataclass
class _ChangeGroup:
    pack_id: str
    stack: ExitStack
    identifier: str = field(default_factory=lambda: uuid4().hex)
    markers: set[Path] = field(default_factory=set)
    after_commit: list[Callable[[], None]] = field(default_factory=list)


class PackStore:
    def __init__(self, paths: AppPaths) -> None:
        self.paths = paths
        self._group = ContextVar("pack_changes", default=None)

    @contextmanager
    def changes(self, pack_id: str):
        """Keep each mod's existing rollback scope open until the whole selection succeeds."""
        current = self._group.get()
        if current is not None:
            if current.pack_id != pack_id:
                raise ValueError("Cannot mix profiles in a dependency review")
            yield current
            return
        self.check_recovery(pack_id)
        with ExitStack() as stack:
            group = _ChangeGroup(pack_id, stack)
            token = self._group.set(group)
            try:
                yield group
            finally:
                self._group.reset(token)
        for record in group.after_commit:
            record()

    def list_packs(self) -> list[ModPack]:
        packs: list[ModPack] = []
        if not self.paths.packs_dir.exists():
            return packs
        for directory in sorted(self.paths.packs_dir.iterdir()):
            manifest = directory / PACK_FILENAME
            if not manifest.exists():
                continue
            pack = self._read_manifest(manifest)
            if pack:
                packs.append(pack)
        return packs

    def get(self, pack_id: str) -> ModPack:
        pack = self._read_manifest(self.manifest_path(pack_id))
        if pack is None:
            raise FileNotFoundError(f"ModPack not found: {pack_id}")
        return pack

    def exists(self, pack_id: str) -> bool:
        return self.manifest_path(pack_id).exists()

    def pack_dir(self, pack_id: str) -> Path:
        return self.paths.pack_dir(pack_id)

    def instance_dir(self, pack_id: str) -> Path:
        return self.pack_dir(pack_id) / "instance"

    def plugins_dir(self, pack_id: str) -> Path:
        return self.instance_dir(pack_id) / "BepInEx" / "plugins"

    def manifest_path(self, pack_id: str) -> Path:
        return self.pack_dir(pack_id) / PACK_FILENAME

    def recovery_path(self, pack_id: str) -> Path | None:
        group = self._group.get()
        return next((marker for marker in self.pack_dir(pack_id).glob(".bulk-*/recovery-required.txt")
                     if group is None or marker not in group.markers
                     if not (marker.parent / "recovery-resolved.txt").exists()), None)

    def check_recovery(self, pack_id: str) -> None:
        marker = self.recovery_path(pack_id)
        if marker is not None:
            raise BulkRollbackError(f"This profile needs recovery before playing or changing mods. See {marker}")

    def save(self, pack: ModPack) -> None:
        self.check_recovery(pack.id)
        directory = self.pack_dir(pack.id)
        directory.mkdir(parents=True, exist_ok=True)
        self.manifest_path(pack.id).write_text(
            json.dumps(pack.to_dict(), indent=2) + "\n",
            encoding="utf-8",
        )

    def create(self, name: str, bepinex: str = DEFAULT_BEPINEX_VERSION) -> ModPack:
        pack_id = self._unique_id(slugify(name))
        pack = ModPack(id=pack_id, name=name.strip() or pack_id, bepinex=bepinex)
        self.save(pack)
        self.plugins_dir(pack.id).mkdir(parents=True, exist_ok=True)
        return pack

    def ensure_default(self) -> ModPack:
        packs = self.list_packs()
        if packs:
            return packs[0]
        return self.create(DEFAULT_PACK_NAME)

    def delete(self, pack_id: str) -> None:
        self.check_recovery(pack_id)
        directory = self.pack_dir(pack_id)
        if directory.exists():
            shutil.rmtree(directory)

    def rename(self, pack_id: str, new_name: str) -> ModPack:
        pack = self.get(pack_id)
        pack.name = new_name.strip() or pack.name
        self.save(pack)
        return pack

    def duplicate(self, pack_id: str, new_name: str) -> ModPack:
        self.check_recovery(pack_id)
        source = self.get(pack_id)
        copy = self.create(new_name, bepinex=source.bepinex)
        copy.version = source.version
        copy.mods = [PinnedMod.from_dict(mod.to_dict()) for mod in source.mods]
        self.save(copy)
        src_instance = self.instance_dir(pack_id)
        dst_instance = self.instance_dir(copy.id)
        if src_instance.exists():
            _copy_instance(src_instance, dst_instance)
            # The copied plugin folders came from the same installs.
            _copy_record(record_dir(self.pack_dir(pack_id)), record_dir(self.pack_dir(copy.id)))
        return copy

    def set_mods(self, pack_id: str, mods: list[PinnedMod]) -> ModPack:
        pack = self.get(pack_id)
        pack.mods = mods
        self.save(pack)
        return pack

    def upsert_mod(self, pack_id: str, pinned: PinnedMod) -> ModPack:
        pack = self.get(pack_id)
        remaining = [mod for mod in pack.mods if mod.guid != pinned.guid]
        remaining.append(pinned)
        remaining.sort(key=lambda mod: mod.guid.lower())
        pack.mods = remaining
        self.save(pack)
        return pack

    def remove_mod(self, pack_id: str, guid: str, *, names: dict[str, str] | None = None) -> ModPack:
        from sailwind_mod_sync.library.special_mods import tied_pack_guids
        from sailwind_mod_sync.models import display_mod_name
        from sailwind_mod_sync.packs.history import PackHistoryEntry, record_pack_history_batch, utc_timestamp

        pack = self.get(pack_id)
        removing = tied_pack_guids(pack, (guid,)) or {guid}
        targets = [mod for mod in pack.mods if mod.guid in removing]
        pack.mods = [mod for mod in pack.mods if mod.guid not in removing]
        self.save(pack)
        if targets:
            from sailwind_mod_sync.packs.instance import remove_plugin_folders

            plugins = self.plugins_dir(pack_id)
            pack_dir = self.pack_dir(pack_id)
            stamp = utc_timestamp()
            labels = names or {}
            history_entries: list[PackHistoryEntry] = []
            for target in targets:
                mod_name = labels.get(target.guid) or display_mod_name(
                    target.guid,
                    plugin_folders=list(target.plugin_folders),
                    repo=target.repo,
                )
                history_entries.append(
                    PackHistoryEntry(
                        timestamp=stamp,
                        action="removed",
                        guid=target.guid,
                        mod_name=mod_name,
                        from_version=target.version_raw or target.version,
                    )
                )
            # The pack is already saved, so record this even if a locked file stops the cleanup below.
            record_pack_history_batch(pack_dir, history_entries)
            for target in targets:
                remove_plugin_folders(plugins, target.plugin_folders)
                drop_record(pack_dir, target.guid)
        return pack

    def export_json(self, pack_id: str, dest: Path) -> Path:
        pack = self.get(pack_id)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(_shared_manifest(pack), encoding="utf-8")
        return dest

    def export_bundle(
        self,
        pack_id: str,
        dest: Path,
        library,
        include_context: bool = False,
        progress: ProgressFn | None = None,
    ) -> Path:
        """Write a bundle of manifest and mod zips; with include_context, also BepInExPack and pack configs."""
        pack = self.get(pack_id)
        total = len(pack.mods)

        def report(message: str) -> None:
            if progress:
                progress(message)

        dest.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(PACK_FILENAME, _shared_manifest(pack))
            if include_context and pack.bepinex and library.has_bepinex(pack.bepinex):
                bx_zip = library.bepinex_zip_path(pack.bepinex)
                if bx_zip.exists():
                    report(f"Adding BepInEx {pack.bepinex} ({bx_zip.name})…")
                    zf.write(bx_zip, f"{BUNDLE_BEPINEX_DIR}/{bx_zip.name}")
            for index, mod in enumerate(pack.mods, start=1):
                key = library.pinned_key(mod)
                if not library.has_mod(mod.guid, key):
                    report(f"Skipping {mod.guid} {mod.version}: not downloaded ({index}/{total})")
                    continue
                zip_path = library.mod_zip_path(mod.guid, key)
                meta_path = library.mod_dir(mod.guid, key) / "metadata.json"
                prefix = f"artifacts/{sanitize_segment(mod.guid)}/{sanitize_segment(key)}"
                report(f"Adding {zip_path.name} ({index}/{total})…")
                if zip_path.exists():
                    zf.write(zip_path, f"{prefix}/{zip_path.name}")
                else:
                    _write_dir_as_zip(zf, library.mod_extracted(mod.guid, key), f"{prefix}/{zip_path.name}")
                if meta_path.exists():
                    zf.write(meta_path, f"{prefix}/metadata.json")
            config_dir = self.instance_dir(pack_id) / "BepInEx" / "config"
            if include_context and config_dir.is_dir():
                for path in sorted(config_dir.rglob("*")):
                    if path.is_file() and not _is_ignored_log(path.name):
                        report(f"Adding config {path.relative_to(config_dir).as_posix()}…")
                        zf.write(path, f"{BUNDLE_CONFIG_DIR}/{path.relative_to(config_dir).as_posix()}")
        report(f"Finished writing {dest.name}")
        return dest

    def import_manifest(self, payload: dict) -> ModPack:
        incoming = ModPack.from_dict(payload)
        for mod in incoming.mods:
            # Another player's skipped or paused updates are theirs to keep.
            mod.skipped_version = ""
            mod.updates_paused = False
        if not incoming.name:
            incoming.name = incoming.id or "Imported"
        incoming.id = self._unique_id(slugify(incoming.name) or incoming.id or "imported")
        if not incoming.bepinex:
            incoming.bepinex = DEFAULT_BEPINEX_VERSION
        self.save(incoming)
        self.plugins_dir(incoming.id).mkdir(parents=True, exist_ok=True)
        return incoming

    def import_file(self, path: Path, library) -> ModPack:
        log.info("Reading pack file %s", path)
        if path.suffix.lower() == ".zip":
            return self._import_bundle(path, library)
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("ModPack JSON must be an object")
        pack = self.import_manifest(payload)
        log.info("Created pack %s (%s) from JSON with %s mod(s)", pack.id, pack.name, len(pack.mods))
        return pack

    def _import_bundle(self, path: Path, library) -> ModPack:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            manifest_name = next((n for n in names if n.endswith(PACK_FILENAME) and n.count("/") <= 1), None)
            if not manifest_name:
                raise ValueError("Bundle is missing modpack.json")
            payload = json.loads(zf.read(manifest_name).decode("utf-8"))
            pack = self.import_manifest(payload)
            self._import_bundle_extras(zf, pack, library)
            for info in zf.infolist():
                name = info.filename.replace("\\", "/")
                if not name.startswith("artifacts/") or info.is_dir():
                    continue
                parts = name.split("/")
                if len(parts) < 4:
                    continue
                guid, version, filename = parts[1], parts[2], parts[-1]
                target_dir = library.mod_dir(guid, version)
                target_dir.mkdir(parents=True, exist_ok=True)
                target = target_dir / filename
                with zf.open(info) as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out)
                if filename.lower().endswith(".zip"):
                    meta_name = "/".join(parts[:3] + ["metadata.json"])
                    repo = ""
                    source_url = ""
                    version_raw = version
                    folders: list[str] = []
                    if meta_name in names:
                        meta = json.loads(zf.read(meta_name).decode("utf-8"))
                        repo = str(meta.get("repo") or "")
                        source_url = str(meta.get("source_url") or "")
                        version_raw = str(meta.get("version_raw") or version)
                        folders = [str(name) for name in meta.get("plugin_folders") or []]
                    library.ingest_mod_zip(
                        guid,
                        version,
                        target,
                        version_raw=version_raw,
                        repo=repo,
                        source_url=source_url,
                        filename=filename,
                        keep_folders=folders or None,
                    )
                    log.info("Ingested bundle artifact %s %s", guid, version)
        log.info("Created pack %s (%s) from bundle with %s mod(s)", pack.id, pack.name, len(pack.mods))
        return pack

    def _import_bundle_extras(self, zf: zipfile.ZipFile, pack: ModPack, library) -> None:
        config_dir = self.instance_dir(pack.id) / "BepInEx" / "config"
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if info.is_dir():
                continue
            if name.startswith(f"{BUNDLE_BEPINEX_DIR}/") and name.lower().endswith(".zip"):
                if not pack.bepinex or library.has_bepinex(pack.bepinex):
                    continue
                target = library.bepinex_zip_path(pack.bepinex)
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out)
                library.ingest_bepinex_zip(pack.bepinex, target)
                log.info("Ingested bundled BepInEx %s", pack.bepinex)
            elif name.startswith(f"{BUNDLE_CONFIG_DIR}/"):
                relative = name[len(BUNDLE_CONFIG_DIR) + 1 :]
                target = (config_dir / relative).resolve()
                if not target.is_relative_to(config_dir.resolve()):
                    log.warning("Skipping unsafe bundle config path %s", name)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out)

    def _read_manifest(self, path: Path) -> ModPack | None:
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        pack = ModPack.from_dict(data)
        if not pack.id:
            pack.id = path.parent.name
        return pack

    def _unique_id(self, base: str) -> str:
        candidate = base
        index = 2
        while self.exists(candidate):
            candidate = f"{base}-{index}"
            index += 1
        return candidate


_INSTANCE_IGNORE = shutil.ignore_patterns(
    "LogOutput.log",
    "*.log",
    "ErrorLog*",
    "harmony.log",
)


def _is_ignored_log(name: str) -> bool:
    return bool(_INSTANCE_IGNORE(None, [name]))


def _write_dir_as_zip(zf: zipfile.ZipFile, source: Path, arcname: str) -> None:
    """Nest an extracted plugin folder as a zip inside the bundle."""
    if not source.is_dir():
        return
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as inner:
        for path in source.rglob("*"):
            if path.is_file():
                inner.write(path, path.relative_to(source).as_posix())
    zf.writestr(arcname, buffer.getvalue())


def _copy_instance(src: Path, dst: Path) -> None:
    """Copy a pack instance, skipping locked BepInEx logs so duplicate can finish."""
    try:
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(src, dst, ignore=_INSTANCE_IGNORE, dirs_exist_ok=True)
    except OSError as exc:
        log.warning("Could not copy pack instance %s -> %s: %s", src, dst, exc)


def _copy_record(src: Path, dst: Path) -> None:
    if not src.exists():
        return
    try:
        shutil.copytree(src, dst, dirs_exist_ok=True)
    except OSError as exc:
        log.warning("Could not copy install record %s -> %s: %s", src, dst, exc)


def _shared_manifest(pack: ModPack) -> str:
    """The pack's manifest without the player's own skipped or paused updates."""
    data = pack.to_dict()
    for mod in data["mods"]:
        mod.pop("skipped_version", None)
        mod.pop("updates_paused", None)
    return json.dumps(data, indent=2) + "\n"
