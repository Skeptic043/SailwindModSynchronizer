from __future__ import annotations

import os
import shutil
import threading
import zipfile
from dataclasses import replace
from pathlib import Path

from unittest.mock import MagicMock, patch

import pytest

from sailwind_mod_sync.catalog.mvc import find_entry
from sailwind_mod_sync.config import AppConfig, load_config
from sailwind_mod_sync.http_util import HttpClient, HttpError
from sailwind_mod_sync.library.special_mods import COOP_GUID, COOP_REPO, PLAYER_MODEL_GUID, PLAYER_MODEL_REPO
from sailwind_mod_sync.manager import Manager, TokenAuthError
from sailwind_mod_sync.models import CatalogEntry, PinnedMod, RemoteRelease
from sailwind_mod_sync.paths import AppPaths


class _NoHttp(HttpClient):
    def __init__(self) -> None:
        self.token = ""
        self._owns_client = False
        self._client = None

    def close(self) -> None:
        return None

    def get_json(self, *args, **kwargs):
        raise AssertionError("HTTP should not be used when artifacts are cached")

    def download(self, *args, **kwargs):
        raise AssertionError("HTTP should not be used when artifacts are cached")


def _zip_with(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path


def test_prepare_pack_from_library(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    bepinex_zip = _zip_with(
        tmp_path / "bx.zip",
        {
            "BepInExPack/winhttp.dll": b"dll",
            "BepInExPack/BepInEx/core/BepInEx.Preloader.dll": b"MZ",
            "BepInExPack/BepInEx/patchers/.keep": b"",
        },
    )
    manager.library.ingest_bepinex_zip("5.4.2305", bepinex_zip)
    mod_zip = _zip_with(tmp_path / "gamma.zip", {"Dizzy.Gamma/Dizzy.Gamma.dll": b"MZ"})
    manager.library.ingest_mod_zip(
        "com.dizzy.sailwind.gamma",
        "0.3.3",
        mod_zip,
        version_raw="v0.3.3",
        repo="https://github.com/foxyv/dizzy_sailwind_mods",
        source_url="https://example/gamma.zip",
    )
    pack = manager.packs.list_packs()[0]
    pack.bepinex = "5.4.2305"
    manager.packs.save(pack)
    manager.packs.upsert_mod(
        pack.id,
        PinnedMod(
            guid="com.dizzy.sailwind.gamma",
            version="0.3.3",
            repo="https://github.com/foxyv/dizzy_sailwind_mods",
            plugin_folders=["Dizzy.Gamma"],
        ),
    )
    preloader = manager.prepare_pack(pack.id)
    assert preloader.exists()
    assert (manager.packs.plugins_dir(pack.id) / "Dizzy.Gamma" / "Dizzy.Gamma.dll").exists()
    manager.close()


def _ingest_bepinex(manager: Manager, tmp_path: Path) -> None:
    bepinex_zip = _zip_with(
        tmp_path / "bx.zip",
        {
            "BepInExPack/winhttp.dll": b"dll",
            "BepInExPack/BepInEx/core/BepInEx.Preloader.dll": b"MZ",
        },
    )
    manager.library.ingest_bepinex_zip("5.4.2305", bepinex_zip)


def test_prepare_pack_leaves_unknown_mod_missing(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    _ingest_bepinex(manager, tmp_path)
    pack = manager.packs.list_packs()[0]
    pack.bepinex = "5.4.2305"
    manager.packs.save(pack)
    manager.packs.upsert_mod(
        pack.id,
        PinnedMod(guid="local.discord.mystery", version="1.0.0", repo=""),
    )
    preloader = manager.prepare_pack(pack.id)
    assert preloader.exists()
    refreshed = manager.packs.get(pack.id)
    missing = manager.missing_mods(refreshed)
    assert [mod.guid for mod in missing] == ["local.discord.mystery"]
    manager.close()


def test_prepare_pack_leaves_unfetchable_repo_missing(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    _ingest_bepinex(manager, tmp_path)
    pack = manager.packs.list_packs()[0]
    pack.bepinex = "5.4.2305"
    manager.packs.save(pack)
    manager.packs.upsert_mod(
        pack.id,
        PinnedMod(
            guid="com.example.offline",
            version="1.0.0",
            repo="https://github.com/example/offline-mod",
        ),
    )
    preloader = manager.prepare_pack(pack.id)
    assert preloader.exists()
    assert [mod.guid for mod in manager.missing_mods(manager.packs.get(pack.id))] == [
        "com.example.offline"
    ]
    manager.close()


def test_import_pack_does_not_abort_on_missing_mod(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    _ingest_bepinex(manager, tmp_path)
    source = manager.packs.create("Shared Pack")
    manager.packs.upsert_mod(
        source.id,
        PinnedMod(guid="local.discord.mystery", version="2.0.0", repo=""),
    )
    dest = tmp_path / "shared.json"
    manager.export_pack(source.id, dest, bundle=False)
    manager.packs.delete(source.id)
    imported = manager.import_pack(dest)
    assert imported.name == "Shared Pack"
    assert imported.mods[0].guid == "local.discord.mystery"
    assert manager.missing_mods(imported)[0].guid == "local.discord.mystery"
    catalog = find_entry(manager.catalog, "local.discord.mystery")
    assert catalog is not None
    assert catalog.custom
    assert catalog.latest_version == "2.0.0"
    manager.close()


def test_import_pack_json_does_not_need_bepinex(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    source = manager.packs.create("Recipe Only")
    manager.packs.upsert_mod(
        source.id,
        PinnedMod(guid="Fake.Mod", version="1.1.6", repo=""),
    )
    dest = tmp_path / "importtest.json"
    manager.export_pack(source.id, dest, bundle=False)
    manager.packs.delete(source.id)
    imported = manager.import_pack(dest)
    assert imported.name == "Recipe Only"
    assert [mod.guid for mod in manager.missing_mods(imported)] == ["Fake.Mod"]
    catalog = find_entry(manager.catalog, "Fake.Mod")
    assert catalog is not None
    assert catalog.custom
    assert catalog.latest_version == "1.1.6"
    manager.close()


def test_import_pack_adds_unknown_mod_with_repo_to_catalog(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    source = manager.packs.create("Custom Repo Pack")
    manager.packs.upsert_mod(
        source.id,
        PinnedMod(
            guid="com.example.unlisted",
            version="3.1.0",
            repo="https://github.com/example/unlisted",
            version_raw="v3.1.0",
            plugin_folders=["UnlistedMod"],
        ),
    )
    dest = tmp_path / "unlisted.json"
    manager.export_pack(source.id, dest, bundle=False)
    manager.packs.delete(source.id)
    imported = manager.import_pack(dest)
    catalog = find_entry(manager.catalog, "com.example.unlisted")
    assert catalog is not None
    assert catalog.custom
    assert catalog.repo == "https://github.com/example/unlisted"
    assert catalog.name == "UnlistedMod"
    assert catalog.latest_raw == "v3.1.0"
    assert imported.mods[0].guid == "com.example.unlisted"
    manager.close()


def test_import_pack_text_creates_new_pack(paths: AppPaths) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    source = manager.packs.create("Clipboard Crew")
    manager.packs.upsert_mod(
        source.id,
        PinnedMod(
            guid="com.example.unlisted",
            version="3.1.0",
            repo="https://github.com/example/unlisted",
            enabled=False,
        ),
    )
    text = manager.share_pack_text(source.id)
    manager.packs.delete(source.id)
    imported = manager.import_pack_text(text)
    assert imported.name == "Clipboard Crew"
    assert imported.id
    assert imported.mods[0].guid == "com.example.unlisted"
    assert imported.mods[0].enabled is False
    catalog = find_entry(manager.catalog, "com.example.unlisted")
    assert catalog is not None
    assert catalog.custom
    manager.close()


def test_mod_list_text_and_export_writes_sorted_txt(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/example/zebra",
            guids=["com.example.zebra"],
            primary_guid="com.example.zebra",
            name="Zebra Mod",
            latest_raw="v1.0.0",
            latest_version="1.0.0",
            available=True,
        ),
        CatalogEntry(
            repo="https://github.com/example/beta",
            guids=["com.example.beta"],
            primary_guid="com.example.beta",
            name="Beta Mod",
            latest_raw="v1.0.0",
            latest_version="1.0.0",
            available=True,
        ),
    ]
    pack = manager.packs.create("Crew Night")
    manager.packs.upsert_mod(pack.id, PinnedMod(guid="com.example.zebra", version="1.0.0"))
    manager.packs.upsert_mod(pack.id, PinnedMod(guid="com.example.unlisted", version="2.0.0", enabled=False))
    manager.packs.upsert_mod(pack.id, PinnedMod(guid="com.example.beta", version="1.0.0"))
    manager.set_mod_alias("com.example.unlisted", "alpha custom")
    expected = (
        "Crew Night\n"
        "- alpha custom (disabled)\n"
        "- Beta Mod\n"
        "- Zebra Mod"
    )
    assert manager.mod_list_text(pack.id) == expected
    dest = tmp_path / "crew-night.txt"
    written = manager.export_mod_list(pack.id, dest)
    assert written == dest
    assert dest.read_text(encoding="utf-8") == expected + "\n"
    empty = manager.packs.create("Empty Pack")
    assert manager.mod_list_text(empty.id) == ""
    try:
        manager.export_mod_list(empty.id, tmp_path / "empty.txt")
        assert False, "empty pack export should fail"
    except ValueError as exc:
        assert "no mods" in str(exc).lower()
    manager.close()


def test_import_pack_does_not_duplicate_existing_catalog_mod(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/NANDBrew/StickyFix",
            guids=["com.nandbrew.stickyfix"],
            primary_guid="com.nandbrew.stickyfix",
            name="StickyFix",
            latest_raw="v1.0.0",
            latest_version="1.0.0",
            available=True,
        )
    ]
    source = manager.packs.create("Known Mod")
    manager.packs.upsert_mod(
        source.id,
        PinnedMod(guid="com.nandbrew.stickyfix", version="1.0.0", repo=""),
    )
    dest = tmp_path / "known.json"
    manager.export_pack(source.id, dest, bundle=False)
    imported = manager.import_pack(dest)
    catalog = find_entry(manager.catalog, "com.nandbrew.stickyfix")
    assert catalog is not None
    assert not catalog.custom
    assert imported.mods[0].guid == "com.nandbrew.stickyfix"
    manager.close()


def test_add_library_mod_to_pack(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    mod_zip = _zip_with(tmp_path / "gamma.zip", {"Dizzy.Gamma/Dizzy.Gamma.dll": b"MZ"})
    manager.library.ingest_mod_zip(
        "com.dizzy.sailwind.gamma",
        "0.3.3",
        mod_zip,
        version_raw="v0.3.3",
        repo="https://github.com/foxyv/dizzy_sailwind_mods",
        source_url="https://example/gamma.zip",
    )
    pack = manager.packs.create("From Library")
    pinned = manager.add_library_mod_to_pack(pack.id, "com.dizzy.sailwind.gamma", "0.3.3")
    assert pinned.guid == "com.dizzy.sailwind.gamma"
    assert pinned.version == "0.3.3"
    refreshed = manager.packs.get(pack.id)
    assert refreshed.find_mod(pinned.guid).version == "0.3.3"
    assert (manager.packs.plugins_dir(pack.id) / "Dizzy.Gamma" / "Dizzy.Gamma.dll").exists()
    manager.close()


def test_add_library_mod_replaces_other_version(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    for version in ("0.3.3", "0.4.0"):
        archive = _zip_with(tmp_path / f"gamma-{version}.zip", {"Dizzy.Gamma/Dizzy.Gamma.dll": version.encode()})
        manager.library.ingest_mod_zip(
            "com.dizzy.sailwind.gamma",
            version,
            archive,
            version_raw=f"v{version}",
            repo="https://github.com/foxyv/dizzy_sailwind_mods",
            source_url=f"https://example/gamma-{version}.zip",
        )
    pack = manager.packs.create("Swap")
    manager.add_library_mod_to_pack(pack.id, "com.dizzy.sailwind.gamma", "0.3.3")
    pinned = manager.add_library_mod_to_pack(pack.id, "com.dizzy.sailwind.gamma", "0.4.0")
    assert pinned.version == "0.4.0"
    refreshed = manager.packs.get(pack.id)
    assert [mod.version for mod in refreshed.mods if mod.guid == pinned.guid] == ["0.4.0"]
    plugin = manager.packs.plugins_dir(pack.id) / "Dizzy.Gamma" / "Dizzy.Gamma.dll"
    assert plugin.read_bytes() == b"0.4.0"
    manager.close()


def test_set_pack_mod_version_switches_library_copy(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    guid = "com.dizzy.sailwind.gamma"
    for version in ("0.3.3", "0.4.0"):
        archive = _zip_with(tmp_path / f"gamma-{version}.zip", {"Dizzy.Gamma/Dizzy.Gamma.dll": version.encode()})
        manager.library.ingest_mod_zip(
            guid,
            version,
            archive,
            version_raw=f"v{version}",
            repo="https://github.com/foxyv/dizzy_sailwind_mods",
            source_url=f"https://example/gamma-{version}.zip",
        )
    pack = manager.packs.create("Version pick")
    manager.set_pack_mod_version(pack.id, guid, "0.3.3", "v0.3.3")
    manager.set_mod_enabled(pack.id, guid, False)
    pinned = manager.set_pack_mod_version(pack.id, guid, "0.4.0", "v0.4.0")
    assert pinned.version == "0.4.0"
    assert not pinned.enabled
    plugin = manager.packs.plugins_dir(pack.id) / "Dizzy.Gamma" / "Dizzy.Gamma.dll"
    assert not plugin.exists()
    manager.close()


def test_list_remote_mod_versions_keeps_unnumbered_tags_and_skips_duplicates(paths: AppPaths) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    releases = [
        RemoteRelease(tag="v1.2.0", name="1.2.0", assets=[]),
        RemoteRelease(tag="v1.2.0", name="again", assets=[]),
        RemoteRelease(tag="nightly", name="nightly", assets=[]),
        RemoteRelease(tag="v1.0.0", name="old", assets=[]),
    ]
    with patch("sailwind_mod_sync.manager.list_releases", return_value=releases):
        rows = manager.list_remote_mod_versions("https://github.com/example/mod")
    assert rows == [("1.2.0", "v1.2.0", False), ("nightly", "nightly", False), ("1.0.0", "v1.0.0", False)]
    manager.close()


def test_list_remote_mod_versions_extracts_version_from_name(paths: AppPaths) -> None:
    """A release tagged with a literal word (e.g. "release") whose version
    only lives in the release name still appears in the version picker.
    """
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    releases = [
        RemoteRelease(tag="release", name="0.0.1", assets=[]),
        RemoteRelease(tag="v1.0.0", name="v1.0.0", assets=[]),
    ]
    with patch("sailwind_mod_sync.manager.list_releases", return_value=releases):
        rows = manager.list_remote_mod_versions("https://github.com/BryanP-JP19/SailwindSeaLifeMod")
    assert ("0.0.1", "0.0.1", False) in rows
    assert ("1.0.0", "v1.0.0", False) in rows
    manager.close()


def test_set_mod_repo_updates_pack_and_library(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    archive = _zip_with(tmp_path / "mod.zip", {"Mod/Mod.dll": b"MZ"})
    manager.library.ingest_mod_zip(
        "local.discord.mystery",
        "1.0.0",
        archive,
        version_raw="1.0.0",
        repo="",
        source_url="discord",
    )
    pack = manager.packs.create("Repo Pack")
    manager.packs.upsert_mod(
        pack.id,
        PinnedMod(guid="local.discord.mystery", version="1.0.0", repo=""),
    )
    page = manager.set_mod_repo(
        "local.discord.mystery",
        "https://github.com/example/mystery/releases/tag/v1.0.0",
    )
    assert page == "https://github.com/example/mystery"
    assert manager.packs.get(pack.id).find_mod("local.discord.mystery").repo == page
    meta = manager.library.read_mod_meta("local.discord.mystery", "1.0.0")
    assert meta is not None
    assert meta.repo == page
    manager.close()


def test_associate_mod_remaps_local_guid(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    archive = _zip_with(tmp_path / "mod.zip", {"StickyFix/StickyFix.dll": b"MZ"})
    manager.library.ingest_mod_zip(
        "local.stickyfix",
        "1.2.0",
        archive,
        version_raw="1.2.0",
        repo="",
        source_url="bepinex",
    )
    pack = manager.packs.create("Game")
    manager.packs.upsert_mod(
        pack.id,
        PinnedMod(guid="local.stickyfix", version="1.2.0", repo="", plugin_folders=["StickyFix"]),
    )
    entry = CatalogEntry(
        repo="https://github.com/NANDbrew/StickyFix",
        guids=["com.nandbrew.stickyfix"],
        primary_guid="com.nandbrew.stickyfix",
        name="StickyFix",
        latest_raw="v1.3.0",
        latest_version="1.3.0",
        available=True,
    )
    manager.catalog = [entry]
    new_guid = manager.associate_mod("local.stickyfix", "1.2.0", catalog_entry=entry)
    assert new_guid == "com.nandbrew.stickyfix"
    assert manager.library.has_mod("com.nandbrew.stickyfix", "1.2.0")
    assert not manager.library.has_mod("local.stickyfix", "1.2.0")
    pinned = manager.packs.get(pack.id).find_mod("com.nandbrew.stickyfix")
    assert pinned is not None
    assert pinned.repo == "https://github.com/NANDbrew/StickyFix"
    assert manager.packs.get(pack.id).find_mod("local.stickyfix") is None
    meta = manager.library.read_mod_meta("com.nandbrew.stickyfix", "1.2.0")
    assert meta is not None
    assert meta.guid == "com.nandbrew.stickyfix"
    assert meta.repo == "https://github.com/NANDbrew/StickyFix"
    manager.close()


def test_play_coop_pack_sets_dll_search_path(paths: AppPaths, tmp_path: Path) -> None:
    game = tmp_path / "Sailwind"
    game.mkdir()
    (game / "Sailwind.exe").write_bytes(b"MZ")
    manager = Manager(paths=paths, config=AppConfig(game_path=str(game)), http=_NoHttp())
    _ingest_bepinex(manager, tmp_path)
    overlay = _zip_with(
        tmp_path / "coop.zip",
        {
            "steam_api64.dll": b"steam-api",
            "winhttp.dll": b"doorstop",
            "BepInEx/plugins/SailwindCoop/SailwindCoop.dll": b"MZ",
            "BepInEx/plugins/SailwindCoop/Facepunch.Steamworks.Win64.dll": b"MZ",
        },
    )
    manager.library.ingest_mod_zip(
        COOP_GUID,
        "0.3.2",
        overlay,
        version_raw="v0.3.2",
        repo="https://github.com/DiamondMiner99/sailwind-coop",
        source_url="https://example/coop.zip",
    )
    pack = manager.packs.list_packs()[0]
    pack.bepinex = "5.4.2305"
    manager.packs.save(pack)
    manager.packs.upsert_mod(
        pack.id,
        PinnedMod(
            guid=COOP_GUID,
            version="0.3.2",
            repo="https://github.com/DiamondMiner99/sailwind-coop",
            plugin_folders=["SailwindCoop"],
        ),
    )
    with patch("sailwind_mod_sync.manager.launch_modded") as launch:
        launch.return_value = MagicMock()
        manager.play(pack.id)
    search = manager.packs.plugins_dir(pack.id) / "SailwindCoop"
    assert launch.call_args.kwargs["dll_search_path"] == search
    config = (game / "doorstop_config.ini").read_text(encoding="utf-8")
    assert f"dll_search_path_override = {search}" in config
    assert (search / "steam_api64.dll").exists()
    assert not (game / "steam_api64.dll").exists()
    manager.close()



def _coop_manager(paths: AppPaths, tmp_path: Path, model_versions: tuple[str, ...] = ("0.2.0",)) -> Manager:
    """Return a manager whose library has Co-op 0.6.0, which bundles Player Model 0.2.0, and standalone Player Models."""
    from plugin_metadata_fixture import coop_release_files, managed_dll

    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.catalog = [
        CatalogEntry(name="SailwindCoop", repo=COOP_REPO, guids=[COOP_GUID], primary_guid=COOP_GUID,
                     latest_raw="v0.6.0", latest_version="0.6.0", available=True, plugin_folders=["SailwindCoop"]),
        CatalogEntry(name="Sailwind Player Model", repo=PLAYER_MODEL_REPO, guids=[PLAYER_MODEL_GUID],
                     primary_guid=PLAYER_MODEL_GUID, latest_raw="v0.2.0", latest_version="0.2.0", available=True,
                     plugin_folders=["SailwindPlayerModel"]),
    ]
    coop = _zip_with(tmp_path / "SailwindCoop-v0.6.0.zip", coop_release_files("0.6.0", "0.2.0"))
    manager.library.ingest_mod_zip(
        COOP_GUID, "0.6.0", coop, version_raw="v0.6.0", repo=COOP_REPO,
        source_url=f"{COOP_REPO}/releases/download/v0.6.0/{coop.name}", keep_folders=["SailwindCoop"],
    )
    for version in model_versions:
        model = _zip_with(tmp_path / f"SailwindPlayerModel-v{version}.zip", {
            "BepInEx/plugins/SailwindPlayerModel/SailwindPlayerModel.dll": managed_dll(
                ((PLAYER_MODEL_GUID, "Sailwind Player Model", version),)
            ),
        })
        manager.library.ingest_mod_zip(
            PLAYER_MODEL_GUID, version, model, version_raw=f"v{version}", repo=PLAYER_MODEL_REPO,
            source_url=f"{PLAYER_MODEL_REPO}/releases/download/v{version}/{model.name}",
        )
    return manager


@pytest.mark.parametrize("order", [(COOP_GUID,), (PLAYER_MODEL_GUID, COOP_GUID), (COOP_GUID, PLAYER_MODEL_GUID)])
def test_coop_and_its_bundled_player_model_install_as_separate_mods(
    paths: AppPaths, tmp_path: Path, order: tuple[str, ...]
) -> None:
    # Installing Player Model first uses its own release; installing Co-op first uses only the Co-op ZIP.
    standalone = ("0.2.0",) if order[0] == PLAYER_MODEL_GUID else ()
    manager = _coop_manager(paths, tmp_path, model_versions=standalone)
    pack = manager.packs.create("Co-op")
    for guid in order:
        manager.install_mod(pack.id, guid)
    pins = {mod.guid: mod for mod in manager.packs.get(pack.id).mods}
    assert sorted(pins) == sorted([COOP_GUID, PLAYER_MODEL_GUID])
    assert pins[COOP_GUID].plugin_folders == ["SailwindCoop"]
    assert (pins[PLAYER_MODEL_GUID].version, pins[PLAYER_MODEL_GUID].repo) == ("0.2.0", PLAYER_MODEL_REPO)
    assert pins[PLAYER_MODEL_GUID].plugin_folders == ["SailwindPlayerModel"]
    assert all(mod.enabled for mod in pins.values())
    plugins = manager.packs.plugins_dir(pack.id)
    assert (plugins / "SailwindCoop" / "SailwindCoop.dll").is_file()
    assert (plugins / "SailwindPlayerModel" / "SailwindPlayerModel.dll").is_file()
    manager.close()


def test_coop_version_change_upgrades_and_enables_player_model_but_never_downgrades(
    paths: AppPaths, tmp_path: Path
) -> None:
    manager = _coop_manager(paths, tmp_path, model_versions=("0.1.7", "0.3.0"))
    pack = manager.packs.create("Co-op")
    manager.add_library_mod_to_pack(pack.id, PLAYER_MODEL_GUID, "0.1.7")
    manager.set_mod_enabled(pack.id, PLAYER_MODEL_GUID, False)

    manager.set_pack_mod_version(pack.id, COOP_GUID, "0.6.0", "v0.6.0")
    model = manager.packs.get(pack.id).find_mod(PLAYER_MODEL_GUID)
    assert (model.version, model.enabled) == ("0.2.0", True)

    manager.add_library_mod_to_pack(pack.id, PLAYER_MODEL_GUID, "0.3.0")
    manager.set_pack_mod_version(pack.id, COOP_GUID, "0.6.0", "v0.6.0")
    assert manager.packs.get(pack.id).find_mod(PLAYER_MODEL_GUID).version == "0.3.0"
    manager.close()


def test_disabled_coop_adds_its_player_model_disabled(paths: AppPaths, tmp_path: Path) -> None:
    manager = _coop_manager(paths, tmp_path, model_versions=())
    pack = manager.packs.create("Co-op")
    manager.packs.upsert_mod(pack.id, PinnedMod(
        guid=COOP_GUID, version="0.5.0", repo=COOP_REPO, enabled=False, plugin_folders=["SailwindCoop"],
    ))

    manager.set_pack_mod_version(pack.id, COOP_GUID, "0.6.0", "v0.6.0")

    model = manager.packs.get(pack.id).find_mod(PLAYER_MODEL_GUID)
    assert (model.version, model.enabled) == ("0.2.0", False)
    assert not (manager.packs.plugins_dir(pack.id) / "SailwindPlayerModel").exists()
    manager.close()


def test_play_non_coop_pack_clears_dll_search_path(paths: AppPaths, tmp_path: Path) -> None:
    game = tmp_path / "Sailwind"
    game.mkdir()
    (game / "Sailwind.exe").write_bytes(b"MZ")
    manager = Manager(paths=paths, config=AppConfig(game_path=str(game)), http=_NoHttp())
    _ingest_bepinex(manager, tmp_path)
    mod_zip = _zip_with(tmp_path / "gamma.zip", {"Dizzy.Gamma/Dizzy.Gamma.dll": b"MZ"})
    manager.library.ingest_mod_zip(
        "com.dizzy.sailwind.gamma",
        "0.3.3",
        mod_zip,
        version_raw="v0.3.3",
        repo="https://github.com/foxyv/dizzy_sailwind_mods",
        source_url="https://example/gamma.zip",
    )
    pack = manager.packs.list_packs()[0]
    pack.bepinex = "5.4.2305"
    manager.packs.save(pack)
    manager.packs.upsert_mod(
        pack.id,
        PinnedMod(
            guid="com.dizzy.sailwind.gamma",
            version="0.3.3",
            repo="https://github.com/foxyv/dizzy_sailwind_mods",
            plugin_folders=["Dizzy.Gamma"],
        ),
    )
    with patch("sailwind_mod_sync.manager.launch_modded") as launch:
        launch.return_value = MagicMock()
        manager.play(pack.id)
    assert launch.call_args.kwargs["dll_search_path"] is None
    config = (game / "doorstop_config.ini").read_text(encoding="utf-8")
    assert "dll_search_path_override = \n" in config
    manager.close()


UUVR_ZIP = {
    "plugins/Uuvr.dll": b"MZ",
    "plugins/Assets/cursor.bmp": b"bmp",
    "patchers/Uuvr.Patcher.dll": b"MZ",
    "patchers/AssetsTools.NET.dll": b"MZ",
    "patchers/classdata.tpk": b"tpk",
}
FLAT_SETTINGS = b"settings\x00\x00\x00\x00"
VR_SETTINGS = b"settings\x02\x00\x00\x00\x06\x00\x00\x00OpenVR\x00\x00\x06\x00\x00\x00Oculus\x00\x00"


def _vr_game(tmp_path: Path) -> Path:
    """A game folder UUVR has patched: VR on in globalgamemanagers, the original kept as .bak."""
    game = tmp_path / "Sailwind"
    data = game / "Sailwind_Data"
    data.mkdir(parents=True)
    (game / "Sailwind.exe").write_bytes(b"MZ")
    (data / "globalgamemanagers").write_bytes(VR_SETTINGS)
    (data / "globalgamemanagers.bak").write_bytes(FLAT_SETTINGS)
    return game


def test_play_installs_uuvr_patcher_and_starts_from_flat_settings(paths: AppPaths, tmp_path: Path) -> None:
    game = _vr_game(tmp_path)
    manager = Manager(paths=paths, config=AppConfig(game_path=str(game)), http=_NoHttp())
    _ingest_bepinex(manager, tmp_path)
    manager.library.ingest_mod_zip(
        "raicuparta.uuvr-legacy",
        "0.4.0",
        _zip_with(tmp_path / "uuvr-mono-legacy.zip", UUVR_ZIP),
        version_raw="v0.4.0",
        repo="https://github.com/Raicuparta/uuvr",
        source_url="https://example/uuvr-mono-legacy.zip",
        keep_folders=["Uuvr"],
    )
    manager.library.ingest_mod_zip(
        "com.skeptic043.sailwind.helmvr",
        "0.11.0",
        _zip_with(tmp_path / "HelmVR.zip", {"BepInEx/plugins/HelmVR/HelmVR.dll": b"MZ"}),
        version_raw="v0.11.0",
        repo="https://github.com/Skeptic043/Sailwind-HelmVR",
        source_url="https://example/HelmVR.zip",
    )
    pack = manager.packs.list_packs()[0]
    pack.bepinex = "5.4.2305"
    manager.packs.save(pack)
    manager.packs.upsert_mod(
        pack.id,
        PinnedMod(
            guid="raicuparta.uuvr-legacy",
            version="0.4.0",
            repo="https://github.com/Raicuparta/uuvr",
            plugin_folders=["Uuvr"],
        ),
    )
    manager.packs.upsert_mod(
        pack.id,
        PinnedMod(
            guid="com.skeptic043.sailwind.helmvr",
            version="0.11.0",
            repo="https://github.com/Skeptic043/Sailwind-HelmVR",
            plugin_folders=["HelmVR"],
        ),
    )
    patchers = manager.packs.instance_dir(pack.id) / "BepInEx" / "patchers"
    data = game / "Sailwind_Data"
    with patch("sailwind_mod_sync.manager.launch_modded"):
        manager.play(pack.id)
    assert (patchers / "Uuvr" / "Uuvr.Patcher.dll").is_file()
    assert (patchers / "Uuvr" / "classdata.tpk").is_file()
    assert (manager.packs.plugins_dir(pack.id) / "Uuvr" / "Assets" / "cursor.bmp").is_file()
    assert not (manager.packs.plugins_dir(pack.id) / "Uuvr" / "Uuvr.Patcher.dll").exists()
    # UUVR patches a fresh copy of the game's own file as the game starts.
    assert (data / "globalgamemanagers").read_bytes() == FLAT_SETTINGS
    assert not (data / "globalgamemanagers.bak").exists()

    (data / "globalgamemanagers.bak").write_bytes(FLAT_SETTINGS)
    (data / "globalgamemanagers").write_bytes(VR_SETTINGS)
    manager.set_mod_enabled(pack.id, "com.skeptic043.sailwind.helmvr", False)
    reloaded = manager.packs.get(pack.id)
    assert not reloaded.find_mod("com.skeptic043.sailwind.helmvr").enabled
    assert not reloaded.find_mod("raicuparta.uuvr-legacy").enabled
    with patch("sailwind_mod_sync.manager.launch_modded"):
        manager.play(pack.id)
    assert not (patchers / "Uuvr").exists()
    assert (data / "globalgamemanagers").read_bytes() == FLAT_SETTINGS

    # Re-enabling HelmVR turns UUVR back on and restores its patcher on next launch.
    manager.set_mod_enabled(pack.id, "com.skeptic043.sailwind.helmvr", True)
    reloaded = manager.packs.get(pack.id)
    assert reloaded.find_mod("com.skeptic043.sailwind.helmvr").enabled
    assert reloaded.find_mod("raicuparta.uuvr-legacy").enabled
    with patch("sailwind_mod_sync.manager.launch_modded"):
        manager.play(pack.id)
    assert (patchers / "Uuvr" / "Uuvr.Patcher.dll").is_file()

    # Removing HelmVR removes UUVR too, and the next launch drops the leftover patcher.
    manager.packs.remove_mod(pack.id, "com.skeptic043.sailwind.helmvr")
    reloaded = manager.packs.get(pack.id)
    assert reloaded.find_mod("com.skeptic043.sailwind.helmvr") is None
    assert reloaded.find_mod("raicuparta.uuvr-legacy") is None
    with patch("sailwind_mod_sync.manager.launch_modded"):
        manager.play(pack.id)
    assert not (patchers / "Uuvr").exists()
    manager.close()


def test_uuvr_without_helmvr_does_not_activate_on_play(paths: AppPaths, tmp_path: Path) -> None:
    """An orphaned UUVR pin (without enabled HelmVR) never installs its patcher or plugin DLL."""
    game = _vr_game(tmp_path)
    manager = Manager(paths=paths, config=AppConfig(game_path=str(game)), http=_NoHttp())
    _ingest_bepinex(manager, tmp_path)
    manager.library.ingest_mod_zip(
        "raicuparta.uuvr-legacy",
        "0.4.0",
        _zip_with(tmp_path / "uuvr-mono-legacy.zip", UUVR_ZIP),
        version_raw="v0.4.0",
        repo="https://github.com/Raicuparta/uuvr",
        source_url="https://example/uuvr-mono-legacy.zip",
        keep_folders=["Uuvr"],
    )
    pack = manager.packs.list_packs()[0]
    pack.bepinex = "5.4.2305"
    manager.packs.save(pack)
    manager.packs.upsert_mod(
        pack.id,
        PinnedMod(
            guid="raicuparta.uuvr-legacy",
            version="0.4.0",
            repo="https://github.com/Raicuparta/uuvr",
            plugin_folders=["Uuvr"],
            enabled=True,
        ),
    )
    patchers = manager.packs.instance_dir(pack.id) / "BepInEx" / "patchers"
    (patchers / "Uuvr").mkdir(parents=True)
    (patchers / "Uuvr" / "Uuvr.Patcher.dll").write_bytes(b"MZ")
    with patch("sailwind_mod_sync.manager.launch_modded"):
        manager.play(pack.id)
    assert not (patchers / "Uuvr").exists()
    assert not (manager.packs.plugins_dir(pack.id) / "Uuvr" / "Uuvr.dll").exists()
    assert (game / "Sailwind_Data" / "globalgamemanagers").read_bytes() == FLAT_SETTINGS
    manager.close()


def test_uuvr_is_not_listed_but_installs_mono_legacy_from_its_known_repo(paths: AppPaths, tmp_path: Path) -> None:
    """UUVR is only for the mods that need it: kept out of the catalog, but still downloadable by GUID."""
    catalog = Path(__file__).resolve().parents[1] / "catalog"
    for name in ("ModList.json", "release_versions.json"):
        assert "raicuparta.uuvr-legacy" not in (catalog / name).read_text(encoding="utf-8")
    tag_url = "https://github.com/Raicuparta/uuvr/releases/download/v0.4.0"
    names = ("uuvr-il2cpp-legacy.zip", "uuvr-mono-legacy.zip", "uuvr-mono-modern.zip")
    archive = _zip_with(tmp_path / "release.zip", {
        **UUVR_ZIP,
        "patchers/CopyToGame/Data/StreamingAssets/SteamVR/actions.json": b"{}",
    })
    downloads = []

    class _Http(_NoHttp):
        def get_json(self, url, extra_headers=None, etag=None):
            assert url == "https://api.github.com/repos/Raicuparta/uuvr/releases/latest"
            return {
                "tag_name": "v0.4.0",
                "name": "v0.4.0",
                "html_url": "https://github.com/Raicuparta/uuvr/releases/tag/v0.4.0",
                "assets": [{"name": name, "browser_download_url": f"{tag_url}/{name}"} for name in names],
            }, None, False

        def download(self, url, dest, progress=None):
            downloads.append(url)
            dest.write_bytes(archive.read_bytes())

    manager = Manager(paths=paths, config=AppConfig(), http=_Http())
    pack = manager.packs.list_packs()[0]
    pinned = manager.install_mod(pack.id, "raicuparta.uuvr-legacy")
    assert downloads == [f"{tag_url}/uuvr-mono-legacy.zip"]
    assert (pinned.repo, pinned.plugin_folders) == ("https://github.com/Raicuparta/uuvr", ["Uuvr"])
    key = manager.library.pinned_key(pinned)
    patcher = manager.library.mod_patchers(pinned.guid, key) / "Uuvr"
    assert (patcher / "Uuvr.Patcher.dll").is_file()
    assert (patcher / "CopyToGame" / "Data" / "StreamingAssets" / "SteamVR" / "actions.json").is_file()
    manager.close()


def test_play_vanilla_turns_uuvr_vr_off(paths: AppPaths, tmp_path: Path) -> None:
    game = _vr_game(tmp_path)
    manager = Manager(paths=paths, config=AppConfig(game_path=str(game)), http=_NoHttp())
    with patch("sailwind_mod_sync.manager.launch_vanilla"):
        manager.play_vanilla()
    assert (game / "Sailwind_Data" / "globalgamemanagers").read_bytes() == FLAT_SETTINGS
    assert not (game / "Sailwind_Data" / "globalgamemanagers.bak").exists()
    manager.close()


def test_add_catalog_repo_is_kept_after_reload(paths: AppPaths, tmp_path: Path, monkeypatch) -> None:
    from sailwind_mod_sync.catalog.mvc import find_entry, load_cached_catalog
    from sailwind_mod_sync.models import ReleaseAsset, RemoteRelease

    archive = tmp_path / "CoolMod.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("CoolMod/CoolMod.dll", b"MZ" + b"\0" * 16 + b"com.example.coolmod\0")

    class _Http(_NoHttp):
        def download(self, url, dest, progress=None):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.read_bytes())

    def fake_fetch(*args, **kwargs):
        return RemoteRelease(
            tag="v1.2.0",
            name="v1.2.0",
            assets=[ReleaseAsset("CoolMod.zip", "https://example/CoolMod.zip")],
        )

    monkeypatch.setattr("sailwind_mod_sync.manager.fetch_release", fake_fetch)
    manager = Manager(paths=paths, config=AppConfig(), http=_Http())
    entries = manager.add_catalog_repo("https://github.com/example/coolmod")
    assert len(entries) == 1
    entry = entries[0]
    assert entry.custom
    assert entry.primary_guid == "com.example.coolmod"
    assert entry.latest_version == "1.2.0"
    assert entry.repo == "https://github.com/example/coolmod"
    assert entry.name == "CoolMod"
    manager.close()

    reloaded = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    found = find_entry(reloaded.catalog, "com.example.coolmod")
    assert found is not None
    assert found.custom
    assert found.latest_raw == "v1.2.0"
    cached = load_cached_catalog(paths)
    assert cached is not None
    assert find_entry(cached, "com.example.coolmod") is not None
    reloaded.remove_catalog_repo("com.example.coolmod")
    assert find_entry(reloaded.catalog, "com.example.coolmod") is None
    reloaded.close()


def test_hide_catalog_mod_persists(paths: AppPaths) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.hide_catalog_mod("com.example.mod")
    manager.hide_catalog_mod("com.example.mod")
    assert manager.config.hidden_catalog_mods == ["com.example.mod"]
    manager.close()

    reloaded = Manager(paths=paths, config=load_config(paths), http=_NoHttp())
    assert reloaded.config.hidden_catalog_mods == ["com.example.mod"]
    reloaded.unhide_catalog_mod("com.example.mod")
    assert reloaded.config.hidden_catalog_mods == []
    reloaded.close()


def test_add_catalog_repo_uses_release_name_when_tag_is_not_a_version(
    paths: AppPaths, tmp_path: Path, monkeypatch
) -> None:
    """Release with a non-numeric tag (e.g. "release") and version in the name
    should still yield an available catalog entry. Regression: https://github.com/foxyv/SailwindModSynchronizer
    mod BryanP-JP19/SailwindSeaLifeMod was added as "Unavailable" because
    release.tag ("release") was used verbatim and parse_mod_version returned None.
    """
    from sailwind_mod_sync.models import ReleaseAsset, RemoteRelease

    archive = tmp_path / "SeaLifeMod.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            "SeaLifeMod/SeaLifeMod.dll",
            b"MZ" + b"\0" * 16 + b"com.yourname.sailwind.sealifeplugin\0",
        )

    class _Http(_NoHttp):
        def download(self, url, dest, progress=None):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.read_bytes())

    def fake_fetch(*args, **kwargs):
        return RemoteRelease(
            tag="release",
            name="0.0.1",
            assets=[ReleaseAsset("SeaLifeMod.zip", "https://example/SeaLifeMod.zip")],
        )

    monkeypatch.setattr("sailwind_mod_sync.manager.fetch_release", fake_fetch)
    manager = Manager(paths=paths, config=AppConfig(), http=_Http())
    entries = manager.add_catalog_repo("https://github.com/BryanP-JP19/SailwindSeaLifeMod")
    assert len(entries) == 1
    entry = entries[0]
    assert entry.primary_guid == "com.yourname.sailwind.sealifeplugin"
    assert entry.latest_raw == "0.0.1"
    assert entry.latest_version == "0.0.1"
    assert entry.available
    assert entry.repo == "https://github.com/BryanP-JP19/SailwindSeaLifeMod"
    manager.close()


def test_add_catalog_repo_splits_multi_plugin_release(paths: AppPaths, tmp_path: Path, monkeypatch) -> None:
    from sailwind_mod_sync.models import ReleaseAsset, RemoteRelease

    archive = tmp_path / "ShatteredSeas.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            "Shattered Seas Small/ShroudSmall.dll",
            b"MZ" + b"\0" * 16 + b"com.TheOriginOfAllEvil.riverSloop\0",
        )
        zf.writestr(
            "Shattered Seas Large/Clipper.dll",
            b"MZ" + b"\0" * 16 + b"com.TheOriginOfAllEvil.clipper\0",
        )

    class _Http(_NoHttp):
        def download(self, url, dest, progress=None):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.read_bytes())

    def fake_fetch(*args, **kwargs):
        return RemoteRelease(
            tag="b1.2.8",
            name="b1.2.8",
            assets=[ReleaseAsset("ShatteredSeas.zip", "https://example/ShatteredSeas.zip")],
        )

    monkeypatch.setattr("sailwind_mod_sync.manager.fetch_release", fake_fetch)
    manager = Manager(paths=paths, config=AppConfig(), http=_Http())
    entries = manager.add_catalog_repo("https://github.com/TheOriginOfAllEvil/Shattered-Seas-Expansion")
    names = sorted(entry.name for entry in entries)
    assert names == ["Shattered Seas Large", "Shattered Seas Small"]
    by_name = {entry.name: entry for entry in entries}
    assert by_name["Shattered Seas Small"].primary_guid == "com.TheOriginOfAllEvil.riverSloop"
    assert by_name["Shattered Seas Small"].plugin_folders == ["Shattered Seas Small"]
    assert by_name["Shattered Seas Large"].primary_guid == "com.TheOriginOfAllEvil.clipper"
    assert by_name["Shattered Seas Large"].repo.endswith("Shattered-Seas-Expansion")
    manager.close()


def test_add_catalog_repo_generic_plugins_folder_uses_dll_stem(
    paths: AppPaths, tmp_path: Path, monkeypatch
) -> None:
    """Archive with a generic 'plugins' container folder gets the main DLL's
    name and folder recorded instead of 'plugins'.
    """
    from sailwind_mod_sync.models import ReleaseAsset, RemoteRelease

    archive = tmp_path / "SailwindModdingHelper.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            "plugins/SailwindModdingHelper.dll",
            b"MZ" + b"\0" * 16 + b"com.app24.sailwindmoddinghelper\0",
        )

    class _Http(_NoHttp):
        def download(self, url, dest, progress=None):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.read_bytes())

    def fake_fetch(*args, **kwargs):
        return RemoteRelease(
            tag="v2.1.1",
            name="v2.1.1",
            assets=[ReleaseAsset("SailwindModdingHelper.zip", "https://example/SailwindModdingHelper.zip")],
        )

    monkeypatch.setattr("sailwind_mod_sync.manager.fetch_release", fake_fetch)
    manager = Manager(paths=paths, config=AppConfig(), http=_Http())
    entries = manager.add_catalog_repo("https://github.com/AppSailwindMods/SailwindModdingHelper")
    assert len(entries) == 1
    entry = entries[0]
    assert entry.name == "SailwindModdingHelper"
    assert entry.plugin_folders == ["SailwindModdingHelper"]
    manager.close()


def test_add_catalog_repo_rejects_mvc_duplicate(paths: AppPaths, tmp_path: Path, monkeypatch) -> None:
    from sailwind_mod_sync.models import CatalogEntry, ReleaseAsset, RemoteRelease

    archive = tmp_path / "StickyFix.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("StickyFix/StickyFix.dll", b"MZ" + b"\0" * 16 + b"com.nandbrew.stickyfix\0")

    class _Http(_NoHttp):
        def download(self, url, dest, progress=None):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.read_bytes())

    def fake_fetch(*args, **kwargs):
        return RemoteRelease(
            tag="v1.0.0",
            name="v1.0.0",
            assets=[ReleaseAsset("StickyFix.zip", "https://example/StickyFix.zip")],
        )

    monkeypatch.setattr("sailwind_mod_sync.manager.fetch_release", fake_fetch)
    manager = Manager(paths=paths, config=AppConfig(), http=_Http())
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/NANDbrew/StickyFix",
            guids=["com.nandbrew.stickyfix"],
            primary_guid="com.nandbrew.stickyfix",
            name="StickyFix",
            latest_raw="v1.0.0",
            latest_version="1.0.0",
            available=True,
        )
    ]
    try:
        manager.add_catalog_repo("https://github.com/NANDbrew/StickyFix")
        raise AssertionError("expected duplicate catalog plugin to fail")
    except ValueError as exc:
        message = str(exc)
        assert "already in the catalog" in message
        assert "as StickyFix" in message
    manager.close()


def test_add_catalog_repo_keeps_custom_island_api_off_better_ports(
    paths: AppPaths, tmp_path: Path, monkeypatch
) -> None:
    from sailwind_mod_sync.models import ReleaseAsset, RemoteRelease

    archive = tmp_path / "CustomIslandAPI.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            "CustomIslandAPI/CustomIslandAPI.dll",
            b"MZ" + b"\0" * 16 + b"com.winter.customislandapi\0",
        )

    class _Http(_NoHttp):
        def download(self, url, dest, progress=None):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.read_bytes())

    def fake_fetch(*args, **kwargs):
        return RemoteRelease(
            tag="v1.0.1",
            name="v1.0.1",
            assets=[ReleaseAsset("CustomIslandAPI.zip", "https://example/CustomIslandAPI.zip")],
        )

    monkeypatch.setattr("sailwind_mod_sync.manager.fetch_release", fake_fetch)
    manager = Manager(paths=paths, config=AppConfig(), http=_Http())
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/winterspices/CustomIslandAPI",
            guids=["com.winter.betterports"],
            primary_guid="com.winter.betterports",
            name="Better Ports",
            latest_raw="v1.0.1",
            latest_version="1.0.1",
            available=True,
        )
    ]
    entries = manager.add_catalog_repo("https://github.com/winterspices/CustomIslandAPI")
    assert len(entries) == 1
    entry = entries[0]
    assert entry.primary_guid == "com.winter.customislandapi"
    assert entry.name == "CustomIslandAPI"
    assert entry.repo.endswith("/CustomIslandAPI")
    assert find_entry(manager.catalog, "com.winter.customislandapi") is not None
    manager.close()


def test_local_mod_details_lists_installed_versions(paths: AppPaths, tmp_path: Path) -> None:
    from sailwind_mod_sync.models import CatalogEntry

    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    for version in ("1.0.0", "1.1.0"):
        archive = _zip_with(tmp_path / f"{version}.zip", {"Mod/Mod.dll": version.encode()})
        manager.library.ingest_mod_zip(
            "com.example.mod",
            version,
            archive,
            version_raw=f"v{version}",
            repo="https://github.com/example/mod",
            source_url=f"https://example/{version}.zip",
        )
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/example/mod",
            guids=["com.example.mod"],
            primary_guid="com.example.mod",
            name="Example Mod",
            latest_raw="v1.2.0",
            latest_version="1.2.0",
            available=True,
        )
    ]
    pack = manager.packs.create("Crew")
    manager.packs.upsert_mod(
        pack.id,
        PinnedMod(guid="com.example.mod", version="1.1.0", repo="https://github.com/example/mod"),
    )
    details = manager.local_mod_details("com.example.mod", "1.1.0")
    assert details.name == "Example Mod"
    assert details.installed_versions == ["1.1.0", "1.0.0"]
    assert details.catalog_latest == "v1.2.0"
    assert details.pack_pins == [("Crew", "1.1.0")]
    manager.close()



def test_local_mod_details_lists_declared_dependencies(paths: AppPaths, tmp_path: Path) -> None:
    from plugin_metadata_fixture import managed_dll

    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.catalog = [
        CatalogEntry(repo="https://github.com/example/api", guids=["com.example.api"], primary_guid="com.example.api",
                     name="Example API", latest_raw="v2.1.0", latest_version="2.1.0", available=True),
    ]
    consumer = managed_dll(
        (("com.example.consumer", "Consumer", "1.0.0"),),
        dependencies=(("com.example.api", "2.0.0"), ("com.example.extra", 2), ("com.example.helper", 1)),
        incompatibilities=("com.example.old",),
    )
    # A plugin shipped in the same download satisfies its own dependency and isn't listed.
    helper = managed_dll((("com.example.helper", "Helper", "1.0.0"),))
    archive = _zip_with(tmp_path / "consumer.zip", {"Consumer/Consumer.dll": consumer, "Consumer/Helper.dll": helper})
    manager.library.ingest_mod_zip(
        "com.example.consumer", "1.0.0", archive, version_raw="v1.0.0",
        repo="https://github.com/example/consumer", source_url="https://example/consumer.zip",
    )

    details = manager.local_mod_details("com.example.consumer", "1.0.0")

    assert details.required_mods == ["Example API (com.example.api), 2.0.0 or newer"]
    assert details.optional_mods == ["com.example.extra"]
    assert details.incompatible_mods == ["com.example.old"]
    manager.close()


def test_catalog_mod_details_without_download(paths: AppPaths) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/example/mod",
            guids=["com.example.mod"],
            primary_guid="com.example.mod",
            name="Example Mod",
            latest_raw="v1.2.0",
            latest_version="1.2.0",
            available=True,
        )
    ]
    pack = manager.packs.create("Crew")
    manager.packs.upsert_mod(
        pack.id,
        PinnedMod(guid="com.example.mod", version="1.0.0", repo="https://github.com/example/mod"),
    )
    details = manager.catalog_mod_details("com.example.mod")
    assert details.name == "Example Mod"
    assert details.version == "1.2.0"
    assert details.repo == "https://github.com/example/mod"
    assert details.catalog_latest == "v1.2.0"
    assert details.installed_versions == []
    assert details.pack_pins == [("Crew", "1.0.0")]
    assert details.required_mods is None
    manager.close()


def test_catalog_mod_details_uses_downloaded_copy(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    archive = _zip_with(tmp_path / "mod.zip", {"Mod/Mod.dll": b"MZ"})
    manager.library.ingest_mod_zip(
        "com.example.mod",
        "1.1.0",
        archive,
        version_raw="v1.1.0",
        repo="https://github.com/example/mod",
        source_url="https://example/mod.zip",
    )
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/example/mod",
            guids=["com.example.mod"],
            primary_guid="com.example.mod",
            name="Example Mod",
            latest_raw="v1.2.0",
            latest_version="1.2.0",
            available=True,
        )
    ]
    details = manager.catalog_mod_details("com.example.mod")
    assert details.version == "1.1.0"
    assert details.installed_versions == ["1.1.0"]
    assert details.catalog_latest == "v1.2.0"
    assert details.filename
    manager.close()


def test_set_mod_alias_persists_and_overrides_name(paths: AppPaths, tmp_path: Path) -> None:
    from sailwind_mod_sync.library.aliases import load_aliases
    from sailwind_mod_sync.models import CatalogEntry

    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    archive = _zip_with(tmp_path / "gamma.zip", {"Dizzy.Gamma/Dizzy.Gamma.dll": b"MZ"})
    manager.library.ingest_mod_zip(
        "com.dizzy.sailwind.gamma",
        "0.3.3",
        archive,
        version_raw="v0.3.3",
        repo="https://github.com/foxyv/dizzy_sailwind_mods",
        source_url="https://example/gamma.zip",
    )
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/foxyv/dizzy_sailwind_mods",
            guids=["com.dizzy.sailwind.gamma", "com.dizzy.sailwind.calendar"],
            primary_guid="com.dizzy.sailwind.gamma",
            name="dizzy_sailwind_mods",
            latest_raw="v0.3.3",
            latest_version="0.3.3",
            available=True,
        )
    ]
    assert manager.mod_display_name("com.dizzy.sailwind.gamma") == "Dizzy.Gamma"
    shown = manager.set_mod_alias("com.dizzy.sailwind.gamma", "Dizzy Gamma")
    assert shown == "Dizzy Gamma"
    assert load_aliases(paths)["com.dizzy.sailwind.gamma"] == "Dizzy Gamma"
    details = manager.local_mod_details("com.dizzy.sailwind.gamma", "0.3.3")
    assert details.name == "Dizzy Gamma"
    cleared = manager.set_mod_alias("com.dizzy.sailwind.gamma", "")
    assert cleared == "Dizzy.Gamma"
    assert "com.dizzy.sailwind.gamma" not in load_aliases(paths)
    manager.close()


def _catalog_with_repo() -> list[CatalogEntry]:
    return [
        CatalogEntry(
            repo="https://github.com/example/mymod",
            guids=["com.example.mymod"],
            primary_guid="com.example.mymod",
            name="MyMod",
            latest_raw="v1.0.0",
            latest_version="1.0.0",
            available=True,
        )
    ]


def test_scan_updates_raises_token_auth_error_on_401_with_token(
    paths: AppPaths, monkeypatch
) -> None:
    def bad_fetch(*args, **kwargs):
        raise HttpError("HTTP 401 for https://api.github.com", status_code=401)

    monkeypatch.setattr("sailwind_mod_sync.manager.latest_releases", bad_fetch)
    manager = Manager(
        paths=paths,
        config=AppConfig(github_token="ghp_fake"),
        http=_NoHttp(),
    )
    manager.catalog = _catalog_with_repo()
    try:
        with pytest.raises(TokenAuthError):
            manager.scan_updates(live=True)
    finally:
        manager.close()


def test_scan_updates_without_token_ignores_401(paths: AppPaths, monkeypatch) -> None:
    def bad_fetch(*args, **kwargs):
        raise HttpError("HTTP 401 for https://api.github.com", status_code=401)

    monkeypatch.setattr("sailwind_mod_sync.manager.latest_releases", bad_fetch)
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.catalog = _catalog_with_repo()
    try:
        latest = manager.scan_updates(live=True)
    finally:
        manager.close()
    assert latest["com.example.mymod"] == "v1.0.0"


def _custom_fork_entry() -> CatalogEntry:
    return CatalogEntry(
        repo="https://github.com/me/mymod-fork",
        guids=["com.example.mymod"],
        primary_guid="com.example.mymod",
        name="MyMod fork",
        latest_raw="v2.0.0",
        latest_version="2.0.0",
        available=True,
        custom=True,
    )


def test_scan_updates_keeps_custom_entries_the_shared_catalog_covers(paths: AppPaths, monkeypatch) -> None:
    from sailwind_mod_sync.catalog.custom import load_custom_catalog, merge_with_custom, save_custom_catalog

    monkeypatch.setattr(
        "sailwind_mod_sync.manager.latest_releases",
        lambda *args, **kwargs: (RemoteRelease(tag="v1.1.0", name="v1.1.0", assets=[]), None),
    )
    other = CatalogEntry(
        repo="https://github.com/me/other",
        guids=["com.me.other"],
        primary_guid="com.me.other",
        name="Other",
        latest_raw="v1.0.0",
        latest_version="1.0.0",
        available=True,
        custom=True,
    )
    covered = replace(_custom_fork_entry(), repo="https://github.com/example/mymod", latest_raw="v0.9.0")
    save_custom_catalog(paths, [covered, other])
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.catalog = merge_with_custom(_catalog_with_repo(), load_custom_catalog(paths))
    assert [entry.custom for entry in manager.catalog if entry.primary_guid == "com.example.mymod"] == [False]
    try:
        manager.scan_updates(live=True)
    finally:
        manager.close()

    stored = load_custom_catalog(paths)
    kept = next(entry for entry in stored if entry.primary_guid == "com.example.mymod")
    assert kept.repo == "https://github.com/example/mymod"
    assert len(stored) == 2


def test_scan_results_survive_a_restart(paths: AppPaths, monkeypatch) -> None:
    from sailwind_mod_sync.catalog.custom import load_custom_catalog, save_custom_catalog

    monkeypatch.setattr(
        "sailwind_mod_sync.manager.latest_releases",
        lambda *args, **kwargs: (RemoteRelease(tag="v2.1.0", name="v2.1.0", assets=[]), None),
    )
    save_custom_catalog(paths, [_custom_fork_entry()])
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    try:
        manager.scan_updates(live=True)
    finally:
        manager.close()

    restarted = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    restarted.close()
    entry = find_entry(restarted.catalog, "com.example.mymod", "https://github.com/me/mymod-fork")
    assert (entry.latest_raw, entry.latest_version, entry.available) == ("v2.1.0", "2.1.0", True)
    assert load_custom_catalog(paths)[0].latest_raw == "v2.0.0"


def test_update_mod_uses_the_latest_version_of_the_pinned_source(paths: AppPaths, monkeypatch) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    fork_repo = "https://github.com/me/mymod-fork"
    manager.catalog = _catalog_with_repo() + [
        CatalogEntry(
            repo=fork_repo,
            guids=["com.example.mymod"],
            primary_guid="com.example.mymod",
            name="MyMod",
            latest_raw="v2.1.0",
            latest_version="2.1.0",
            available=True,
            custom=True,
        )
    ]
    pack = manager.packs.create("Fork pack")
    manager.packs.upsert_mod(pack.id, PinnedMod(guid="com.example.mymod", version="2.0.0", repo=fork_repo))
    calls: list[dict] = []
    monkeypatch.setattr(manager, "install_mod", lambda *args, **kwargs: calls.append(kwargs))
    try:
        manager.update_mod(pack.id, "com.example.mymod")
    finally:
        manager.close()
    assert calls[0]["repo"] == fork_repo
    assert calls[0]["version"] == "2.1.0"


def test_add_catalog_repo_accepts_fork_of_catalog_mod(paths: AppPaths, tmp_path: Path, monkeypatch) -> None:
    from sailwind_mod_sync.catalog.custom import load_custom_catalog
    from sailwind_mod_sync.models import ReleaseAsset

    archive = tmp_path / "StickyFix.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("StickyFix/StickyFix.dll", b"MZ" + b"\0" * 16 + b"com.nandbrew.stickyfix\0")

    class _Http(_NoHttp):
        def download(self, url, dest, progress=None):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.read_bytes())

    monkeypatch.setattr(
        "sailwind_mod_sync.manager.fetch_release",
        lambda *args, **kwargs: RemoteRelease(
            tag="v1.1.0",
            name="v1.1.0",
            assets=[ReleaseAsset("StickyFix.zip", "https://example/StickyFix.zip")],
        ),
    )
    manager = Manager(paths=paths, config=AppConfig(), http=_Http())
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/NANDbrew/StickyFix",
            guids=["com.nandbrew.stickyfix"],
            primary_guid="com.nandbrew.stickyfix",
            name="StickyFix",
            latest_raw="v1.0.0",
            latest_version="1.0.0",
            available=True,
        )
    ]
    try:
        added = manager.add_catalog_repo("https://github.com/me/StickyFix")
    finally:
        manager.close()
    assert [(entry.primary_guid, entry.repo) for entry in added] == [
        ("com.nandbrew.stickyfix", "https://github.com/me/StickyFix")
    ]
    assert [entry.repo for entry in load_custom_catalog(paths)] == ["https://github.com/me/StickyFix"]


class _TwoSourceHttp(_NoHttp):
    """Serves release v1.2.0 of com.example.mod from any GitHub repository, tagging the DLL with its owner."""

    def get_json(self, url, extra_headers=None, etag=None):
        owner_repo = url.removeprefix("https://api.github.com/repos/").split("/releases/")[0]
        return {
            "tag_name": "v1.2.0",
            "html_url": f"https://github.com/{owner_repo}/releases/tag/v1.2.0",
            "assets": [
                {
                    "name": "Mod.zip",
                    "browser_download_url": f"https://github.com/{owner_repo}/releases/download/v1.2.0/Mod.zip",
                }
            ],
        }, None, False

    def download(self, url, dest, progress=None):
        owner_repo = url.removeprefix("https://github.com/").split("/releases/")[0]
        with zipfile.ZipFile(dest, "w") as zf:
            zf.writestr("Mod/Mod.dll", b"MZ" + owner_repo.encode())


def test_packs_use_their_own_source_of_the_same_version(paths: AppPaths) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_TwoSourceHttp())
    original = manager.packs.create("Original")
    fork = manager.packs.create("Fork")
    manager.packs.upsert_mod(
        original.id, PinnedMod(guid="com.example.mod", version="1.2.0", repo="https://github.com/example/mod")
    )
    manager.packs.upsert_mod(
        fork.id, PinnedMod(guid="com.example.mod", version="1.2.0", repo="https://github.com/me/mod-fork")
    )
    try:
        manager.resolve_pack_artifacts(original.id)
        manager.resolve_pack_artifacts(fork.id)
        assert manager.missing_mods(manager.packs.get(fork.id)) == []
        assert manager.prune_library() == 0
    finally:
        manager.close()

    def dll(pack_id: str) -> bytes:
        return (manager.packs.plugins_dir(pack_id) / "Mod" / "Mod.dll").read_bytes()

    assert dll(original.id) == b"MZexample/mod"
    assert dll(fork.id) == b"MZme/mod-fork"
    assert manager.library_versions("com.example.mod", "https://github.com/me/mod-fork") == [("1.2.0", "v1.2.0")]


def test_set_pack_mod_version_switches_source_of_same_version(paths: AppPaths) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_TwoSourceHttp())
    pack = manager.packs.create("Crew")
    manager.packs.upsert_mod(
        pack.id, PinnedMod(guid="com.example.mod", version="1.2.0", repo="https://github.com/example/mod")
    )
    try:
        manager.resolve_pack_artifacts(pack.id)
        pinned = manager.set_pack_mod_version(
            pack.id, "com.example.mod", "1.2.0", "v1.2.0", repo="https://github.com/me/mod-fork"
        )
    finally:
        manager.close()
    assert pinned.repo == "https://github.com/me/mod-fork"
    assert (manager.packs.plugins_dir(pack.id) / "Mod" / "Mod.dll").read_bytes() == b"MZme/mod-fork"


def test_bundle_keeps_the_source_of_a_variant_artifact(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_TwoSourceHttp())
    original = manager.packs.create("Original")
    fork = manager.packs.create("Fork")
    manager.packs.upsert_mod(
        original.id, PinnedMod(guid="com.example.mod", version="1.2.0", repo="https://github.com/example/mod")
    )
    manager.packs.upsert_mod(
        fork.id, PinnedMod(guid="com.example.mod", version="1.2.0", repo="https://github.com/me/mod-fork")
    )
    bundle = tmp_path / "fork.zip"
    try:
        manager.resolve_pack_artifacts(original.id)
        manager.resolve_pack_artifacts(fork.id)
        manager.export_pack(fork.id, bundle, bundle=True)
    finally:
        manager.close()

    other = Manager(paths=AppPaths(tmp_path / "other"), config=AppConfig(), http=_NoHttp())
    try:
        imported = other.import_pack(bundle)
    finally:
        other.close()
    assert other.missing_mods(imported) == []
    assert (other.packs.plugins_dir(imported.id) / "Mod" / "Mod.dll").read_bytes() == b"MZme/mod-fork"


def test_set_mod_repo_for_one_pack_keeps_the_sources_of_other_packs(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    archive = _zip_with(tmp_path / "mod.zip", {"Mod/Mod.dll": b"MZ"})
    manager.library.ingest_mod_zip(
        "com.example.mod",
        "1.2.0",
        archive,
        version_raw="v1.2.0",
        repo="https://github.com/example/mod",
        source_url="https://github.com/example/mod/releases/download/v1.2.0/Mod.zip",
    )
    target = manager.packs.create("Target")
    other = manager.packs.create("Other")
    blank = manager.packs.create("Blank")
    for pack, repo in ((target, "https://github.com/example/mod"), (other, "https://github.com/example/mod"), (blank, "")):
        manager.packs.upsert_mod(pack.id, PinnedMod(guid="com.example.mod", version="1.2.0", repo=repo))
    try:
        manager.set_mod_repo("com.example.mod", "https://github.com/me/mod-fork", target.id)
    finally:
        manager.close()

    def repo_of(pack_id: str) -> str:
        return manager.packs.get(pack_id).find_mod("com.example.mod").repo

    assert repo_of(target.id) == "https://github.com/me/mod-fork"
    assert repo_of(other.id) == "https://github.com/example/mod"
    assert repo_of(blank.id) == "https://github.com/me/mod-fork"
    assert manager.library.read_mod_meta("com.example.mod", "1.2.0").repo == "https://github.com/example/mod"


def test_first_start_restores_catalog_sources_used_by_packs_and_downloads(paths: AppPaths, tmp_path: Path) -> None:
    import json

    from sailwind_mod_sync.catalog.custom import load_custom_catalog, remove_custom_entry, save_custom_catalog
    from sailwind_mod_sync.library.store import LibraryStore
    from sailwind_mod_sync.packs.modpack import PackStore

    paths.modlist_file.write_text(
        json.dumps([{"guid": "com.example.mod", "repo": "https://github.com/example/mod"}]), encoding="utf-8"
    )
    paths.versions_file.write_text(json.dumps([{"guid": "com.example.mod", "version": "v1.3.0"}]), encoding="utf-8")
    LibraryStore(paths).ingest_mod_zip(
        "com.example.mod",
        "1.1.0",
        _zip_with(tmp_path / "mod.zip", {"Mod/Mod.dll": b"MZ"}),
        version_raw="v1.1.0",
        repo="https://github.com/you/mod",
        source_url="https://github.com/you/mod/releases/download/v1.1.0/Mod.zip",
    )
    packs = PackStore(paths)
    pack = packs.create("Fork pack")
    packs.upsert_mod(pack.id, PinnedMod(guid="com.example.mod", version="1.2.0", repo="https://github.com/me/mod-fork"))
    packs.upsert_mod(pack.id, PinnedMod(guid="com.unlisted.mod", version="1.0.0", repo="https://github.com/me/x"))

    manager = Manager(paths=paths, config=AppConfig(game_path=str(tmp_path)), http=_NoHttp())
    manager.close()

    restored = {(entry.primary_guid, entry.repo, entry.latest_raw) for entry in load_custom_catalog(paths)}
    assert restored == {
        ("com.example.mod", "https://github.com/me/mod-fork", "1.2.0"),
        ("com.example.mod", "https://github.com/you/mod", "v1.1.0"),
    }
    assert find_entry(manager.catalog, "com.example.mod").repo == "https://github.com/example/mod"
    assert find_entry(manager.catalog, "com.example.mod", "https://github.com/me/mod-fork").custom
    assert load_config(paths).catalog_sources_restored

    remaining = remove_custom_entry(load_custom_catalog(paths), "com.example.mod", "https://github.com/me/mod-fork")
    save_custom_catalog(paths, remaining)
    Manager(paths=paths, config=load_config(paths), http=_NoHttp()).close()
    assert len(load_custom_catalog(paths)) == 1


class _StickyFixCatalogHttp(_NoHttp):
    """Serves a ModVersionChecker catalog that lists StickyFix with the given version."""

    def __init__(self, version: str) -> None:
        super().__init__()
        self.version = version

    def get_json(self, url, extra_headers=None, etag=None):
        from sailwind_mod_sync import constants

        if url == constants.JSDELIVR_MODLIST:
            return [{"guid": "com.nandbrew.stickyfix", "repo": "https://github.com/NANDbrew/StickyFix"}], None, False
        if url == constants.JSDELIVR_VERSIONS:
            return [{"guid": "com.nandbrew.stickyfix", "version": self.version}], None, False
        raise HttpError("HTTP 404", status_code=404)


def test_scanned_prerelease_survives_a_restart_until_a_release_supersedes_it(paths: AppPaths, monkeypatch) -> None:
    from sailwind_mod_sync.catalog.custom import save_custom_catalog

    monkeypatch.setattr(
        "sailwind_mod_sync.manager.latest_releases",
        lambda *args, **kwargs: (
            RemoteRelease(tag="v2.1.0", name="v2.1.0", assets=[]),
            RemoteRelease(tag="v2.2.0-rc1", name="v2.2.0-rc1", assets=[], prerelease=True),
        ),
    )
    save_custom_catalog(paths, [_custom_fork_entry()])
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    try:
        manager.scan_updates(live=True)
    finally:
        manager.close()

    restarted = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    restarted.close()
    entry = find_entry(restarted.catalog, "com.example.mymod", "https://github.com/me/mymod-fork")
    assert (entry.latest_raw, entry.prerelease_raw) == ("v2.1.0", "v2.2.0-rc1")

    save_custom_catalog(paths, [replace(_custom_fork_entry(), latest_raw="v2.2.0", latest_version="2.2.0")])
    released = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    released.close()
    entry = find_entry(released.catalog, "com.example.mymod", "https://github.com/me/mymod-fork")
    assert (entry.latest_raw, entry.prerelease_raw) == ("v2.2.0", "")


@pytest.mark.parametrize(
    ("prereleases", "expected"),
    [(False, ("2.1.0", "v2.1.0")), (True, ("2.2.0-rc1", "v2.2.0-rc1"))],
)
def test_update_mod_follows_the_prerelease_setting(paths: AppPaths, monkeypatch, prereleases, expected) -> None:
    manager = Manager(paths=paths, config=AppConfig(prerelease_updates=prereleases), http=_NoHttp())
    manager.catalog = [
        replace(_catalog_with_repo()[0], latest_raw="v2.1.0", latest_version="2.1.0", prerelease_raw="v2.2.0-rc1")
    ]
    pack = manager.packs.create("Pack")
    manager.packs.upsert_mod(pack.id, PinnedMod(guid="com.example.mymod", version="2.0.0"))
    calls: list[dict] = []
    monkeypatch.setattr(manager, "install_mod", lambda *args, **kwargs: calls.append(kwargs))
    try:
        manager.update_mod(pack.id, "com.example.mymod")
    finally:
        manager.close()
    assert (calls[0]["version"], calls[0]["version_raw"]) == expected


def test_update_mod_keeps_an_installed_prerelease_newer_than_the_release(paths: AppPaths, monkeypatch) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.catalog = [replace(_catalog_with_repo()[0], latest_raw="v1.9.0", latest_version="1.9.0")]
    pack = manager.packs.create("Pack")
    manager.packs.upsert_mod(pack.id, PinnedMod(guid="com.example.mymod", version="2.0.0-rc1"))
    calls: list[dict] = []
    monkeypatch.setattr(manager, "install_mod", lambda *args, **kwargs: calls.append(kwargs))
    try:
        kept = manager.update_mod(pack.id, "com.example.mymod")
    finally:
        manager.close()
    assert calls == []
    assert kept.version == "2.0.0-rc1"


def test_scanned_version_keeps_mod_available_that_the_catalog_lists_as_none(paths: AppPaths, monkeypatch) -> None:
    monkeypatch.setattr(
        "sailwind_mod_sync.manager.latest_releases",
        lambda *args, **kwargs: (RemoteRelease(tag="v1.0.4", name="v1.0.4", assets=[]), None),
    )
    manager = Manager(paths=paths, config=AppConfig(), http=_StickyFixCatalogHttp("none"))
    try:
        assert not find_entry(manager.refresh_catalog(), "com.nandbrew.stickyfix").available
        manager.scan_updates(live=True)
        assert find_entry(manager.refresh_catalog(), "com.nandbrew.stickyfix").latest_raw == "v1.0.4"
    finally:
        manager.close()

    restarted = Manager(paths=paths, config=AppConfig(), http=_StickyFixCatalogHttp("v1.1.0"))
    try:
        sticky = find_entry(restarted.catalog, "com.nandbrew.stickyfix")
        assert (sticky.latest_raw, sticky.available) == ("v1.0.4", True)
        assert find_entry(restarted.refresh_catalog(), "com.nandbrew.stickyfix").latest_raw == "v1.1.0"
    finally:
        restarted.close()


def test_update_mods_continues_past_failures(paths: AppPaths, monkeypatch) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Crew")

    from sailwind_mod_sync.manager import ChangeCancelled

    def fake_update(pack_id, guid, progress=None, **kwargs):
        if guid == "com.example.broken":
            raise RuntimeError("No GitHub release")
        if guid == "com.example.declined":
            raise ChangeCancelled("Kept the deferred version")
        return PinnedMod(guid=guid, version="2.0.0")

    monkeypatch.setattr(manager, "update_mod", fake_update)
    messages: list[str] = []
    try:
        updated, failures = manager.update_mods(
            pack.id, ["com.example.broken", "com.example.declined", "com.example.mod"], progress=messages.append
        )
    finally:
        manager.close()
    assert [pin.guid for pin in updated] == ["com.example.mod"]
    # Declining a deferred dependency's update is the player's choice, not a failure.
    assert failures == ["com.example.broken: No GitHub release"]
    assert messages == [
        "Updating com.example.broken (1/3)…", "Updating com.example.declined (2/3)…", "Updating com.example.mod (3/3)…",
    ]


def test_clear_cache_deletes_downloadable_data_and_keeps_user_data(paths: AppPaths, tmp_path: Path) -> None:
    import json

    from sailwind_mod_sync.catalog.custom import load_custom_catalog, save_custom_catalog
    from sailwind_mod_sync.library.store import LibraryStore

    listed = json.dumps([{"guid": "com.example.mod", "repo": "https://github.com/example/mod"}])
    for cached in (paths.modlist_file, paths.versions_file, paths.extra_modlist_file, paths.scanned_versions_file):
        cached.write_text(listed, encoding="utf-8")
    (paths.etag_dir / "example_mod.etag").write_text("W/1", encoding="utf-8")
    (paths.library_bepinex / "5.4.2305").mkdir(parents=True)
    (paths.library_bepinex / "5.4.2305" / "BepInExPack.zip").write_bytes(b"zip")
    (paths.updates_dir / "payload").mkdir(parents=True)
    store = LibraryStore(paths)
    archive = _zip_with(tmp_path / "mod.zip", {"Mod/Mod.dll": b"MZ"})
    store.ingest_mod_zip(
        "com.example.mod",
        "1.0.0",
        archive,
        version_raw="v1.0.0",
        repo="https://github.com/example/mod",
        source_url="https://github.com/example/mod/releases/download/v1.0.0/Mod.zip",
    )
    store.ingest_mod_zip("local.discord.mod", "1.0.0", archive, version_raw="1.0.0", repo="", source_url=str(archive))
    save_custom_catalog(paths, [_custom_fork_entry()])
    (paths.backups_dir / "BepInEx.zip").write_bytes(b"backup")
    config = AppConfig(last_catalog_refresh="2026-10-05T08:00:00+00:00")
    manager = Manager(paths=paths, config=config, http=_NoHttp())
    pack = manager.packs.create("Crew")
    try:
        expected = manager.cache_size()
        result = manager.clear_cache()
    finally:
        manager.close()

    assert result.failures == []
    assert result.freed_bytes == expected > 0
    assert manager.cache_size() == 0
    assert not paths.modlist_file.exists() and not paths.scanned_versions_file.exists()
    assert paths.etag_dir.is_dir() and not any(paths.etag_dir.iterdir())
    assert not any(paths.library_bepinex.iterdir()) and not any(paths.updates_dir.iterdir())
    assert [entry.guid for entry in store.list_mods()] == ["local.discord.mod"]
    assert not (paths.library_mods / "com.example.mod").exists()
    assert len(load_custom_catalog(paths)) == 1
    assert [entry.primary_guid for entry in manager.catalog] == ["com.example.mymod"]
    assert manager.packs.exists(pack.id)
    assert (paths.backups_dir / "BepInEx.zip").exists()
    assert load_config(paths).last_catalog_refresh == ""


def test_clear_cache_deletes_imported_mods_only_when_asked(paths: AppPaths, tmp_path: Path) -> None:
    from sailwind_mod_sync.library.store import LibraryStore

    archive = _zip_with(tmp_path / "mod.zip", {"Mod/Mod.dll": b"MZ"})
    LibraryStore(paths).ingest_mod_zip(
        "local.discord.mod", "1.0.0", archive, version_raw="1.0.0", repo="", source_url=str(archive)
    )
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    try:
        imported = manager.imported_mods_size()
        assert imported > 0
        manager.clear_cache()
        assert manager.library.has_mod("local.discord.mod", "1.0.0")
        result = manager.clear_cache(include_imported=True)
    finally:
        manager.close()
    assert result.freed_bytes >= imported
    assert manager.library.list_mods() == []
    assert not any(paths.library_mods.iterdir())


def test_undownloadable_mods_leaves_out_mods_with_a_known_repository(paths: AppPaths) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.catalog = _catalog_with_repo()
    pack = manager.packs.create("Crew")
    for pinned in (
        PinnedMod(guid="com.example.pinned", version="1.0.0", repo="https://github.com/example/pinned"),
        PinnedMod(guid="com.example.mymod", version="1.0.0"),
        PinnedMod(guid=COOP_GUID, version="0.3.2"),
        PinnedMod(guid="local.discord.mystery", version="1.0.0"),
    ):
        manager.packs.upsert_mod(pack.id, pinned)
    try:
        pack = manager.packs.get(pack.id)
        assert len(manager.missing_mods(pack)) == 4
        assert [mod.guid for mod in manager.undownloadable_mods(pack)] == ["local.discord.mystery"]
    finally:
        manager.close()


def test_hide_catalog_mod_keys_the_source(paths: AppPaths) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    try:
        manager.hide_catalog_mod("com.example.mod", "https://github.com/Foxyv/Mod.git")
        manager.hide_catalog_mod("com.example.mod", "https://github.com/foxyv/mod")
        assert manager.config.hidden_catalog_mods == ["com.example.mod|https://github.com/foxyv/mod"]
        manager.unhide_catalog_mod("com.example.mod|https://github.com/foxyv/mod")
        assert load_config(paths).hidden_catalog_mods == []
    finally:
        manager.close()


def test_strict_library_versions_leave_out_imported_files(paths: AppPaths, tmp_path: Path) -> None:
    archive = _zip_with(tmp_path / "mod.zip", {"Mod/Mod.dll": b"MZ"})
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.library.ingest_mod_zip(
        "com.example.mod", "1.0.0", archive, version_raw="1.0.0", repo="", source_url=str(archive)
    )
    manager.library.ingest_mod_zip(
        "com.example.mod",
        "1.1.0",
        archive,
        version_raw="v1.1.0",
        repo="https://github.com/me/mod-fork",
        source_url="https://github.com/me/mod-fork/releases/download/v1.1.0/Mod.zip",
    )
    try:
        fork = "https://github.com/me/mod-fork"
        assert manager.library_versions("com.example.mod", fork) == [("1.1.0", "v1.1.0"), ("1.0.0", "1.0.0")]
        assert manager.library_versions("com.example.mod", fork, strict=True) == [("1.1.0", "v1.1.0")]
    finally:
        manager.close()


def _drag_pack(manager: Manager, tmp_path: Path, name: str = "Drag") -> tuple[str, Path]:
    """A pack whose Better Drag style mod ships a DLL and an overrides file; return its id and plugins folder."""
    archive = _zip_with(tmp_path / "drag.zip", {"Drag/drag.dll": b"MZ", "Drag/ship.json": b'{"brig": 1}\n'})
    manager.library.ingest_mod_zip(
        "com.example.betterdrag", "1.0.0", archive, version_raw="1.0.0", repo="https://github.com/example/drag",
        source_url="https://example/drag.zip",
    )
    pack = manager.packs.create(name)
    return pack.id, manager.packs.plugins_dir(pack.id)


def test_prepare_keeps_files_edited_before_the_install_record_existed(paths: AppPaths, tmp_path: Path) -> None:
    import shutil

    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    guid = "com.example.betterdrag"
    pack_id, plugins = _drag_pack(manager, tmp_path)
    manager.packs.upsert_mod(pack_id, PinnedMod(
        guid=guid, version="1.0.0", repo="https://github.com/example/drag", plugin_folders=["Drag"],
    ))
    # What an older release left behind: the package copied in and edited by the player.
    shutil.copytree(manager.library.mod_extracted(guid, "1.0.0") / "Drag", plugins / "Drag")
    (plugins / "Drag/ship.json").write_bytes(b'{"brig": 2}\n')
    copy = manager.packs.duplicate(pack_id, "Copy")
    for target in (pack_id, copy.id, pack_id, copy.id):
        manager.resolve_pack_artifacts(target, resolve_conflicts=lambda _c: pytest.fail("Nothing to ask"))
        folder = manager.packs.plugins_dir(target) / "Drag"
        assert (folder / "ship.json").read_bytes() == b'{"brig": 2}\n'
        assert (folder / "drag.dll").read_bytes() == b"MZ"
    manager.close()


def test_removed_mod_comes_back_clean(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    guid = "com.example.betterdrag"
    pack_id, plugins = _drag_pack(manager, tmp_path)
    manager.add_library_mod_to_pack(pack_id, guid, "1.0.0")
    (plugins / "Drag/ship.json").write_bytes(b'{"brig": 2}\n')
    (plugins / "Drag/scramble_1.json").write_bytes(b"{}")
    manager.packs.remove_mod(pack_id, guid)
    assert not (plugins / "Drag").exists()
    manager.add_library_mod_to_pack(pack_id, guid, "1.0.0")
    manager.resolve_pack_artifacts(pack_id, resolve_conflicts=lambda _c: pytest.fail("Nothing to ask"))
    assert {path.name: path.read_bytes() for path in (plugins / "Drag").iterdir()} == {
        "drag.dll": b"MZ", "ship.json": b'{"brig": 1}\n',
    }
    manager.close()


@pytest.mark.parametrize("second_enabled", [True, False])
def test_mods_sharing_a_plugin_folder_keep_each_others_files(
    paths: AppPaths, tmp_path: Path, second_enabled: bool,
) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Shared folder")
    for name, enabled in (("first", True), ("second", second_enabled)):
        guid = f"com.example.{name}"
        archive = _zip_with(tmp_path / f"{name}.zip", {f"Common/{name}.dll": name.encode()})
        manager.library.ingest_mod_zip(
            guid, "1.0.0", archive, version_raw="1.0.0", repo=f"https://github.com/example/{name}",
            source_url=f"https://example/{name}.zip",
        )
        # Pins can arrive from a share code, which does not check folder ownership.
        manager.packs.upsert_mod(pack.id, PinnedMod(
            guid=guid, version="1.0.0", repo=f"https://github.com/example/{name}",
            enabled=enabled, plugin_folders=["Common"],
        ))
    expected = {"first.dll", "second.dll"} if second_enabled else {"first.dll"}
    for _ in range(3):
        manager.resolve_pack_artifacts(pack.id)
        assert {path.name for path in (manager.packs.plugins_dir(pack.id) / "Common").iterdir()} == expected
    manager.close()


_AGE_OF_EXPLORATION = CatalogEntry(
    repo="https://github.com/winterspices/AgeOfExploration",
    guids=["com.winter.ageofexploration"],
    primary_guid="com.winter.ageofexploration",
    name="Age of Exploration",
    latest_raw="v0.2.6",
    latest_version="0.2.6",
    available=True,
)


def _pack_with_flight_speed_and_age_of_exploration(manager: Manager, tmp_path: Path, flight_guid: str, dll: bytes):
    """A local plugin imported into a pack that also has Age of Exploration."""
    for guid, version, folder, payload in (
        ("com.winter.ageofexploration", "0.2.6", "AgeOfExploration", b"MZ"),
        (flight_guid, "1.0.2", "FlightSpeed", dll),
    ):
        archive = _zip_with(tmp_path / f"{folder}.zip", {f"{folder}/{folder}.dll": payload})
        manager.library.ingest_mod_zip(guid, version, archive, version_raw=version, repo="", source_url="local")
    pack = manager.packs.create("Default")
    manager.add_library_mod_to_pack(pack.id, "com.winter.ageofexploration", "0.2.6")
    manager.add_library_mod_to_pack(pack.id, flight_guid, "1.0.2")
    manager.catalog = [_AGE_OF_EXPLORATION]
    return pack.id, manager.packs.manifest_path(pack.id).read_bytes()


def test_associate_refuses_to_turn_a_declared_plugin_into_another_mod(paths: AppPaths, tmp_path: Path) -> None:
    from plugin_metadata_fixture import managed_dll

    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    guid = "com.example.flightspeed"
    dll = managed_dll(((guid, "Flight and Speed", "1.0.2"),))
    pack_id, before = _pack_with_flight_speed_and_age_of_exploration(manager, tmp_path, guid, dll)

    with pytest.raises(ValueError, match="declares its own BepInEx GUID"):
        manager.associate_mod(guid, "1.0.2", catalog_entry=_AGE_OF_EXPLORATION, pack_id=pack_id)

    assert manager.packs.manifest_path(pack_id).read_bytes() == before
    assert manager.library.has_mod(guid, "1.0.2")
    assert not manager.library.has_mod("com.winter.ageofexploration", "1.0.2")
    manager.close()


def test_associate_refuses_to_replace_a_mod_already_in_the_pack(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    guid = "local.flightspeed"
    pack_id, before = _pack_with_flight_speed_and_age_of_exploration(manager, tmp_path, guid, b"MZ")

    with pytest.raises(ValueError, match="would replace that mod"):
        manager.associate_mod(guid, "1.0.2", catalog_entry=_AGE_OF_EXPLORATION, pack_id=pack_id)

    assert manager.packs.manifest_path(pack_id).read_bytes() == before
    manager.close()


def test_folder_error_names_the_mod_that_owns_it(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack_id, _ = _pack_with_flight_speed_and_age_of_exploration(
        manager, tmp_path, "com.example.flightspeed", b"MZ",
    )
    pack = manager.packs.get(pack_id)
    pack.find_mod("com.winter.ageofexploration").plugin_folders = ["FlightSpeed"]
    manager.packs.save(pack)

    with pytest.raises(ValueError, match=r"FlightSpeed belongs to .*\(com\.winter\.ageofexploration\)"):
        manager.add_library_mod_to_pack(pack_id, "com.example.flightspeed", "1.0.2")
    manager.close()


def test_pasted_repository_links_a_declared_plugin_without_renaming_it(paths: AppPaths, tmp_path: Path) -> None:
    from plugin_metadata_fixture import managed_dll

    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    guid = "com.example.flightspeed"
    pack_id, _ = _pack_with_flight_speed_and_age_of_exploration(
        manager, tmp_path, guid, managed_dll(((guid, "Flight and Speed", "1.0.2"),)),
    )

    result = manager.associate_mod(guid, "1.0.2", repo=_AGE_OF_EXPLORATION.repo, pack_id=pack_id)

    assert result == guid
    pack = manager.packs.get(pack_id)
    assert pack.find_mod(guid).plugin_folders == ["FlightSpeed"]
    assert pack.find_mod("com.winter.ageofexploration").plugin_folders == ["AgeOfExploration"]
    manager.close()


def _dependency_manager(paths: AppPaths, tmp_path: Path) -> Manager:
    """Return a manager whose catalog and library have a consumer mod that declares a hard dependency on an API."""
    from plugin_metadata_fixture import managed_dll

    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.catalog = []
    for guid, name, deps in (
        ("com.example.consumer", "Consumer", (("com.example.api", 1),)),
        ("com.example.api", "Example API", ()),
    ):
        repo = f"https://github.com/example/{name.replace(' ', '')}"
        manager.catalog.append(CatalogEntry(name=name, repo=repo, guids=[guid], primary_guid=guid,
                                            latest_raw="v1.0.0", latest_version="1.0.0", available=True))
        archive = _zip_with(tmp_path / f"{name}.zip", {
            f"{name}/{name}.dll": managed_dll(((guid, name, "1.0.0"),), dependencies=deps),
        })
        manager.library.ingest_mod_zip(guid, "1.0.0", archive, version_raw="v1.0.0", repo=repo,
                                       source_url=f"{repo}/releases/download/v1.0.0/{name}.zip")
    return manager


@pytest.mark.parametrize("answer, pinned", [
    (True, ["com.example.api", "com.example.consumer"]),
    (False, ["com.example.consumer"]),
])
def test_adding_a_mod_offers_its_required_mods(
    paths: AppPaths, tmp_path: Path, answer: bool, pinned: list[str]
) -> None:
    manager = _dependency_manager(paths, tmp_path)
    pack = manager.packs.create("Deps")
    asked = []

    manager.install_mod(pack.id, "com.example.consumer",
                        resolve_dependencies=lambda plan: asked.append(plan) or answer)

    assert [plan.download for plan in asked] == [["com.example.api"]]
    assert [mod.guid for mod in manager.packs.get(pack.id).mods] == pinned
    manager.close()


def test_approved_disabled_requirement_comes_back_on(paths: AppPaths, tmp_path: Path) -> None:
    manager = _dependency_manager(paths, tmp_path)
    pack = manager.packs.create("Deps")
    manager.add_library_mod_to_pack(pack.id, "com.example.api", "1.0.0")
    manager.set_mod_enabled(pack.id, "com.example.api", False)

    manager.install_mod(pack.id, "com.example.consumer", resolve_dependencies=lambda plan: plan.enable == ["com.example.api"])

    assert manager.packs.get(pack.id).find_mod("com.example.api").enabled
    manager.close()


def test_cancelling_the_dependency_question_changes_nothing(paths: AppPaths, tmp_path: Path) -> None:
    from sailwind_mod_sync.manager import ChangeCancelled

    manager = _dependency_manager(paths, tmp_path)
    pack = manager.packs.create("Deps")
    with pytest.raises(ChangeCancelled):
        manager.install_mod(pack.id, "com.example.consumer", resolve_dependencies=lambda plan: None)
    assert manager.packs.get(pack.id).mods == []
    manager.close()


def test_imported_mods_get_what_they_need(paths: AppPaths, tmp_path: Path) -> None:
    manager = _dependency_manager(paths, tmp_path)
    pack = manager.packs.create("Shared")
    manager.add_library_mod_to_pack(pack.id, "com.example.consumer", "1.0.0")
    # Mods without a readable download, like this one, are left alone.
    manager.packs.upsert_mod(pack.id, PinnedMod(guid="com.example.unknown", version="1.0.0"))

    assert not manager.imported_dependency_plan(pack.id, ["com.example.unknown"])
    plan = manager.imported_dependency_plan(pack.id, ["com.example.consumer"])
    assert plan.download == ["com.example.api"]
    manager.apply_dependency_plan(pack.id, plan)
    assert {mod.guid for mod in manager.packs.get(pack.id).mods} >= {"com.example.api", "com.example.consumer"}
    assert not manager.imported_dependency_plan(pack.id, ["com.example.consumer"])
    manager.close()


def test_helmvr_gets_uuvr_from_its_known_repo_although_uuvr_is_not_listed(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.library.ingest_mod_zip(
        "com.skeptic043.sailwind.helmvr", "0.10.0",
        _zip_with(tmp_path / "HelmVR-0.10.0.zip", {"BepInEx/plugins/HelmVR/HelmVR.dll": b"MZ"}),
        version_raw="0.10.0", repo="", source_url="HelmVR-0.10.0.zip",
    )
    pack = manager.packs.list_packs()[0]
    manager.add_library_mod_to_pack(pack.id, "com.skeptic043.sailwind.helmvr", "0.10.0")

    plan = manager.imported_dependency_plan(pack.id, ["com.skeptic043.sailwind.helmvr"])
    assert (plan.download, plan.missing) == (["raicuparta.uuvr-legacy"], [])
    assert manager.mod_display_name("raicuparta.uuvr-legacy") == "UUVR"
    manager.close()


def test_importing_a_vr_pack_does_not_list_uuvr_in_the_catalog(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    source = manager.packs.create("VR")
    for guid, repo in (
        ("com.skeptic043.sailwind.helmvr", "https://github.com/Skeptic043/Sailwind-HelmVR"),
        ("raicuparta.uuvr-legacy", "https://github.com/Raicuparta/uuvr"),
    ):
        manager.packs.upsert_mod(source.id, PinnedMod(guid=guid, version="1.0.0", repo=repo))
    dest = tmp_path / "vr.json"
    manager.export_pack(source.id, dest, bundle=False)
    manager.packs.delete(source.id)
    manager.import_pack(dest)
    assert find_entry(manager.catalog, "com.skeptic043.sailwind.helmvr") is not None
    assert find_entry(manager.catalog, "raicuparta.uuvr-legacy") is None
    manager.close()


def test_dependents_include_removal_only_rules_and_skip_disabled_pins(paths: AppPaths, tmp_path: Path) -> None:
    manager = _dependency_manager(paths, tmp_path)
    pack = manager.packs.create("Deps")
    manager.add_library_mod_to_pack(pack.id, "com.example.api", "1.0.0")
    manager.add_library_mod_to_pack(pack.id, "com.example.consumer", "1.0.0")
    # Pins without a download still count through the rules: Mug Fix is pointless without Old Chronian.
    manager.packs.upsert_mod(pack.id, PinnedMod(guid="com.Aquilartz.OldChronian", version="1.0.0"))
    manager.packs.upsert_mod(pack.id, PinnedMod(guid="com.nandbrew.ChronianMugFix", version="1.0.0"))

    assert manager.dependents(pack.id, "com.example.api") == ["com.example.consumer"]
    assert manager.dependents(pack.id, "com.Aquilartz.OldChronian") == ["com.nandbrew.ChronianMugFix"]
    manager.set_mod_enabled(pack.id, "com.example.consumer", False)
    assert manager.dependents(pack.id, "com.example.api", enabled_only=True) == []
    manager.close()


def test_read_plugins_follow_a_new_download_of_the_same_version(paths: AppPaths, tmp_path: Path) -> None:
    from plugin_metadata_fixture import managed_dll

    manager = _dependency_manager(paths, tmp_path)
    pack = manager.packs.create("Deps")
    manager.add_library_mod_to_pack(pack.id, "com.example.api", "1.0.0")
    manager.add_library_mod_to_pack(pack.id, "com.example.consumer", "1.0.0")
    manager.plugin_owners(pack.id)
    assert manager.dependents(pack.id, "com.example.api") == ["com.example.consumer"]

    # The same release downloaded again no longer needs the API.
    archive = _zip_with(tmp_path / "Consumer-fixed.zip", {
        "Consumer/Consumer.dll": managed_dll((("com.example.consumer", "Consumer", "1.0.0"),)),
    })
    repo = "https://github.com/example/Consumer"
    manager.library.ingest_mod_zip("com.example.consumer", "1.0.0", archive, version_raw="v1.0.0", repo=repo,
                                   source_url=f"{repo}/releases/download/v1.0.0/Consumer.zip")

    assert manager.dependents(pack.id, "com.example.api") == []
    manager.close()


def test_install_declared_plugin_from_custom_repo_only_installs_its_folder(manager, tmp_path, monkeypatch):
    from plugin_metadata_fixture import managed_dll
    from sailwind_mod_sync.models import ReleaseAsset, RemoteRelease

    archive = tmp_path / "Both.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for name in ("Alpha", "Beta"):
            plugin = (f"example.{name.lower()}", f"{name} Mod", "1.0.0")
            zf.writestr(f"{name}Mod/{name}.dll", managed_dll((plugin,)))

    def fetch(*args, **kwargs):
        assets = [ReleaseAsset(name, f"https://example/{name}") for name in ("Both.zip", "Extras.zip")]
        return RemoteRelease(tag="v1.0.0", name="v1.0.0", assets=assets)

    def download(url, dest, progress=None):
        if dest.name == "Extras.zip":
            with zipfile.ZipFile(dest, "w") as zf:
                zf.writestr("manual.txt", "Help")
        else:
            dest.write_bytes(archive.read_bytes())

    monkeypatch.setattr(manager.http, "download", download)
    monkeypatch.setattr("sailwind_mod_sync.manager.fetch_release", fetch)
    monkeypatch.setattr("sailwind_mod_sync.library.download.fetch_release", fetch)
    repo = "https://github.com/example/Both"
    entries = manager.add_catalog_repo(repo)
    assert sorted(entry.name for entry in entries) == ["Alpha Mod", "Beta Mod"]
    pack = manager.packs.create("Separate")
    pin = manager.install_mod(pack.id, "example.alpha", repo=repo)
    plugins = manager.packs.plugins_dir(pack.id)
    assert [p.name for p in plugins.iterdir()] == ["AlphaMod"]
    assert pin.plugin_folders == ["AlphaMod"]
    assert (plugins / "AlphaMod/Alpha.dll").is_file()
    assert manager.packs.get(pack.id).find_mod("example.beta") is None
    manager.install_mod(pack.id, "example.beta", repo=repo)
    assert (plugins / "BetaMod/Beta.dll").is_file()
    assert (plugins / "AlphaMod/Alpha.dll").is_file()


def test_multiple_generic_folders_select_by_dll_name(tmp_path):
    from sailwind_mod_sync.library.extract import normalize_plugin_archive

    archive = tmp_path / "Generic.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("mod/Alpha.dll", b"alpha")
        zf.writestr("mods/Beta.dll", b"beta")
    for name in ("Alpha", "Beta"):
        dest = tmp_path / name
        assert normalize_plugin_archive(archive, dest, keep_folders=[name]) == [name]
        assert (dest / name / f"{name}.dll").is_file()


def test_pack_dates_follow_version_changes_only(manager, tmp_path):
    from plugin_metadata_fixture import managed_dll

    pack = manager.packs.create("History")
    dll = tmp_path / "Dates.dll"

    def install(version):
        dll.write_bytes(managed_dll((("example.dates", "Dates", version),)))
        manager.import_local_mod(dll, pack.id)
        return manager.packs.get(pack.id).find_mod("example.dates")

    first = install("1.0.0")
    assert first.added_at and not first.updated_at
    second = install("2.0.0")
    assert second.added_at == first.added_at and second.updated_at
    assert install("2.0.0").updated_at == second.updated_at
    manager.set_mod_enabled(pack.id, first.guid, False)
    assert manager.packs.get(pack.id).find_mod(first.guid).updated_at == second.updated_at
    older = install("1.0.0")
    assert older.added_at == first.added_at and older.updated_at > second.updated_at
    assert not PinnedMod.from_dict({"guid": "legacy", "version": "1.0"}).added_at


def test_paused_model_requires_consent_for_bundled_upgrade(paths, tmp_path):
    from sailwind_mod_sync.manager import ChangeCancelled

    manager = _coop_manager(paths, tmp_path, model_versions=("0.1.7",))
    pack = manager.packs.create("Co-op")
    manager.add_library_mod_to_pack(pack.id, PLAYER_MODEL_GUID, "0.1.7")
    manager.set_update_preference(pack.id, PLAYER_MODEL_GUID, "", True)
    with pytest.raises(ChangeCancelled):
        manager.set_pack_mod_version(pack.id, COOP_GUID, "0.6.0", "v0.6.0")
    assert manager.packs.get(pack.id).find_mod(PLAYER_MODEL_GUID).version == "0.1.7"
    manager.confirm_deferred = lambda name, guid, target: guid == PLAYER_MODEL_GUID and target == "0.2.0"
    manager.set_pack_mod_version(pack.id, COOP_GUID, "0.6.0", "v0.6.0")
    model = manager.packs.get(pack.id).find_mod(PLAYER_MODEL_GUID)
    assert model.version == "0.2.0" and model.updates_paused
    manager.close()


def test_skipped_dependency_needs_consent_before_enable(manager, monkeypatch):
    from sailwind_mod_sync.manager import ChangeCancelled
    from sailwind_mod_sync.packs.dependencies import DependencyPlan

    guid = "example.test"
    pack = manager.packs.create("Skipped")
    manager.packs.upsert_mod(pack.id, PinnedMod(guid, "0.9.0", enabled=False))
    manager.set_update_preference(pack.id, guid, "v1.0.0", False)
    plan = DependencyPlan("example.other", enable=[guid], update=[guid])
    with pytest.raises(ChangeCancelled):
        manager.apply_dependency_plan(pack.id, plan)
    assert not manager.packs.get(pack.id).find_mod(guid).enabled
    calls = []
    monkeypatch.setattr(manager, "install_mod", lambda *args, **kwargs: calls.append(args))
    manager.update_mod(pack.id, guid)
    assert calls == [(pack.id, guid)]

def test_skip_dependency_changes_preserves_disabled_pin(manager):
    from sailwind_mod_sync.packs.dependencies import DependencyPlan

    pack = manager.packs.create("Declined")
    manager.packs.upsert_mod(pack.id, PinnedMod("api", "1.0", enabled=False))
    manager.apply_dependency_plan(pack.id, DependencyPlan("consumer", enable=["api"]), add=False)
    assert not manager.packs.get(pack.id).find_mod("api").enabled


def test_local_replacement_without_repo_checks_requirements():
    from types import SimpleNamespace
    from sailwind_mod_sync.ui.main_window import MainWindow

    checks = []
    window = SimpleNamespace(
        _reload_views=lambda: None, pack_view=SimpleNamespace(reveal_mod=lambda guid: None),
        statusBar=lambda: SimpleNamespace(showMessage=lambda text: None),
        current_pack_id=lambda: "pack", _dependency_name=str,
        _add_imported_dependencies=lambda pack, name, guids: checks.append((pack, guids)),
        _offer_catalog_association=lambda *args, **kwargs: None,
    )
    MainWindow._local_mods_imported(window, [PinnedMod("local", "2.0"), PinnedMod("new", "1.0")],
                                    {"local": "1.0"})
    assert checks == [("pack", ["local", "new"])]


def test_bundled_plugin_too_old_cannot_be_fixed_by_adding_duplicate(paths, tmp_path, monkeypatch):
    from sailwind_mod_sync.game.plugin_metadata import PluginDependency, PluginMetadata

    manager = _dependency_manager(paths, tmp_path)
    pack = manager.packs.create("Bundle")
    monkeypatch.setattr(manager, "_artifact_plugins", lambda *args: [
        PluginMetadata("consumer", "A", "1.0", (PluginDependency("api", True, "2.0"),)),
        PluginMetadata("api", "B", "1.0"),
    ])
    plan = manager.dependency_plan(pack.id, "consumer", "1.0")
    assert plan and not plan.download
    assert any("api" in line and "2.0" in line for line in plan.problems)
    manager.close()


def test_offline_uncatalogued_provider_is_used(paths, tmp_path):
    manager = _dependency_manager(paths, tmp_path)
    manager.catalog = []
    pack = manager.packs.create("Offline")
    plan = manager.dependency_plan(pack.id, "com.example.consumer", "1.0.0")
    assert not plan.missing
    manager.apply_dependency_plan(pack.id, plan)
    assert manager.packs.get(pack.id).find_mod("com.example.api").enabled
    manager.close()

def _dependency_dll(manager, tmp_path, guid, version, deps=(), conflicts=(), *, declared=None, extra=()):
    from plugin_metadata_fixture import managed_dll

    archive = _zip_with(tmp_path / f"{guid}-{version}.zip", {
        f"{guid}/{guid}.dll": managed_dll(((guid, guid, declared or version), *extra),
                                         dependencies=deps, incompatibilities=conflicts),
    })
    manager.library.ingest_mod_zip(guid, version, archive, version_raw=version, repo="", source_url=archive.name)


def test_pack_audit_respects_highest_minimum_and_deferred_version(manager, tmp_path):
    pack = manager.packs.create("Audit")
    for guid, minimum in (("first", "1.5.0"), ("second", "2.0.0")):
        _dependency_dll(manager, tmp_path, guid, "1.0.0", (("api", minimum), ("optional", 2)))
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
    for version in ("1.0.0", "1.5.0", "2.0.0"):
        _dependency_dll(manager, tmp_path, "api", version)
    manager.add_library_mod_to_pack(pack.id, "api", "1.0.0")
    manager.set_update_preference(pack.id, "api", "", True)
    plan = manager.imported_dependency_plan(pack.id)
    assert plan.cached == {"api": "2.0.0"}
    assert not plan.problems and not plan.missing
    assert plan.deferred == {"api": "Paused"}
    assert {r.owner for r in plan.reasons["api"]} == {"first", "second"}
    manager.review_dependencies(pack.id, plan, lambda p: False)
    assert manager.packs.get(pack.id).find_mod("api").version == "1.0.0"
    manager.review_dependencies(pack.id, plan, lambda p: True)
    pin = manager.packs.get(pack.id).find_mod("api")
    assert pin.version == "2.0.0" and pin.updates_paused
    assert not manager.imported_dependency_plan(pack.id)
    assert any(e.required_by for e in manager.pack_history(pack.id, guid="api"))


def test_progressive_review_downloads_only_after_consent(manager, tmp_path, monkeypatch):
    pack = manager.packs.create("Chain")
    _dependency_dll(manager, tmp_path, "consumer", "1.0.0", (("middle", 1),))
    for guid in ("middle", "bottom"):
        manager.catalog.append(CatalogEntry(name=guid, repo=f"https://github.com/example/{guid}", guids=[guid],
                                            primary_guid=guid, latest_raw="v1.0.0", latest_version="1.0.0",
                                            available=True))
    calls = []

    def fetch(guid, repo, version, raw, progress):
        assert calls[-1] == [guid]
        _dependency_dll(manager, tmp_path, guid, version, (("bottom", 1),) if guid == "middle" else ())
        return version, repo

    def review(plan):
        assert not manager.packs.get(pack.id).mods
        calls.append(list(plan.fetch))
        return True

    monkeypatch.setattr(manager, "_cache_release", fetch)
    manager.add_library_mod_to_pack(pack.id, "consumer", "1.0.0", resolve_dependencies=review)
    assert calls == [["middle"], ["bottom"], []]
    assert [e.guid for e in reversed(manager.pack_history(pack.id))] == ["bottom", "middle", "consumer"]


def test_declared_version_beats_cached_release_tag(manager, tmp_path):
    pack = manager.packs.create("Old")
    _dependency_dll(manager, tmp_path, "consumer", "1.0.0", (("api", "2.0.0"),))
    _dependency_dll(manager, tmp_path, "api", "3.0.0", declared="1.0.0")
    manager.catalog.append(CatalogEntry(name="api", repo="https://github.com/example/api", guids=["api"],
                                        primary_guid="api", latest_raw="v3.0.0", latest_version="3.0.0", available=True))
    plan = manager.dependency_plan(pack.id, "consumer", "1.0.0")
    assert plan.problems and not plan.fetch and not plan.cached


def test_newly_enabled_bundle_conflicts_and_reverse_incompatibility(manager, tmp_path):
    pack = manager.packs.create("Conflict")
    _dependency_dll(manager, tmp_path, "consumer", "1.0.0", (("api", 1),))
    _dependency_dll(manager, tmp_path, "api", "1.0.0", extra=(("duplicate", "Extra", "1.0.0"),))
    _dependency_dll(manager, tmp_path, "duplicate", "1.0.0", conflicts=("consumer",))
    for guid in ("duplicate", "api"):
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
    manager.set_mod_enabled(pack.id, "api", False)
    plan = manager.dependency_plan(pack.id, "consumer", "1.0.0")
    assert any("incompatible" in line for line in plan.problems)
    assert any("duplicate" in line and "api" in line and "enable" in line.lower() for line in plan.problems)


def test_cycle_in_cached_dependencies_is_reported(manager, tmp_path):
    pack = manager.packs.create("Cycle")
    for guid, target in (("first", "second"), ("second", "first")):
        _dependency_dll(manager, tmp_path, guid, "1.0.0", ((target, 1),))
    plan = manager.dependency_plan(pack.id, "first", "1.0.0")
    assert any("Circular" in line for line in plan.problems)

def test_drop_unlisted_dll_then_replace_from_disk(window, tmp_path, monkeypatch):
    import time
    from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
    from PySide6.QtGui import QDropEvent
    from PySide6.QtWidgets import QMessageBox
    from plugin_metadata_fixture import managed_dll

    app, win = window
    manager = win.manager
    pack_id = win.current_pack_id()
    reviews, errors = [], []
    monkeypatch.setattr(win, "_offer_catalog_association", lambda *args, **kwargs: None)
    monkeypatch.setattr(win, "_ask_dependencies", lambda plan, *args: reviews.append(plan.cached) or True)
    monkeypatch.setattr(QMessageBox, "critical", lambda parent, title, text: errors.append(text))
    path = tmp_path / "Local.dll"
    for version, dep in (("1.0.0", "first.api"), ("2.0.0", "second.api")):
        _dependency_dll(manager, tmp_path, dep, "1.0.0")
        path.write_bytes(managed_dll((("example.local", "Local", version),), dependencies=((dep, 1),)))
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(path))])
        event = QDropEvent(QPointF(), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier)
        win.dropEvent(event)
        assert event.isAccepted()
        deadline = time.monotonic() + 8
        while win._busy and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.005)
        assert not errors and not win._busy
        assert reviews[-1] == {dep: "1.0.0"}
        pack = manager.packs.get(pack_id)
        assert pack.find_mod(dep).enabled and pack.find_mod("example.local").version == version
        assert not manager.imported_dependency_plan(pack_id)
    assert len(reviews) == 2


def test_bulk_update_reviews_replacements_together(manager, tmp_path, monkeypatch):
    pack = manager.packs.create("Bulk")
    _dependency_dll(manager, tmp_path, "shared", "1.0.0")
    for guid in ("a", "b"):
        manager.catalog.append(CatalogEntry(name=guid, repo=f"https://github.com/example/{guid}", guids=[guid],
                                            primary_guid=guid, latest_raw="v2.0.0", latest_version="2.0.0",
                                            available=True))
        _dependency_dll(manager, tmp_path, guid, "1.0.0")
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
        _dependency_dll(manager, tmp_path, guid, "2.0.0", (("shared", 1),))
    monkeypatch.setattr(manager, "_cache_release", lambda guid, repo, version, raw, progress: (version, repo))
    reviews = []
    updated, failed = manager.update_mods(pack.id, ["a", "b"], resolve_dependencies=lambda p: reviews.append(p) or True)
    assert not failed and len(updated) == 2 and len(reviews) == 1
    assert {r.owner for r in reviews[0].reasons["shared"]} == {"a", "b"}
    assert manager.packs.get(pack.id).find_mod("shared").enabled

def test_failed_root_restores_dependency_files_manifest_and_history(manager, tmp_path, monkeypatch):
    pack = manager.packs.create("Atomic")
    _dependency_dll(manager, tmp_path, "consumer", "1.0.0", (("api", "2.0.0"),))
    _dependency_dll(manager, tmp_path, "api", "1.0.0")
    _dependency_dll(manager, tmp_path, "api", "2.0.0")
    manager.add_library_mod_to_pack(pack.id, "api", "1.0.0")
    original = manager.packs.manifest_path(pack.id).read_bytes()
    dll = manager.packs.plugins_dir(pack.id) / "api" / "api.dll"
    old = dll.read_bytes()
    events = manager.pack_history(pack.id)
    real_replace = Path.replace

    def fail_root(source, target):
        if target == manager.packs.plugins_dir(pack.id) / "consumer":
            assert dll.read_bytes() != old
            raise OSError("simulated install failure")
        return real_replace(source, target)

    monkeypatch.setattr(Path, "replace", fail_root)
    with pytest.raises(OSError, match="simulated install failure"):
        manager.add_library_mod_to_pack(pack.id, "consumer", "1.0.0", resolve_dependencies=lambda plan: True)
    assert dll.read_bytes() == old
    assert manager.packs.manifest_path(pack.id).read_bytes() == original
    assert manager.pack_history(pack.id) == events
    assert not manager.bulk_recovery_path(pack.id)

def test_replacement_dropping_bundled_plugin_warns_existing_consumer(manager, tmp_path):
    pack = manager.packs.create("Existing")
    _dependency_dll(manager, tmp_path, "provider", "1.0.0", extra=(("bundled", "Extra", "1.0.0"),))
    _dependency_dll(manager, tmp_path, "provider", "2.0.0")
    _dependency_dll(manager, tmp_path, "consumer", "1.0.0", (("bundled", 1),))
    for guid in ("provider", "consumer"):
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
    plan = manager.dependency_plan(pack.id, "provider", "2.0.0")
    assert any("consumer" in line and "bundled" in line for line in plan.problems)

def test_duplicate_names_packages_and_how_to_keep_bundle(manager, tmp_path):
    pack = manager.packs.create("Dupe")
    _dependency_dll(manager, tmp_path, "api", "1.0.0")
    _dependency_dll(manager, tmp_path, "crew", "2.0.0", extra=(("api", "Friendly API", "1.0.0"),))
    for guid in ("api", "crew"):
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0" if guid == "api" else "2.0.0")
    plan = manager.imported_dependency_plan(pack.id)
    report = " ".join(plan.problems)
    assert all(word in report for word in ("api", "crew", "1.0.0", "Pack", "standalone", "uncheck"))
    manager.set_mod_enabled(pack.id, "api", False)
    assert not manager.imported_dependency_plan(pack.id)


def test_difficulty_uses_the_actual_dll_declarations(manager, tmp_path):
    pack = manager.packs.create("Difficulty")
    guid = "com.nandbrew.sailwinddifficulty"
    _dependency_dll(manager, tmp_path, guid, "1.1.2")
    manager.add_library_mod_to_pack(pack.id, guid, "1.1.2")
    assert not manager.imported_dependency_plan(pack.id)
    _dependency_dll(manager, tmp_path, guid, "1.1.3", (("custom.helper", 1),))
    manager.add_library_mod_to_pack(pack.id, guid, "1.1.3")
    assert manager.imported_dependency_plan(pack.id).missing == ["custom.helper"]

def test_incoming_bundle_conflict_does_not_suggest_an_uninstalled_row(manager, tmp_path):
    pack = manager.packs.create("Incoming")
    _dependency_dll(manager, tmp_path, "api", "1.0.0")
    _dependency_dll(manager, tmp_path, "crew", "2.0.0", extra=(("api", "Friendly API", "1.0.0"),))
    _dependency_dll(manager, tmp_path, "consumer", "1.0.0", (("crew", 1),))
    for guid in ("api", "consumer"):
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
    plan = manager.imported_dependency_plan(pack.id)
    assert any("proposed" in line.lower() and "crew" in line for line in plan.problems)
    assert not manager.packs.get(pack.id).find_mod("crew")

def test_bundle_visibility_and_ownership(window, tmp_path):
    from PySide6.QtWidgets import QPushButton
    from sailwind_mod_sync.ui.catalog_view import STATUS_COLUMN, ACTIONS_COLUMN

    app, win = window
    manager = win.manager
    pid = win.current_pack_id()
    manager.catalog = [CatalogEntry(name="Black Box", repo="https://github.com/example/api", guids=["api"],
                                    primary_guid="api", available=True, latest_raw="2.0.0", latest_version="2.0.0")]
    _dependency_dll(manager, tmp_path, "crew", "1.0.0", extra=(("api", "Black Box", "0.1.0"),))
    manager.add_library_mod_to_pack(pid, "crew", "1.0.0")
    win._reload_views()
    info = manager.local_mod_details("crew", "1.0.0")
    assert info.included_plugins == ["Black Box 0.1.0"]
    inventory = manager.plugin_inventory(manager.packs.get(pid))
    win._pack_plugins_read(pid, inventory)
    view, catalog = win.pack_view, win.catalog_view
    assert "Included with crew" in catalog.table.item(0, STATUS_COLUMN).text()
    button = catalog.table.cellWidget(0, ACTIONS_COLUMN).findChild(QPushButton)
    assert button.text() == "View"
    button.click()
    assert win.tabs.currentWidget() == view
    assert view.table.rowCount() == 1
    assert any("Black Box" in b.text() and b.isVisibleTo(view) for b in view.findChildren(QPushButton))
    win._pack_plugins_read(pid, (win._plugin_generation - 1, None))
    view.set_bundles({})
    assert view.table.cellWidget(0, 1) is None
    _dependency_dll(manager, tmp_path, "alpha", "1.0.0")
    manager.add_library_mod_to_pack(pid, "alpha", "1.0.0")
    win._reload_views()
    win._pack_plugins_read(pid, manager.plugin_inventory(manager.packs.get(pid)))
    view.table.sortItems(1)
    view._filter.setText("black box")
    assert not view.table.isRowHidden(view._row_for_guid("crew"))
    assert view.table.isRowHidden(view._row_for_guid("alpha"))
    catalog.hide_in_pack.setChecked(True)
    assert catalog.table.rowCount() == 0
    manager.set_mod_enabled(pid, "crew", False)
    win._reload_views()
    win._pack_plugins_read(pid, manager.plugin_inventory(manager.packs.get(pid)))
    assert "disabled" in catalog.table.item(0, STATUS_COLUMN).text().lower()
    assert not manager.packs.get(pid).find_mod("api")


def test_removing_redundant_provider_keeps_consumers(manager, tmp_path):
    pack = manager.packs.create("Two providers")
    _dependency_dll(manager, tmp_path, "api", "1.0.0")
    _dependency_dll(manager, tmp_path, "crew", "1.0.0", extra=(("api", "Black Box", "1.0.0"),))
    _dependency_dll(manager, tmp_path, "consumer", "1.0.0", (("api", 1),))
    for guid in ("api", "consumer", "crew"):
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
    assert not manager.dependents(pack.id, "crew")
    assert not manager.dependents(pack.id, "api")
    manager.set_mod_enabled(pack.id, "api", False)
    assert manager.plugin_owners(pack.id)["api"] == "crew"
    assert manager.dependents(pack.id, "crew", enabled_only=True) == ["consumer"]


def test_catalog_alias_is_the_parent_plugin(manager, tmp_path):
    pack = manager.packs.create("Aliases")
    from plugin_metadata_fixture import managed_dll
    manager.catalog = [CatalogEntry(name="Fishing", primary_guid="old", guids=["old", "new"], repo="",
                                    latest_raw="2.0.0", latest_version="2.0.0", available=True)]
    for version, extra in (("1.0.0", ()), ("2.0.0", (("helper", "Helper", "2.0.0"),))):
        archive = _zip_with(tmp_path / f"old-{version}.zip", {
            "Fishing/main.dll": managed_dll((("new", "new", version), *extra)),
        })
        manager.library.ingest_mod_zip("old", version, archive, version_raw=version, repo="", source_url=archive.name)
        manager.add_library_mod_to_pack(pack.id, "old", version)
        inventory = manager.plugin_inventory(manager.packs.get(pack.id))
        assert "new" in inventory.providers()
        if not extra:
            _dependency_dll(manager, tmp_path, "new", "1.0.0", declared="1.0.0")
            manager.add_library_mod_to_pack(pack.id, "new", "1.0.0")
            plan = manager.imported_dependency_plan(pack.id)
            assert not plan.disable and plan.problems
            assert "standalone" not in " ".join(plan.problems)
        assert [p.guid for p in inventory.children().get("old", [])] == (["helper"] if extra else [])
        assert manager.local_mod_details("old", version).included_plugins == (["Helper 2.0.0"] if extra else [])


def test_bundle_collapse_and_details(window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog, QPushButton, QToolButton
    from sailwind_mod_sync.ui.mod_details_dialog import ModDetailsDialog

    app, win = window
    manager = win.manager
    pid = win.current_pack_id()
    _dependency_dll(manager, tmp_path, "crew", "1.0.0", extra=(("api", "Helper", "1.0.0"),))
    manager.add_library_mod_to_pack(pid, "crew", "1.0.0")
    win._reload_views()
    win._pack_plugins_read(pid, manager.plugin_inventory(manager.packs.get(pid)))
    view = win.pack_view
    panel = view.table.cellWidget(view._row_for_guid("crew"), 1)
    toggle = panel.findChild(QToolButton)
    child = panel.findChild(QPushButton)
    assert child.isHidden()
    view._filter.setText("Helper")
    assert child.isHidden()
    toggle.click()
    assert not child.isHidden()
    sizes = []
    monkeypatch.setattr(QDialog, "exec", lambda dialog: sizes.append(dialog.size()))
    child.click()
    assert sizes[0].width() >= 440 and sizes[0].height() >= 180
    toggle.click()
    assert child.isHidden()
    details = ModDetailsDialog(manager.local_mod_details("crew", "1.0.0"), win)
    expander = next(b for b in details.findChildren(QToolButton) if "Included plugins" in b.text())
    assert not expander.isChecked()
    expander.click()
    assert expander.isChecked()
    details.close()


def test_identical_bundled_copy_review(manager, tmp_path):
    from plugin_metadata_fixture import managed_dll

    pack = manager.packs.create("Identical")
    _dependency_dll(manager, tmp_path, "api", "1.0.0")
    manager.add_library_mod_to_pack(pack.id, "api", "1.0.0")
    archive = _zip_with(tmp_path / "crew.zip", {
        "crew/crew.dll": managed_dll((("crew", "Crew", "1.0.0"),)),
        "crew/api.dll": managed_dll((("api", "api", "1.0.0"),)),
    })
    manager.library.ingest_mod_zip("crew", "1.0.0", archive, version_raw="1.0.0", repo="", source_url=archive.name)
    plan = manager.dependency_plan(pack.id, "crew", "1.0.0")
    assert list(plan.disable) == ["api"] and not plan.problems
    manager.review_dependencies(pack.id, plan, lambda _: False)
    assert manager.packs.get(pack.id).find_mod("api").enabled
    manager.add_library_mod_to_pack(pack.id, "crew", "1.0.0")
    plan = manager.imported_dependency_plan(pack.id)
    live = manager.packs.plugins_dir(pack.id) / "crew" / "api.dll"
    data = live.read_bytes()
    live.write_bytes(data + b"changed after review")
    with pytest.raises(ValueError, match="changed since review"):
        manager.review_dependencies(pack.id, plan, lambda _: True)
    assert manager.packs.get(pack.id).find_mod("api").enabled
    live.write_bytes(data)
    manager.review_dependencies(pack.id, plan, lambda _: True)
    assert not manager.packs.get(pack.id).find_mod("api").enabled
    assert not manager.imported_dependency_plan(pack.id)


@pytest.mark.parametrize("operation", ["remove", "disable", "update"])
def test_bundle_replacement(manager, tmp_path, operation, monkeypatch):
    pack = manager.packs.create("Replace")
    _dependency_dll(manager, tmp_path, "crew", "1.0.0", extra=(("api", "API", "1.0.0"),))
    _dependency_dll(manager, tmp_path, "crew", "2.0.0")
    _dependency_dll(manager, tmp_path, "api", "1.0.0")
    _dependency_dll(manager, tmp_path, "consumer", "1.0.0", (("api", 1), ("optional", 2)))
    for guid in ("crew", "consumer"):
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
    if operation == "update":
        plan = manager.dependency_plan(pack.id, "crew", "2.0.0")
        assert plan.cached == {"api": "1.0.0"} and not plan.problems
        manager.add_library_mod_to_pack(pack.id, "crew", "2.0.0", resolve_dependencies=lambda _: True)
        assert not manager.imported_dependency_plan(pack.id)
        return
    plan = manager.departure_plan(pack.id, "crew")
    assert plan.cached == {"api": "1.0.0"}
    manifest = manager.packs.manifest_path(pack.id)
    original = manifest.read_bytes()
    if operation == "remove":
        change = manager._change_pack_mod

        def fail(*args, **kwargs):
            change(*args, **kwargs)
            if kwargs.get("remove"):
                raise OSError("failed removal")

        with monkeypatch.context() as m:
            m.setattr(manager, "_change_pack_mod", fail)
            with pytest.raises(OSError, match="failed removal"):
                manager.change_bundle(pack.id, plan, operation, lambda _: True)
        assert manifest.read_bytes() == original
        assert (manager.packs.plugins_dir(pack.id) / "crew" / "crew.dll").exists()
        assert not (manager.packs.plugins_dir(pack.id) / "api").exists()
    manager.change_bundle(pack.id, plan, operation, lambda _: True)
    updated = manager.packs.get(pack.id)
    crew = updated.find_mod("crew")
    assert (crew is None) if operation == "remove" else not crew.enabled
    assert updated.find_mod("api").enabled and updated.find_mod("consumer").enabled
    assert not manager.imported_dependency_plan(pack.id)


def test_bundle_reimport_rechecks_consumer(manager, tmp_path):
    from plugin_metadata_fixture import managed_dll

    pack = manager.packs.create("Reimport")
    _dependency_dll(manager, tmp_path, "crew", "1.0.0", extra=(("api", "API", "1.0.0"),))
    _dependency_dll(manager, tmp_path, "consumer", "1.0.0", (("api", 1),))
    for guid in ("crew", "consumer"):
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
    snapshot = manager.plugin_inventory(manager.packs.get(pack.id))
    dll = tmp_path / "crew.dll"
    dll.write_bytes(managed_dll((("crew", "Crew", "1.0.0"),)))
    manager.import_local_mod(dll, pack.id)
    assert manager.affected_consumers(snapshot, {"crew"}) == ["consumer"]


windows_only = pytest.mark.skipif(os.name != "nt", reason="Only Windows refuses to replace a file that is being read")


def _read_briefly(path):
    handle = path.open("rb")
    threading.Timer(0.2, handle.close).start()


def _pack_with_installed_mod(manager, tmp_path):
    pack = manager.packs.create("Reading")
    _dependency_dll(manager, tmp_path, "crew", "1.0.0")
    manager.add_library_mod_to_pack(pack.id, "crew", "1.0.0")
    dll = next(manager.packs.plugins_dir(pack.id).rglob("crew.dll"))
    return pack.id, manager.packs.manifest_path(pack.id), dll


@windows_only
@pytest.mark.parametrize("held", ["manifest", "plugin"])
def test_mod_change_waits_for_a_file_being_read(manager, tmp_path, held):
    pack_id, manifest, dll = _pack_with_installed_mod(manager, tmp_path)
    _read_briefly(manifest if held == "manifest" else dll)
    with manager.packs.changes(pack_id):
        manager._set_bulk_mod_enabled(pack_id, "crew", False)
    assert not manager.packs.get(pack_id).find_mod("crew").enabled
    assert not dll.exists()


@windows_only
@pytest.mark.parametrize("held", ["manifest", "plugin"])
@pytest.mark.parametrize("enabled", [False, True])
def test_undoing_a_mod_change_waits_for_a_file_being_read(manager, tmp_path, enabled, held):
    pack_id, manifest, dll = _pack_with_installed_mod(manager, tmp_path)
    if enabled:
        with manager.packs.changes(pack_id):
            manager._set_bulk_mod_enabled(pack_id, "crew", False)
    before = manifest.read_bytes()
    with pytest.raises(ValueError, match="later step"):
        with manager.packs.changes(pack_id):
            manager._set_bulk_mod_enabled(pack_id, "crew", enabled)
            moved = dll if enabled else next(manager.packs.pack_dir(pack_id).glob(".bulk-*/backup/crew/crew.dll"))
            _read_briefly(manifest if held == "manifest" else moved)
            raise ValueError("later step")
    assert manifest.read_bytes() == before
    assert dll.is_file() != enabled
    assert manager.bulk_recovery_path(pack_id) is None


@windows_only
def test_removing_a_mod_waits_for_a_file_being_read(manager, tmp_path):
    pack_id, _manifest, dll = _pack_with_installed_mod(manager, tmp_path)
    _read_briefly(dll)
    manager.packs.remove_mod(pack_id, "crew")
    assert manager.packs.get(pack_id).find_mod("crew") is None
    assert not dll.parent.exists()


@pytest.mark.parametrize("answer", [None, True])
def test_bundle_disable_prompt(window, tmp_path, monkeypatch, pump_until, answer):
    app, win = window
    manager = win.manager
    pid = win.current_pack_id()
    _dependency_dll(manager, tmp_path, "crew", "1.0.0", extra=(("api", "API", "1.0.0"),))
    _dependency_dll(manager, tmp_path, "consumer", "1.0.0", (("api", 1),))
    _dependency_dll(manager, tmp_path, "api", "1.0.0")
    for guid in ("crew", "consumer", "api"):
        manager.add_library_mod_to_pack(pid, guid, "1.0.0")
    manager.set_mod_enabled(pid, "api", False)
    win._reload_views()
    seen = []
    monkeypatch.setattr(win, "_ask_dependencies", lambda plan, title: seen.append(plan.enable) or answer)
    monkeypatch.setattr(win, "_ask_dependents", lambda *args: seen.append("unexpected"))
    win._toggle_mod("crew", False)
    assert pump_until(app, lambda: not win._busy, timeout=10)
    assert seen == [["api"]]
    pack = manager.packs.get(pid)
    assert pack.find_mod("consumer").enabled
    assert pack.find_mod("api").enabled == bool(answer)
    assert pack.find_mod("crew").enabled != bool(answer)


def test_enable_all_disabling_standalone_duplicate_succeeds(window, tmp_path, monkeypatch, pump_until):
    from PySide6.QtWidgets import QMessageBox

    app, win = window
    manager = win.manager
    pid = win.current_pack_id()
    _dependency_dll(manager, tmp_path, "api", "1.0.0")
    _dependency_dll(manager, tmp_path, "crew", "1.0.0", extra=(("api", "API", "2.0.0"),))
    for guid in ("api", "crew"):
        manager.add_library_mod_to_pack(pid, guid, "1.0.0")
        manager.set_mod_enabled(pid, guid, False)
    win._reload_views()
    warnings = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: warnings.append(box.text()) or QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(win, "_ask_dependencies", lambda plan, title, imported=False: True)
    win._set_all_mods_enabled(True)
    assert pump_until(app, lambda: not win._busy, timeout=10)
    assert not warnings
    pack = manager.packs.get(pid)
    assert pack.find_mod("crew").enabled
    assert not pack.find_mod("api").enabled


def test_bulk_finished_handles_cancelled_result(window):
    _app, win = window
    win._busy = True
    win._bulk_pack_id = win.current_pack_id()
    win._bulk_guid = None
    win._bulk_finished(None)
    assert not win._busy


def test_bundle_version_choice(manager, tmp_path):
    pack = manager.packs.create("Newer")
    _dependency_dll(manager, tmp_path, "api", "1.0.0")
    _dependency_dll(manager, tmp_path, "crew", "1.0.0", extra=(("api", "API", "2.0.0"),))
    _dependency_dll(manager, tmp_path, "consumer", "1.0.0", (("api", "3.0.0"),))
    for guid in ("crew", "api"):
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
    assert "api" in manager.imported_dependency_plan(pack.id).disable
    manager.add_library_mod_to_pack(pack.id, "consumer", "1.0.0")
    plan = manager.imported_dependency_plan(pack.id)
    assert not plan.disable and plan.problems


def test_catalog_bundle_uses_repository_identity_or_asks(manager, tmp_path, monkeypatch):
    from plugin_metadata_fixture import managed_dll
    from sailwind_mod_sync.catalog.custom import load_custom_catalog
    from sailwind_mod_sync.models import ReleaseAsset, RemoteRelease
    from sailwind_mod_sync.manager import ChangeCancelled

    repo = "https://github.com/TheOriginOfAllEvil/The-Gaff-Pack"
    folder = "Crystal Isles Sail Pack"
    jackyard = "com.TheOriginOfAllEvil.S_Jackyard1"
    topsail = "com.TheOriginOfAllEvil.S_Topsail1"
    archive = _zip_with(tmp_path / "Crystal.Isles.Sail.Pack.v0.5.0.zip", {
        f"{folder}/S_Jackyard1_Patcher.dll": managed_dll(((jackyard, "Jackyard Loader", "1.1.0"),)),
        f"{folder}/S_Topsail1_Patcher.dll": managed_dll(((topsail, "Topsail Loader", "1.1.0"),)),
    })
    release = RemoteRelease(tag="0.5.0", name="0.5.0", assets=[ReleaseAsset(archive.name, "https://example/mod.zip")])
    monkeypatch.setattr("sailwind_mod_sync.manager.fetch_release", lambda *args, **kw: release)
    monkeypatch.setattr("sailwind_mod_sync.manager.download_release_asset",
                        lambda http, asset, dest, **kw: dest.write_bytes(archive.read_bytes()))
    entry = CatalogEntry(name="The Gaff Pack", repo=repo, primary_guid=topsail.lower(), guids=[topsail.lower()],
                         latest_raw="0.5.0", latest_version="0.5.0", available=True, plugin_folders=[folder])
    manager.catalog = [entry]
    assert manager.add_catalog_repo(repo) == [entry]
    assert not load_custom_catalog(manager.paths)

    fork = "https://github.com/example/The-Gaff-Pack"
    with pytest.raises(ChangeCancelled):
        manager.add_catalog_repo(fork, resolve_ambiguous_plugin=lambda *_: None)
    assert not load_custom_catalog(manager.paths)
    added = manager.add_catalog_repo(fork, resolve_ambiguous_plugin=lambda name, candidates: jackyard)
    assert len(added) == 1 and added[0].primary_guid == jackyard
    assert added[0].repo == fork and added[0].plugin_folders == [folder]
    again = manager.add_catalog_repo(fork, resolve_ambiguous_plugin=lambda *_: topsail)
    assert [e.primary_guid for e in again] == [jackyard]
    assert [e.primary_guid for e in load_custom_catalog(manager.paths)] == [jackyard]



def test_catalog_reveals_bundle_pinned_by_companion(window, tmp_path, monkeypatch):
    from sailwind_mod_sync.ui.catalog_view import STATUS_COLUMN

    app, win = window
    manager = win.manager
    pid = win.current_pack_id()
    repo = "https://github.com/example/sail-pack"
    entry = CatalogEntry(name="Sail Pack", repo=repo, primary_guid="topsail", guids=["topsail"],
                         latest_raw="0.5.0", latest_version="0.5.0", available=True, plugin_folders=["jackyard"])
    manager.catalog = [entry]
    _dependency_dll(manager, tmp_path, "jackyard", "1.1.0", extra=(("topsail", "Topsail", "1.1.0"),))
    manager.add_library_mod_to_pack(pid, "jackyard", "1.1.0", repo=repo)
    win._reload_views()
    catalog = win.catalog_view
    monkeypatch.setattr(win, "_choose_mod_version", lambda *a, **kw: pytest.fail("second installation offered"))
    win._install_from_catalog(entry.primary_guid, repo)
    assert win.tabs.currentWidget() == win.pack_view
    catalog.hide_in_pack.setChecked(True)
    catalog._filter.setText("other mod")
    win._catalog_repo_added([entry])
    assert "already" in win.statusBar().currentMessage().lower()
    win._pack_plugins_read(pid, manager.plugin_inventory(manager.packs.get(pid)))
    assert catalog.selected_mod() == ("Sail Pack", repo)
    assert catalog.table.item(0, STATUS_COLUMN).text() == "In pack"
    assert not any("standalone" in action.text() for action in catalog._menu_for_entry(entry).actions())
    assert not manager.packs.get(pid).find_mod("topsail")


def test_plugin_cache_persists_across_managers_and_invalidates_on_change(manager, tmp_path, monkeypatch):
    import sailwind_mod_sync.manager as manager_module
    from sailwind_mod_sync.manager import Manager

    pack = manager.packs.create("Cached")
    _dependency_dll(manager, tmp_path, "consumer", "1.0.0", (("api", "2.0.0"),))
    manager.add_library_mod_to_pack(pack.id, "consumer", "1.0.0")
    inv1 = manager.plugin_inventory(manager.packs.get(pack.id))
    assert manager.paths.plugin_cache_file.is_file()
    expected = inv1.plugins["consumer"]
    assert expected and expected[0].dependencies

    reloaded = Manager(paths=manager.paths, config=manager.config, http=manager.http)
    calls = []
    real_scan_folder = manager_module.scan_folder

    def counted_scan_folder(folder, *args):
        calls.append(folder)
        return real_scan_folder(folder, *args)

    monkeypatch.setattr(manager_module, "scan_folder", counted_scan_folder)
    inv2 = reloaded.plugin_inventory(reloaded.packs.get(pack.id))
    assert not calls
    assert inv2.plugins["consumer"] == expected
    assert inv2.plugins["consumer"][0].dll == expected[0].dll

    # Corrupt cache file is ignored cleanly and rebuilt.
    manager.paths.plugin_cache_file.write_text("{not valid json", encoding="utf-8")
    rebuilt = Manager(paths=manager.paths, config=manager.config, http=manager.http)
    inv3 = rebuilt.plugin_inventory(rebuilt.packs.get(pack.id))
    assert calls
    assert inv3.plugins["consumer"] == expected

    # Replacing a DLL in place invalidates the cached entry even if metadata.json is untouched.
    import os
    calls.clear()
    extracted = rebuilt.library.mod_extracted("consumer", "1.0.0")
    dll = next(extracted.rglob("*.dll"))
    stat = dll.stat()
    os.utime(dll, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    rebuilt._plugin_cache.clear()
    rebuilt.plugin_inventory(rebuilt.packs.get(pack.id))
    assert calls == [extracted]


def _staged_updates(manager, tmp_path, monkeypatch, *guids, deps=None):
    """A pack with each mod at 1.0.0, whose 2.0.0 is already downloaded. ``deps`` are those of 2.0.0."""
    pack = manager.packs.create("Updates")
    for guid in guids:
        manager.catalog.append(CatalogEntry(name=guid, repo=f"https://github.com/example/{guid}", guids=[guid],
                                            primary_guid=guid, latest_raw="v2.0.0", latest_version="2.0.0",
                                            available=True))
        _dependency_dll(manager, tmp_path, guid, "1.0.0")
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
        _dependency_dll(manager, tmp_path, guid, "2.0.0", (deps or {}).get(guid, ()))
    monkeypatch.setattr(manager, "_cache_release", lambda guid, repo, version, raw, progress: (version, repo))
    return pack


def _fail_install(manager, monkeypatch, broken):
    real_add = manager.add_library_mod_to_pack

    def add(pack_id, guid, key, **kwargs):
        if guid == broken:
            raise OSError("disk full")
        return real_add(pack_id, guid, key, **kwargs)

    monkeypatch.setattr(manager, "add_library_mod_to_pack", add)


def _versions(manager, pack):
    return {pin.guid: pin.version for pin in manager.packs.get(pack.id).mods}


def test_update_all_keeps_other_updates_when_one_fails(manager, tmp_path, monkeypatch):
    pack = _staged_updates(manager, tmp_path, monkeypatch, "alpha", "beta", "gamma")
    _fail_install(manager, monkeypatch, "beta")
    updated, failed = manager.update_mods(pack.id, ["alpha", "beta", "gamma"], resolve_dependencies=lambda _p: True)
    assert [pin.guid for pin in updated] == ["alpha", "gamma"]
    assert failed == ["beta: disk full"]
    assert _versions(manager, pack) == {"alpha": "2.0.0", "beta": "1.0.0", "gamma": "2.0.0"}
    changed = [e.guid for e in manager.pack_history(pack.id) if e.to_version == "2.0.0"]
    assert sorted(changed) == ["alpha", "gamma"]


def test_update_all_holds_back_mods_needing_a_failed_update(manager, tmp_path, monkeypatch):
    pack = _staged_updates(manager, tmp_path, monkeypatch, "api", "consumer", "other",
                           deps={"consumer": (("api", "2.0.0"),)})
    _fail_install(manager, monkeypatch, "api")
    updated, failed = manager.update_mods(
        pack.id, ["api", "consumer", "other"], resolve_dependencies=lambda _p: pytest.fail("Nothing to ask"),
    )
    assert [pin.guid for pin in updated] == ["other"]
    assert failed == ["api: disk full", "consumer: needs an update of api that wasn't installed"]
    assert _versions(manager, pack) == {"api": "1.0.0", "consumer": "1.0.0", "other": "2.0.0"}


def test_update_all_asks_once_and_undoes_dependencies_of_a_failed_update(manager, tmp_path, monkeypatch):
    pack = _staged_updates(manager, tmp_path, monkeypatch, "alpha", "beta",
                           deps={"alpha": (("lib", "1.0.0"),), "beta": (("extra", "1.0.0"),)})
    for guid in ("lib", "extra"):
        _dependency_dll(manager, tmp_path, guid, "1.0.0")
    _fail_install(manager, monkeypatch, "beta")
    asked = []
    updated, failed = manager.update_mods(
        pack.id, ["alpha", "beta"], resolve_dependencies=lambda p: asked.append(p) or True,
    )
    assert [pin.guid for pin in updated] == ["alpha"] and failed == ["beta: disk full"]
    assert len(asked) == 1
    assert _versions(manager, pack) == {"alpha": "2.0.0", "beta": "1.0.0", "lib": "1.0.0"}


def test_update_all_failed_dependency_only_stops_mods_needing_it(manager, tmp_path, monkeypatch):
    pack = _staged_updates(manager, tmp_path, monkeypatch, "alpha", "beta", deps={"beta": (("lib", "1.0.0"),)})
    _dependency_dll(manager, tmp_path, "lib", "1.0.0")
    _fail_install(manager, monkeypatch, "lib")
    updated, failed = manager.update_mods(pack.id, ["alpha", "beta"], resolve_dependencies=lambda _p: True)
    assert [pin.guid for pin in updated] == ["alpha"] and failed == ["beta: disk full"]
    assert _versions(manager, pack) == {"alpha": "2.0.0", "beta": "1.0.0"}


def test_update_all_does_not_repeat_file_questions(manager, tmp_path, monkeypatch):
    from sailwind_mod_sync.packs.plugin_files import FileConflict

    pack = _staged_updates(manager, tmp_path, monkeypatch, "alpha", "beta")
    real_add, conflict, asked, answers = manager.add_library_mod_to_pack, FileConflict("alpha", "a.json"), [], []

    def add(pack_id, guid, key, *, resolve_conflicts=None, **kwargs):
        if guid == "beta":
            raise OSError("disk full")
        answers.append(set(resolve_conflicts([conflict])))
        return real_add(pack_id, guid, key, **kwargs)

    monkeypatch.setattr(manager, "add_library_mod_to_pack", add)
    manager.update_mods(pack.id, ["alpha", "beta"], resolve_dependencies=lambda _p: True,
                        resolve_conflicts=lambda items: asked.append(items) or set(items))
    assert asked == [[conflict]] and answers == [{conflict}, {conflict}]


def test_unrelated_problems_do_not_block_dependency_fixes(manager, tmp_path):
    pack = manager.packs.create("Mixed")
    _dependency_dll(manager, tmp_path, "lib", "1.0.0")
    _dependency_dll(manager, tmp_path, "consumer", "1.0.0", (("lib", "1.0.0"),))
    _dependency_dll(manager, tmp_path, "one", "1.0.0", conflicts=("two",))
    _dependency_dll(manager, tmp_path, "two", "1.0.0")
    for guid in ("consumer", "one", "two"):
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
    saved = manager.packs.get(pack.id)
    saved.mods.append(PinnedMod("assets", "1.0.0", plugin_folders=["assets"]))
    manager.packs.save(saved)

    plan = manager.imported_dependency_plan(pack.id)
    assert plan.download == ["lib"] and not plan.problems
    assert any("incompatible" in note for note in plan.notes)
    assert any(note.startswith("assets ") for note in plan.notes)
    assert manager.review_dependencies(pack.id, plan, lambda _p: True)
    assert manager.packs.get(pack.id).find_mod("lib")
    left = manager.imported_dependency_plan(pack.id)
    assert left and not left.download


def test_fix_for_a_mod_with_a_problem_is_not_offered(manager, tmp_path):
    pack = manager.packs.create("Tangled")
    _dependency_dll(manager, tmp_path, "lib", "1.0.0")
    _dependency_dll(manager, tmp_path, "one", "1.0.0", (("lib", "1.0.0"),), ("two",))
    _dependency_dll(manager, tmp_path, "two", "1.0.0")
    for guid in ("one", "two"):
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
    assert manager.imported_dependency_plan(pack.id).problems


def test_update_all_failed_dependency_spares_updates_with_other_dependencies(manager, tmp_path, monkeypatch):
    pack = _staged_updates(manager, tmp_path, monkeypatch, "alpha", "beta",
                           deps={"alpha": (("liba", "1.0.0"),), "beta": (("libb", "1.0.0"),)})
    for guid in ("liba", "libb"):
        _dependency_dll(manager, tmp_path, guid, "1.0.0")
    _fail_install(manager, monkeypatch, "liba")
    updated, failed = manager.update_mods(pack.id, ["alpha", "beta"], resolve_dependencies=lambda _p: True)
    assert [pin.guid for pin in updated] == ["beta"] and failed == ["alpha: disk full"]
    assert _versions(manager, pack) == {"alpha": "1.0.0", "beta": "2.0.0", "libb": "1.0.0"}


def test_update_all_holds_back_mods_needing_a_failed_download(manager, tmp_path, monkeypatch):
    pack = _staged_updates(manager, tmp_path, monkeypatch, "api", "consumer", deps={"consumer": (("api", "2.0.0"),)})
    shutil.rmtree(manager.library.mod_dir("api", "2.0.0"))

    def fetch(guid, repo, version, raw, progress):
        if guid == "api":
            raise RuntimeError("404")
        return version, repo

    monkeypatch.setattr(manager, "_cache_release", fetch)
    updated, failed = manager.update_mods(pack.id, ["api", "consumer"], resolve_dependencies=lambda _p: False)
    assert updated == []
    assert failed == ["api: 404", "consumer: needs an update of api that wasn't installed"]
    assert _versions(manager, pack) == {"api": "1.0.0", "consumer": "1.0.0"}


def test_download_approval_is_not_reused_to_change_the_pack():
    from sailwind_mod_sync.packs.dependencies import DependencyPlan, Release

    inspect = DependencyPlan("P", cached={"a": "1"}, fetch={"b": Release("r", "1")})
    assert not DependencyPlan("P", cached={"a": "1"}).choices() <= inspect.choices()


def test_shared_dependency_is_fixed_when_another_mod_needs_an_impossible_version(manager, tmp_path):
    pack = manager.packs.create("Shared need")
    _dependency_dll(manager, tmp_path, "lib", "1.0.0")
    _dependency_dll(manager, tmp_path, "x", "1.0.0", (("lib", "1.0.0"),))
    _dependency_dll(manager, tmp_path, "w", "1.0.0", (("lib", "99.0.0"),))
    for guid in ("x", "w"):
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
    plan = manager.imported_dependency_plan(pack.id)
    assert plan.download == ["lib"] and not plan.problems and plan.notes


def test_fixes_that_conflict_do_not_block_a_third(manager, tmp_path):
    pack = manager.packs.create("Rival fixes")
    _dependency_dll(manager, tmp_path, "liba", "1.0.0", conflicts=("libb",))
    for guid in ("libb", "libc"):
        _dependency_dll(manager, tmp_path, guid, "1.0.0")
    for letter in "abc":
        _dependency_dll(manager, tmp_path, f"m{letter}", "1.0.0", ((f"lib{letter}", "1.0.0"),))
        manager.add_library_mod_to_pack(pack.id, f"m{letter}", "1.0.0")
    plan = manager.imported_dependency_plan(pack.id)
    assert "libc" in plan.download and not {"liba", "libb"} <= set(plan.download)
    assert not plan.problems and any("incompatible" in note for note in plan.notes)


@pytest.mark.parametrize("everything", [True, False])
def test_dependency_fix_leaves_a_mod_with_unmatched_folders_alone(manager, tmp_path, everything):
    pack = manager.packs.create("Custom")
    _dependency_dll(manager, tmp_path, "lib", "1.0.0")
    _dependency_dll(manager, tmp_path, "lib", "2.0.0")
    _dependency_dll(manager, tmp_path, "x", "1.0.0", (("lib", "2.0.0"),))
    pack.mods = [PinnedMod("lib", "1.0.0", plugin_folders=["Old"]), PinnedMod("x", "1.0.0", plugin_folders=["x"])]
    manager.packs.save(pack)
    custom = manager.packs.plugins_dir(pack.id) / "Old" / "custom.dll"
    custom.parent.mkdir(parents=True)
    custom.write_bytes(b"mine")
    plan = manager.imported_dependency_plan(pack.id, None if everything else ["x"])
    assert any("do not match" in problem for problem in plan.problems)
    with pytest.raises(ValueError):
        manager.apply_dependency_plan(pack.id, plan)
    assert custom.read_bytes() == b"mine"


def test_unmatched_folder_shared_with_another_mod_is_left_alone(manager, tmp_path):
    pack = manager.packs.create("Shared folder")
    for guid in ("X", "Y"):
        _dependency_dll(manager, tmp_path, guid, "1.0.0")
    pack.mods = [PinnedMod("X", "1.0.0", plugin_folders=["Old"]), PinnedMod("Y", "1.0.0", plugin_folders=["Y", "Old"])]
    manager.packs.save(pack)
    custom = manager.packs.plugins_dir(pack.id) / "Old" / "custom.dll"
    custom.parent.mkdir(parents=True)
    custom.write_bytes(b"mine")
    manager.resolve_pack_artifacts(pack.id)
    assert manager.unmatched_folders == ["X"]
    assert custom.read_bytes() == b"mine"
    assert (manager.packs.plugins_dir(pack.id) / "Y" / "Y.dll").exists()


@pytest.mark.parametrize("staged_api", [True, False])
def test_update_all_keeps_updates_the_installed_version_satisfies(manager, tmp_path, monkeypatch, staged_api):
    pack = _staged_updates(manager, tmp_path, monkeypatch, "api", "ca", "cb",
                           deps={"ca": (("api", "1.0.0"),), "cb": (("api", "2.0.0"),)})
    _fail_install(manager, monkeypatch, "api")
    updated, failed = manager.update_mods(
        pack.id, ["api", "ca", "cb"] if staged_api else ["ca", "cb"], resolve_dependencies=lambda _p: True,
    )
    assert [pin.guid for pin in updated] == ["ca"]
    assert failed[-1].startswith("cb: ")
    assert _versions(manager, pack) == {"api": "1.0.0", "ca": "2.0.0", "cb": "1.0.0"}


def test_disabled_dependency_with_an_absent_old_folder_can_be_enabled(manager, tmp_path):
    pack = manager.packs.create("Absent")
    _dependency_dll(manager, tmp_path, "lib", "1.0.0")
    _dependency_dll(manager, tmp_path, "x", "1.0.0", (("lib", "1.0.0"),))
    pack.mods = [PinnedMod("lib", "1.0.0", enabled=False, plugin_folders=["Old"])]
    manager.packs.save(pack)
    plan = manager.dependency_plan(pack.id, "x", "1.0.0")
    assert plan.enable == ["lib"] and not plan.problems


def test_standalone_copy_fix_survives_an_unrelated_problem(manager, tmp_path):
    pack = manager.packs.create("Bundle")
    _dependency_dll(manager, tmp_path, "s", "1.0.0")
    _dependency_dll(manager, tmp_path, "o", "1.0.0", extra=(("s", "s", "2.0.0"),))
    _dependency_dll(manager, tmp_path, "one", "1.0.0", conflicts=("two",))
    _dependency_dll(manager, tmp_path, "two", "1.0.0")
    for guid in ("s", "o", "one", "two"):
        manager.add_library_mod_to_pack(pack.id, guid, "1.0.0")
    plan = manager.imported_dependency_plan(pack.id, ["o", "one"])
    assert list(plan.disable) == ["s"] and plan.notes and not plan.problems


def test_disabled_mod_sharing_a_left_folder_is_still_removed(manager, tmp_path):
    pack = manager.packs.create("Shared and disabled")
    for guid in ("X", "Y"):
        _dependency_dll(manager, tmp_path, guid, "1.0.0")
    pack.mods = [PinnedMod("X", "1.0.0", plugin_folders=["Y"]),
                 PinnedMod("Y", "1.0.0", enabled=False, plugin_folders=["Y"])]
    manager.packs.save(pack)
    folder = manager.packs.plugins_dir(pack.id) / "Y"
    folder.mkdir(parents=True)
    shutil.copy2(manager.library.mod_extracted("Y", "1.0.0") / "Y" / "Y.dll", folder / "Y.dll")
    (folder / "custom.dll").write_bytes(b"mine")
    manager.resolve_pack_artifacts(pack.id)
    assert manager.unmatched_folders == ["X"]
    assert not (folder / "Y.dll").exists()
    assert (folder / "custom.dll").read_bytes() == b"mine"


def test_stale_ship_folder(manager, tmp_path):
    guid = "ShipShape"
    _dependency_dll(manager, tmp_path, guid, "1.5.0")
    pack = manager.packs.create("Old folder")
    pack.mods.append(PinnedMod(guid, "1.5.0", plugin_folders=["ShipShape_paintable"]))
    manager.packs.save(pack)
    assert manager.imported_dependency_plan(pack.id).notes
    manager.resolve_pack_artifacts(pack.id)
    assert manager.packs.get(pack.id).find_mod(guid).plugin_folders == [guid]
    assert (manager.packs.plugins_dir(pack.id) / guid / "ShipShape.dll").exists()
    assert not manager.imported_dependency_plan(pack.id)


def test_stale_ship_folder_ambiguous(manager, tmp_path):
    _dependency_dll(manager, tmp_path, "ShipShape", "1.5.0")
    pack = manager.packs.create("Wrong identity")
    pack.mods.append(PinnedMod("ShipShape", "1.5.0", plugin_folders=["Old"]))
    manager.packs.save(pack)
    old = manager.packs.plugins_dir(pack.id) / "Old"
    old.mkdir(parents=True, exist_ok=True)
    (old / "custom.dll").write_bytes(b"keep me")
    _dependency_dll(manager, tmp_path, "Good", "1.0.0")
    pack.mods.append(PinnedMod("Good", "1.0.0", plugin_folders=["Good"]))
    manager.packs.save(pack)
    manager.resolve_pack_artifacts(pack.id)
    assert manager.unmatched_folders == ["ShipShape"]
    assert (manager.packs.plugins_dir(pack.id) / "Good" / "Good.dll").exists()
    assert (old / "custom.dll").read_bytes() == b"keep me"
    assert manager.packs.get(pack.id).find_mod("ShipShape").plugin_folders == ["Old"]


def test_retry_locked_plugin(manager, tmp_path, monkeypatch):
    _dependency_dll(manager, tmp_path, "crew", "1.0.0")
    folder = manager.library.mod_extracted("crew", "1.0.0") / "crew"
    from plugin_metadata_fixture import managed_dll
    child = folder / "api.dll"
    child.write_bytes(managed_dll((("api", "API", "1.0.0"),)))
    original = Path.open

    def locked(path, *args, **kwargs):
        if path == child:
            raise PermissionError("busy")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "open", locked)
        assert len(manager._artifact_plugins("crew", "1.0.0")) == 1
        manager._save_plugin_cache()
    fresh = Manager(paths=manager.paths, config=manager.config, http=manager.http)
    for app in (fresh, manager):
        assert len(app._artifact_plugins("crew", "1.0.0")) == 2


def test_invalid_plugin_cache_bytes(manager):
    manager.paths.plugin_cache_file.write_bytes(b"\xff")
    assert manager._load_plugin_cache() == {}


def test_clear_plugin_cache(manager, tmp_path):
    _dependency_dll(manager, tmp_path, "crew", "1.0.0")
    manager._artifact_plugins("crew", "1.0.0")
    manager._save_plugin_cache()
    manager.clear_cache()
    manager.close()
    assert not manager.paths.plugin_cache_file.exists()


def test_pasted_repo_import(manager, tmp_path):
    pack = manager.packs.create("Unknown")
    _dependency_dll(manager, tmp_path, "local", "1.0.0", (("api", "1.0.0"),))
    manager.add_library_mod_to_pack(pack.id, "local", "1.0.0")
    guid = manager.associate_mod("local", "1.0.0", repo="https://github.com/example/local", pack_id=pack.id)
    assert manager.imported_dependency_plan(pack.id, [guid]).missing == ["api"]


@pytest.mark.parametrize("outcome", ["cancel", "fail", "first"])
def test_partial_local_import(window, monkeypatch, pump_until, outcome):
    from sailwind_mod_sync.manager import ChangeCancelled
    from PySide6.QtWidgets import QMessageBox
    app, win = window
    result = [ChangeCancelled("cancel") if outcome != "fail" else ValueError("broken")]
    if outcome != "first":
        result.insert(0, PinnedMod("local", "1.0.0"))
    monkeypatch.setattr(win.manager, "import_local_mod", MagicMock(side_effect=result))
    monkeypatch.setattr(QMessageBox, "critical", MagicMock())
    monkeypatch.setattr(QMessageBox, "warning", MagicMock())
    done = MagicMock()
    monkeypatch.setattr(win, "_local_mods_imported", done)
    win._import_files(win.current_pack_id(), [Path("one.dll"), Path("two.zip")])
    assert pump_until(app, lambda: not win._busy)
    if outcome == "first":
        assert not done.called
    else:
        assert [pin.guid for pin in done.call_args.args[0]] == ["local"]


def test_prompt_reuses_names(window, monkeypatch):
    from sailwind_mod_sync.packs.dependencies import DependencyPlan
    from sailwind_mod_sync.ui.dependency_dialog import dependency_lines
    _, win = window
    scan = MagicMock(wraps=win.manager.library.list_mods)
    monkeypatch.setattr(win.manager.library, "list_mods", scan)
    monkeypatch.setattr("sailwind_mod_sync.ui.main_window.ask_dependencies",
                        lambda plan, name, display, *args, **kw: dependency_lines(plan, display))
    assert len(win._ask_dependencies(DependencyPlan("a", enable=["b", "c"]))) == 2
    assert scan.call_count <= 1


@pytest.mark.parametrize("with_helper", [False, True])
def test_stale_ship_folder_assets_only(manager, tmp_path, with_helper):
    _dependency_dll(manager, tmp_path, "ShipShape", "1.5.0")
    assets = manager.library.mod_extracted("ShipShape", "1.5.0") / "Assets"
    assets.mkdir()
    if with_helper:
        from plugin_metadata_fixture import managed_dll
        (assets / "helper.dll").write_bytes(managed_dll(()))
    pack = manager.packs.create("Partial match")
    pack.mods.append(PinnedMod("ShipShape", "1.5.0", plugin_folders=["Old", "Assets"]))
    manager.packs.save(pack)
    assert manager.imported_dependency_plan(pack.id).notes
    manager.resolve_pack_artifacts(pack.id)
    assert manager.unmatched_folders == ["ShipShape"]
    assert not (manager.packs.plugins_dir(pack.id) / "Assets").exists()


def test_stale_ship_folder_order_and_rollback(manager, tmp_path):
    pack = manager.packs.create("Order")
    for guid in ("Zulu", "Alpha"):
        _dependency_dll(manager, tmp_path, guid, "1.0.0")
        pack.mods.append(PinnedMod(guid, "1.0.0", plugin_folders=["Old" + guid]))
    manager.packs.save(pack)
    plugins = manager.packs.plugins_dir(pack.id)
    pack = manager.packs.get(pack.id)
    occupied = plugins / "Alpha"
    occupied.mkdir(parents=True, exist_ok=True)
    (occupied / "mine.dll").write_bytes(b"mine")
    manager.resolve_pack_artifacts(pack.id)
    assert manager.unmatched_folders == ["Alpha"]
    assert (plugins / "Zulu" / "Zulu.dll").exists()
    assert manager.packs.get(pack.id).find_mod("Alpha").plugin_folders == ["OldAlpha"]
    assert (occupied / "mine.dll").read_bytes() == b"mine"
    (occupied / "mine.dll").unlink()
    occupied.rmdir()
    manager.resolve_pack_artifacts(pack.id)
    assert manager.unmatched_folders == []
    assert [pin.guid for pin in manager.packs.get(pack.id).mods] == ["Zulu", "Alpha"]
