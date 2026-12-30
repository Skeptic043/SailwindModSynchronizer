from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from sailwind_mod_sync.config import AppConfig
from sailwind_mod_sync.game.scan_plugins import AmbiguousPluginError, discover_local_file
from sailwind_mod_sync.http_util import HttpClient
from sailwind_mod_sync.manager import Manager
from sailwind_mod_sync.models import CatalogEntry, PinnedMod
from sailwind_mod_sync.paths import AppPaths


class _NoHttp(HttpClient):
    def __init__(self) -> None:
        self.token = ""
        self._owns_client = False
        self._client = None

    def close(self) -> None:
        return None


def _dll_bytes(guid: str = "com.nandbrew.savecleaner", version: str = "1.2.3") -> bytes:
    return b"MZ" + b"\0" * 32 + guid.encode("ascii") + b"\0" + version.encode("ascii") + b"\0" * 16


def test_discover_local_dll_reads_guid_and_version(tmp_path: Path) -> None:
    dll = tmp_path / "SaveCleaner.dll"
    dll.write_bytes(_dll_bytes())
    found = discover_local_file(dll)
    assert len(found) == 1
    assert found[0].guid == "com.nandbrew.savecleaner"
    assert found[0].version == "1.2.3"


def test_discover_local_zip(tmp_path: Path) -> None:
    archive = tmp_path / "CoolMod-0.4.0.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("CoolMod/CoolMod.dll", _dll_bytes("com.example.coolmod", "0.4.0"))
    found = discover_local_file(archive)
    assert found[0].guid == "com.example.coolmod"
    assert found[0].version == "0.4.0"


def test_discover_rejects_non_plugin(tmp_path: Path) -> None:
    txt = tmp_path / "notes.txt"
    txt.write_text("hello", encoding="utf-8")
    try:
        discover_local_file(txt)
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "Unsupported" in str(exc)


def test_manager_imports_dll_into_pack(paths: AppPaths, tmp_path: Path) -> None:
    dll = tmp_path / "SaveCleaner-1.1.1.dll"
    dll.write_bytes(_dll_bytes("com.nandbrew.savecleaner", "1.1.1"))
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")
    pinned = manager.import_local_mod(dll, pack.id)
    assert pinned.guid == "com.nandbrew.savecleaner"
    assert pinned.version == "1.1.1"
    assert manager.library.has_mod(pinned.guid, pinned.version)
    plugin = manager.packs.plugins_dir(pack.id) / "SaveCleaner" / "SaveCleaner-1.1.1.dll"
    assert plugin.exists() or (manager.packs.plugins_dir(pack.id) / "SaveCleaner-1.1.1" / "SaveCleaner-1.1.1.dll").exists()


def test_import_local_fills_missing_pin(paths: AppPaths, tmp_path: Path) -> None:
    dll = tmp_path / "Mystery.dll"
    dll.write_bytes(_dll_bytes("com.nandbrew.savecleaner", "1.1.1"))
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")
    manager.packs.upsert_mod(
        pack.id,
        PinnedMod(guid="local.discord.mystery", version="1.0.0", repo=""),
    )
    assert manager.missing_mods(manager.packs.get(pack.id))
    pinned = manager.import_local_mod(dll, pack.id, guid="local.discord.mystery")
    assert pinned.guid == "local.discord.mystery"
    assert pinned.version == "1.1.1"
    assert not manager.missing_mods(manager.packs.get(pack.id))
    manager.close()


def test_local_zip_keeps_prerelease_from_file_name(tmp_path: Path) -> None:
    archive = tmp_path / "BetterDrag-1.4.1-beta.11.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("BetterDrag/BetterDrag.dll", _dll_bytes("com.AugSphere.BetterDrag", "1.4.1"))
    found = discover_local_file(archive)
    assert found[0].version_raw == "1.4.1-beta.11"


def test_declared_plugin_keeps_prerelease_from_file_name(tmp_path: Path) -> None:
    from plugin_metadata_fixture import managed_dll

    # Real plugins declare their version in BepInPlugin metadata, which takes a different path.
    archive = tmp_path / "BetterDrag-1.4.1-beta.11.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("BetterDrag/BetterDrag.dll", managed_dll((("com.AugSphere.BetterDrag", "BetterDrag", "1.4.1.0"),)))
    found = discover_local_file(archive)
    assert (found[0].guid, found[0].version_raw) == ("com.AugSphere.BetterDrag", "1.4.1-beta.11")


def test_declared_plugin_keeps_its_version_when_the_file_name_differs(tmp_path: Path) -> None:
    from plugin_metadata_fixture import managed_dll

    archive = tmp_path / "BetterDrag-1.5.0-beta.1.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("BetterDrag/BetterDrag.dll", managed_dll((("com.AugSphere.BetterDrag", "BetterDrag", "1.4.1"),)))
    assert discover_local_file(archive)[0].version_raw == "1.4.1"


def test_local_zip_ignores_non_version_words_in_file_name(tmp_path: Path) -> None:
    archive = tmp_path / "CustomPaintings-0.1.0-thunderstore-20261106-164336521.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("CustomPaintings/CustomPaintings.dll", _dll_bytes("com.example.paintings", "0.1.0"))
    found = discover_local_file(archive)
    assert found[0].version == "0.1.0"


def test_import_summary_names_replaced_version() -> None:
    from sailwind_mod_sync.ui.main_window import _import_summary

    pinned = PinnedMod(guid="com.AugSphere.BetterDrag", version="1.4.1-beta11", version_raw="1.4.1-beta.11")
    assert _import_summary(pinned, None) == "Added com.AugSphere.BetterDrag 1.4.1-beta.11"
    assert _import_summary(pinned, "1.4.1-beta.11") == "Reinstalled com.AugSphere.BetterDrag 1.4.1-beta.11"
    assert _import_summary(pinned, "1.4.1-beta.10") == (
        "Replaced com.AugSphere.BetterDrag 1.4.1-beta.10 with 1.4.1-beta.11"
    )


def test_import_local_ambiguous_package_selects_primary_keeps_companions_and_tracks_guids(
    paths: AppPaths, tmp_path: Path
) -> None:
    import pytest
    from plugin_metadata_fixture import managed_dll
    from sailwind_mod_sync.manager import ChangeCancelled

    archive = tmp_path / "MysteryBundle.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("Bundle/Alpha.dll", managed_dll((("com.example.alpha", "Alpha", "1.0.0"),)))
        zf.writestr("Bundle/Beta.dll", managed_dll((("com.example.beta", "Beta", "2.0.0"),)))
        zf.writestr("Bundle/extra.txt", b"companion asset")

    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")

    # Cancelling the selection aborts without touching the pack.
    with pytest.raises(ChangeCancelled):
        manager.import_local_mod(archive, pack.id, resolve_ambiguous_plugin=lambda _name, _cands: None)
    assert manager.packs.get(pack.id).mods == []

    # Selecting Beta imports under Beta's GUID while keeping Alpha.dll and extra.txt.
    seen_candidates: list[str] = []

    def pick_beta(package_name: str, candidates) -> str:
        assert package_name == "MysteryBundle.zip"
        seen_candidates.extend(c.guid for c in candidates)
        return "com.example.beta"

    pinned = manager.import_local_mod(archive, pack.id, resolve_ambiguous_plugin=pick_beta)
    assert seen_candidates == ["com.example.alpha", "com.example.beta"]
    assert pinned.guid == "com.example.beta"
    assert pinned.version == "2.0.0"

    plugins_dir = manager.packs.plugins_dir(pack.id)
    assert (plugins_dir / "Bundle" / "Alpha.dll").is_file()
    assert (plugins_dir / "Bundle" / "Beta.dll").is_file()
    assert (plugins_dir / "Bundle" / "extra.txt").is_file()

    # Both primary and companion GUIDs are tracked as providers for dependency/conflict checks.
    providers = manager.plugin_inventory(manager.packs.get(pack.id)).providers()
    assert "com.example.beta" in providers
    assert "com.example.alpha" in providers
    assert providers["com.example.alpha"][0].pin_guid == "com.example.beta"
    assert providers["com.example.alpha"][0].version == "1.0.0"
    manager.close()


def test_import_local_age_of_exploration_conflicting_versions_keeps_archive_version_as_provider(
    paths: AppPaths, tmp_path: Path
) -> None:
    from plugin_metadata_fixture import managed_dll

    archive = tmp_path / "AgeOfExploration-0.3.1.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            "AgeOfExploration/AgeOfExploration.dll",
            managed_dll(
                (
                    ("com.example.aoe", "Age of Exploration", "0.2.1"),
                    ("com.example.aoe", "Age of Exploration", "0.3.0"),
                )
            ),
        )
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")
    pinned = manager.import_local_mod(archive, pack.id)
    assert pinned.guid == "com.example.aoe"
    assert pinned.version == "0.3.1"
    providers = manager.plugin_inventory(manager.packs.get(pack.id)).providers()
    assert {p.version for p in providers["com.example.aoe"]} == {"0.2.1", "0.3.0"}
    manager.close()


def test_primary_plugin_dialog_returns_selected_guid_or_none(tmp_path: Path) -> None:
    from PySide6.QtWidgets import QApplication

    from sailwind_mod_sync.game.scan_plugins import DiscoveredPlugin
    from sailwind_mod_sync.ui.primary_plugin_dialog import PrimaryPluginDialog

    QApplication.instance() or QApplication([])
    candidates = (
        DiscoveredPlugin("Alpha", "com.example.alpha", "1.0.0", "1.0.0", [tmp_path / "a.zip"]),
        DiscoveredPlugin("Beta", "com.example.beta", "2.0.0", "2.0.0", [tmp_path / "a.zip"]),
    )
    dialog = PrimaryPluginDialog("MysteryBundle.zip", candidates)
    assert dialog.selected_guid() == "com.example.alpha"
    dialog.list_widget.setCurrentRow(1)
    assert dialog.selected_guid() == "com.example.beta"
    dialog.close()


@pytest.mark.parametrize(
    "entries",
    [
        ("First.dll", "Second.dll"),
        ("FolderA/First.dll", "FolderB/Second.dll"),
    ],
)
def test_import_local_rejects_duplicate_guid_across_archive_units(
    paths: AppPaths, tmp_path: Path, entries: tuple[str, str]
) -> None:
    from sailwind_mod_sync.game.scan_plugins import AmbiguousPluginError
    from plugin_metadata_fixture import managed_dll

    archive = tmp_path / "DuplicateGuidBundle.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(entries[0], managed_dll((("com.example.dup", "Dup One", "1.0.0"),)))
        zf.writestr(entries[1], managed_dll((("com.example.dup", "Dup Two", "2.0.0"),)))

    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")
    resolver_called = False

    def should_not_prompt(_name: str, _candidates) -> str:
        nonlocal resolver_called
        resolver_called = True
        return "com.example.dup"

    with pytest.raises(AmbiguousPluginError, match=r"Duplicate plugin GUID com\.example\.dup"):
        manager.import_local_mod(archive, pack.id, resolve_ambiguous_plugin=should_not_prompt)
    assert not resolver_called
    assert manager.packs.get(pack.id).mods == []
    manager.close()


def test_import_local_bundle_splits_required_dependency_into_own_pin(
    paths: AppPaths, tmp_path: Path
) -> None:
    from plugin_metadata_fixture import managed_dll

    archive = tmp_path / "Puffin-Bundle-0.6.1.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            "BepInEx/plugins/Puffin/Puffin.dll",
            managed_dll(
                (("net.steampacket.puffin", "Puffin", "0.6.1"),),
                dependencies=(("net.steampacket.steamwind", 1),),
            ),
        )
        zf.writestr("BepInEx/plugins/Puffin/Puffin.bin", b"hull-data")
        zf.writestr(
            "BepInEx/plugins/Steamwind/Steamwind.dll",
            managed_dll((("net.steampacket.steamwind", "Steamwind", "0.6.0"),)),
        )

    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")

    pinned = manager.import_local_mod(archive, pack.id)
    assert pinned.guid == "net.steampacket.puffin"
    assert pinned.version == "0.6.1"
    assert pinned.plugin_folders == ["Puffin"]

    pins = {mod.guid: mod for mod in manager.packs.get(pack.id).mods}
    assert sorted(pins) == ["net.steampacket.puffin", "net.steampacket.steamwind"]
    assert pins["net.steampacket.steamwind"].version == "0.6.0"
    assert pins["net.steampacket.steamwind"].plugin_folders == ["Steamwind"]

    plugins_dir = manager.packs.plugins_dir(pack.id)
    assert (plugins_dir / "Puffin" / "Puffin.dll").is_file()
    assert (plugins_dir / "Puffin" / "Puffin.bin").is_file()
    assert (plugins_dir / "Steamwind" / "Steamwind.dll").is_file()
    manager.close()


def test_import_local_bundle_offers_optional_companion_and_respects_answer(
    paths: AppPaths, tmp_path: Path
) -> None:
    from plugin_metadata_fixture import managed_dll

    archive = tmp_path / "Ship-Bundle-1.0.0.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            "BepInEx/plugins/Ship/Ship.dll",
            managed_dll((("com.example.ship", "Ship", "1.0.0"),)),
        )
        zf.writestr(
            "BepInEx/plugins/Cutter/Cutter.dll",
            managed_dll((("com.example.cutter", "Cutter", "0.9.0"),)),
        )

    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    skip_pack = manager.packs.create("Skip")
    add_pack = manager.packs.create("Add")
    asked: list[str] = []

    manager.import_local_mod(
        archive, skip_pack.id,
        resolve_companions=lambda _pack, _guid, comp: asked.append(comp.guid) or False,
    )
    assert asked == ["com.example.cutter"]
    assert [mod.guid for mod in manager.packs.get(skip_pack.id).mods] == ["com.example.ship"]
    assert not (manager.packs.plugins_dir(skip_pack.id) / "Cutter").exists()

    manager.import_local_mod(
        archive, add_pack.id,
        resolve_companions=lambda _pack, _guid, _comp: True,
    )
    pins = {mod.guid: mod for mod in manager.packs.get(add_pack.id).mods}
    assert sorted(pins) == ["com.example.cutter", "com.example.ship"]
    assert pins["com.example.cutter"].version == "0.9.0"
    assert (manager.packs.plugins_dir(add_pack.id) / "Cutter" / "Cutter.dll").is_file()
    manager.close()


def test_import_local_bundle_keeps_newer_already_pinned_dependency(
    paths: AppPaths, tmp_path: Path
) -> None:
    from plugin_metadata_fixture import managed_dll

    newer_dep = tmp_path / "Steamwind-0.7.0.zip"
    with zipfile.ZipFile(newer_dep, "w") as zf:
        zf.writestr(
            "BepInEx/plugins/Steamwind/Steamwind.dll",
            managed_dll((("net.steampacket.steamwind", "Steamwind", "0.7.0"),)),
        )
    bundle = tmp_path / "Puffin-Bundle-0.6.1.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.writestr(
            "BepInEx/plugins/Puffin/Puffin.dll",
            managed_dll(
                (("net.steampacket.puffin", "Puffin", "0.6.1"),),
                dependencies=(("net.steampacket.steamwind", 1),),
            ),
        )
        zf.writestr(
            "BepInEx/plugins/Steamwind/Steamwind.dll",
            managed_dll((("net.steampacket.steamwind", "Steamwind", "0.6.0"),)),
        )

    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")
    manager.import_local_mod(newer_dep, pack.id)
    manager.import_local_mod(bundle, pack.id)

    pins = {mod.guid: mod for mod in manager.packs.get(pack.id).mods}
    assert pins["net.steampacket.puffin"].version == "0.6.1"
    assert pins["net.steampacket.puffin"].plugin_folders == ["Puffin"]
    assert pins["net.steampacket.steamwind"].version == "0.7.0"
    manager.close()


def _bundle(path: Path, mods, extra: dict[str, bytes] | None = None) -> Path:
    """Write a zip of ``(folder, guid, name, version, required GUIDs)`` plugin folders and ``extra`` files."""
    from plugin_metadata_fixture import managed_dll

    with zipfile.ZipFile(path, "w") as zf:
        for folder, guid, name, version, needs in mods:
            zf.writestr(
                f"BepInEx/plugins/{folder}/{folder}.dll",
                managed_dll(((guid, name, version),), dependencies=tuple((need, 1) for need in needs)),
            )
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return path


BETTER_SAILS = ("BetterSails", "com.example.bettersails", "Better Sails", "1.0.0", ())
SAILS = ("Sails", "com.example.sails", "Sails", "1.0.0", ())
PUFFIN = ("Puffin", "net.steampacket.puffin", "Puffin", "0.6.1", ("net.steampacket.steamwind",))
STEAMWIND = ("Steamwind", "net.steampacket.steamwind", "Steamwind", "0.6.0", ())


def test_import_local_bundle_prefers_the_longest_mod_name(paths: AppPaths, tmp_path: Path) -> None:
    archive = _bundle(tmp_path / "Better-Sails-Bundle-1.0.zip", [BETTER_SAILS, SAILS])
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")

    assert manager.import_local_mod(archive, pack.id).guid == "com.example.bettersails"
    manager.close()


def test_import_local_bundle_named_after_two_mods_asks(paths: AppPaths, tmp_path: Path) -> None:
    cutter = ("CutterBoat", "cutterboat", "Ship's Cutter", "0.1.0", ())
    archive = _bundle(tmp_path / "Sails-and-Ships-Cutter-1.0.zip", [SAILS, cutter])
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")

    with pytest.raises(AmbiguousPluginError):
        manager.import_local_mod(archive, pack.id)
    assert manager.packs.get(pack.id).mods == []
    manager.close()


def test_import_local_companion_from_the_same_repo_matches_a_download(paths: AppPaths, tmp_path: Path) -> None:
    repo = "https://github.com/example/swan"
    archive = _bundle(tmp_path / "Swan-1.3.2.zip", [
        ("Swan", "com.swan.ship", "Swan", "1.3.2", ()), ("CutterBoat", "cutterboat", "Ship's Cutter", "0.1.0", ()),
    ])
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    manager.catalog = [
        CatalogEntry(name=name, repo=repo, guids=[guid], primary_guid=guid, latest_raw="1.3.2",
                     latest_version="1.3.2", available=True)
        for name, guid in (("Swan", "com.swan.ship"), ("Ship's Cutter", "cutterboat"))
    ]
    pack = manager.packs.create("Local")
    manager.import_local_mod(archive, pack.id, resolve_companions=lambda *_: True)

    pins = {mod.guid: (mod.version, mod.repo) for mod in manager.packs.get(pack.id).mods}
    assert pins == {"com.swan.ship": ("1.3.2", repo), "cutterboat": ("1.3.2", repo)}
    manager.close()


def test_import_local_companion_keeps_only_its_own_files(paths: AppPaths, tmp_path: Path) -> None:
    archive = _bundle(tmp_path / "Puffin-Bundle-0.6.1.zip", [PUFFIN, STEAMWIND],
                      {"BepInEx/patchers/Pre/Pre.dll": b"patcher"})
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")
    manager.import_local_mod(archive, pack.id)

    library = manager.library
    assert library.mod_patchers("net.steampacket.puffin", "0.6.1").is_dir()
    assert not library.mod_patchers("net.steampacket.steamwind", "0.6.0").exists()
    meta = library.read_mod_meta("net.steampacket.steamwind", "0.6.0")
    assert meta.companions == []
    with zipfile.ZipFile(library.mod_zip_path(meta.guid, "0.6.0", meta)) as zf:
        assert not [name for name in zf.namelist() if "Puffin" in name or "Pre" in name]
    manager.close()


def test_import_local_rebuilt_bundle_refreshes_its_companion(paths: AppPaths, tmp_path: Path) -> None:
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")
    for build in (b"old", b"new"):
        archive = _bundle(tmp_path / "Puffin-Bundle-0.6.1.zip", [PUFFIN, STEAMWIND],
                          {"BepInEx/plugins/Steamwind/build.txt": build})
        manager.import_local_mod(archive, pack.id)

    assert (manager.packs.plugins_dir(pack.id) / "Steamwind" / "build.txt").read_bytes() == b"new"
    extracted = manager.library.mod_extracted("net.steampacket.steamwind", "0.6.0")
    assert (extracted / "Steamwind" / "build.txt").read_bytes() == b"new"
    manager.close()


def test_import_local_bundle_keeps_a_downloaded_dependency(paths: AppPaths, tmp_path: Path) -> None:
    repo = "https://github.com/example/steamwind"
    download = _bundle(tmp_path / "Steamwind-0.6.0.zip", [STEAMWIND],
                       {"BepInEx/plugins/Steamwind/build.txt": b"downloaded"})
    archive = _bundle(tmp_path / "Puffin-Bundle-0.6.1.zip", [PUFFIN, STEAMWIND],
                      {"BepInEx/plugins/Steamwind/build.txt": b"bundled"})
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")
    manager.library.ingest_mod_zip(
        "net.steampacket.steamwind", "0.6.0", download, version_raw="0.6.0", repo=repo,
        source_url=f"{repo}/releases/download/v0.6.0/Steamwind-0.6.0.zip",
    )
    manager.add_library_mod_to_pack(pack.id, "net.steampacket.steamwind", "0.6.0", repo=repo)
    manager.import_local_mod(archive, pack.id)

    assert manager.packs.get(pack.id).find_mod("net.steampacket.steamwind").repo == repo
    assert (manager.packs.plugins_dir(pack.id) / "Steamwind" / "build.txt").read_bytes() == b"downloaded"
    manager.close()


@pytest.mark.parametrize("pinned_version", ["0.5.0", "0.6.0"])
def test_import_local_bundle_enables_a_disabled_dependency(
    paths: AppPaths, tmp_path: Path, pinned_version: str
) -> None:
    dependency = _bundle(tmp_path / "Steamwind.zip", [(*STEAMWIND[:3], pinned_version, ())])
    archive = _bundle(tmp_path / "Puffin-Bundle-0.6.1.zip", [PUFFIN, STEAMWIND])
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")
    manager.import_local_mod(dependency, pack.id)
    manager.set_mod_enabled(pack.id, "net.steampacket.steamwind", False)
    manager.import_local_mod(archive, pack.id)

    pins = {mod.guid: (mod.version, mod.enabled) for mod in manager.packs.get(pack.id).mods}
    assert pins == {"net.steampacket.puffin": ("0.6.1", True), "net.steampacket.steamwind": ("0.6.0", True)}
    assert (manager.packs.plugins_dir(pack.id) / "Steamwind" / "Steamwind.dll").is_file()
    manager.packs.check_recovery(pack.id)
    manager.close()


@pytest.mark.parametrize(("primary", "disable_both"), [
    ("Steamwind", True),  # The archive is named after the dependency.
    ("Puffin", True),
    ("Puffin", False),
])
def test_reimport_bundle_after_disabling_dependency(window, tmp_path, monkeypatch, pump_until, primary, disable_both):
    app, win = window
    manager = win.manager
    pack_id = win.current_pack_id()
    archive = _bundle(tmp_path / f"{primary}-Bundle.zip", [PUFFIN, STEAMWIND])
    imported = manager.import_local_mod(archive, pack_id, resolve_companions=lambda *_: True)
    assert imported.guid == (STEAMWIND[1] if primary == "Steamwind" else PUFFIN[1])
    win._reload_views()

    def answer(guid, dependents, action):
        assert (guid, dependents, action) == (STEAMWIND[1], [PUFFIN[1]], "Disable")
        return disable_both

    monkeypatch.setattr(win, "_ask_dependents", answer)
    win._toggle_mod(STEAMWIND[1], False)
    assert pump_until(app, lambda: not win._busy, timeout=10)
    assert {m.guid: m.enabled for m in manager.packs.get(pack_id).mods} == {
        PUFFIN[1]: not disable_both, STEAMWIND[1]: False,
    }

    manager.import_local_mod(archive, pack_id, resolve_companions=lambda *_: True)
    enabled = not disable_both
    assert {m.guid: m.enabled for m in manager.packs.get(pack_id).mods} == {
        PUFFIN[1]: enabled, STEAMWIND[1]: enabled,
    }
    for folder in ("Puffin", "Steamwind"):
        assert (manager.packs.plugins_dir(pack_id) / folder / f"{folder}.dll").is_file() == enabled
    manager.set_mod_enabled(pack_id, STEAMWIND[1], not enabled)
    assert manager.packs.get(pack_id).find_mod(STEAMWIND[1]).enabled != enabled


def test_import_local_for_a_missing_pin_keeps_the_mods_own_folder(paths: AppPaths, tmp_path: Path) -> None:
    from plugin_metadata_fixture import managed_dll

    dependency = _bundle(tmp_path / "Steamwind.zip", [STEAMWIND])
    archive = _bundle(tmp_path / "Puffin-Bundle-0.6.1.zip", [PUFFIN, STEAMWIND],
                      {"BepInEx/plugins/PuffinLibs/Helper.dll": managed_dll(())})
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")
    manager.import_local_mod(dependency, pack.id)
    manager.packs.upsert_mod(pack.id, PinnedMod(guid="local.puffin", version="0.6.1"))
    pinned = manager.import_local_mod(archive, pack.id, guid="local.puffin")

    assert sorted(pinned.plugin_folders) == ["Puffin", "PuffinLibs"]
    assert (manager.packs.plugins_dir(pack.id) / "Puffin" / "Puffin.dll").is_file()
    assert manager.packs.get(pack.id).find_mod("net.steampacket.steamwind").plugin_folders == ["Steamwind"]
    manager.close()


def test_import_local_keeps_the_folder_of_the_mod_the_user_picked(paths: AppPaths, tmp_path: Path) -> None:
    from plugin_metadata_fixture import managed_dll

    archive = _bundle(tmp_path / "Beta-1.0.zip", [], {
        "BepInEx/plugins/Alpha/Alpha.dll": managed_dll((("com.example.alpha", "Alpha", "1.0.0"),)),
        "BepInEx/plugins/Alpha/Beta.dll": managed_dll((("com.example.beta", "Beta", "1.0.0"),)),
        "BepInEx/plugins/Libs/Helper.dll": managed_dll(()),
    })
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")
    pinned = manager.import_local_mod(
        archive, pack.id, resolve_ambiguous_plugin=lambda _name, _candidates: "com.example.beta",
    )

    assert pinned.guid == "com.example.beta"
    assert sorted(pinned.plugin_folders) == ["Alpha", "Libs"]
    manager.close()


def test_import_local_bundle_keeps_a_newer_build_with_the_same_number(paths: AppPaths, tmp_path: Path) -> None:
    guid = STEAMWIND[1]
    plain = (*STEAMWIND[:3], "2.3.0", ())
    original = _bundle(tmp_path / "Steamwind.zip", [plain])
    archive = _bundle(tmp_path / "Puffin-Bundle-0.6.1.zip", [PUFFIN, plain])
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")
    # Older releases stored "2.3.0F-4.1" under its numbers alone.
    manager.library.ingest_mod_zip(guid, "2.3.0", original, version_raw="2.3.0F-4.1", repo="", source_url=str(original))
    manager.add_library_mod_to_pack(pack.id, guid, "2.3.0")
    before = manager.packs.get(pack.id).find_mod(guid).version
    manager.import_local_mod(archive, pack.id)

    assert before != "2.3.0"
    assert manager.packs.get(pack.id).find_mod(guid).version == before
    manager.close()


@pytest.mark.parametrize("main_mod_pinned", [False, True])
def test_import_local_for_a_missing_dependency_takes_it_from_the_bundle(
    paths: AppPaths, tmp_path: Path, main_mod_pinned: bool
) -> None:
    archive = _bundle(tmp_path / "Puffin-Bundle-0.6.1.zip", [PUFFIN, STEAMWIND])
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Local")
    if main_mod_pinned:
        manager.import_local_mod(_bundle(tmp_path / "Puffin.zip", [PUFFIN]), pack.id)
    manager.packs.upsert_mod(pack.id, PinnedMod(guid=STEAMWIND[1], version="0.6.0"))
    pinned = manager.import_local_mod(archive, pack.id, guid=STEAMWIND[1])

    assert (pinned.guid, pinned.version, pinned.plugin_folders) == (STEAMWIND[1], "0.6.0", ["Steamwind"])
    assert (manager.packs.get(pack.id).find_mod(PUFFIN[1]) is not None) == main_mod_pinned
    manager.close()
