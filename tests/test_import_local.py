from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from sailwind_mod_sync.config import AppConfig
from sailwind_mod_sync.game.scan_plugins import discover_local_file
from sailwind_mod_sync.http_util import HttpClient
from sailwind_mod_sync.manager import Manager
from sailwind_mod_sync.models import PinnedMod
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
    pins = manager.packs.get(pack.id).mods
    providers = manager._pack_providers(pins, manager._downloaded_keys(pins))
    assert "com.example.beta" in providers
    assert "com.example.alpha" in providers
    assert providers["com.example.alpha"].pin_guid == "com.example.beta"
    assert providers["com.example.alpha"].version == "1.0.0"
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
    pins = manager.packs.get(pack.id).mods
    providers = manager._pack_providers(pins, manager._downloaded_keys(pins))
    assert providers["com.example.aoe"].version == "0.3.1"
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



