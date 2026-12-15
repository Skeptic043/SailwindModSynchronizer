from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from plugin_metadata_fixture import managed_dll, native_dll

from sailwind_mod_sync.catalog.mvc import merge_catalog
from sailwind_mod_sync.game.plugin_metadata import PluginDependency, read_plugin_metadata
from sailwind_mod_sync.game.scan_plugins import (
    AmbiguousPluginError,
    apply_catalog_identity,
    discover_local_file,
    parse_load_versions,
    rank_catalog_matches,
    scan_plugins_dir,
)
from sailwind_mod_sync.library.main_dll import pick_main_dll


def test_parse_bepinex_load_lines(tmp_path: Path) -> None:
    log = tmp_path / "LogOutput.log"
    log.write_text(
        "[Info   :   BepInEx] Loading [Dizzy Gamma 0.3.3]\n"
        "[Info   :   BepInEx] Loading [HMS Leopard 1.5.3]\n",
        encoding="utf-8",
    )
    versions = parse_load_versions(log)
    assert versions["Dizzy Gamma"] == "0.3.3"
    assert versions["HMS Leopard"] == "1.5.3"


def test_scan_matches_guid_and_catalog(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    folder = plugins / "Dizzy.Gamma"
    folder.mkdir(parents=True)
    dll = folder / "Dizzy.Gamma.dll"
    dll.write_bytes(b"MZ" + b"\0" * 32 + b"com.dizzy.sailwind.gamma\0PluginVersion")
    log = tmp_path / "LogOutput.log"
    log.write_text("[Info   :   BepInEx] Loading [Dizzy Gamma 0.3.3]\n", encoding="utf-8")
    catalog = merge_catalog(
        [{"guid": "com.dizzy.sailwind.gamma", "repo": "https://github.com/foxyv/dizzy_sailwind_mods"}],
        [{"guid": "com.dizzy.sailwind.gamma", "repo": "https://github.com/foxyv/dizzy_sailwind_mods", "version": "v0.3.3"}],
    )
    found = scan_plugins_dir(plugins, catalog=catalog, log_path=log).discovered
    assert len(found) == 1
    assert found[0].guid == "com.dizzy.sailwind.gamma"
    assert found[0].version == "0.3.3"
    assert found[0].repo.endswith("dizzy_sailwind_mods")


def test_picks_plugin_guid_not_dependency(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    folder = plugins / "SailwindCoop"
    folder.mkdir(parents=True)
    (folder / "SailwindCoop.dll").write_bytes(
        b"MZ"
        b"com.nandbrew.towableboats\0"
        b"com.nandbrew.nandtweaks\0"
        b"com.sailwindcoop.mod\0"
        b"com.nandbrew.shipyardexpansion\0"
    )
    log = tmp_path / "LogOutput.log"
    log.write_text("[Info   :   BepInEx] Loading [Sailwind Coop 0.3.2]\n", encoding="utf-8")
    found = scan_plugins_dir(plugins, log_path=log).discovered
    assert found[0].guid == "com.sailwindcoop.mod"
    assert found[0].version == "0.3.2"


def test_shroud_small_uses_its_own_version(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    folder = plugins / "Shattered Seas Small"
    folder.mkdir(parents=True)
    (folder / "ShroudSmallPatcher.dll").write_bytes(b"MZ com.TheOriginOfAllEvil.riverSloop")
    log = tmp_path / "LogOutput.log"
    log.write_text(
        "[Info   :   BepInEx] Loading [Shattered Seas Shroud Small 1.2.1]\n"
        "[Info   :   BepInEx] Loading [Shattered Seas 0.1.3]\n",
        encoding="utf-8",
    )
    found = scan_plugins_dir(plugins, log_path=log).discovered
    assert found[0].guid == "com.TheOriginOfAllEvil.riverSloop"
    assert found[0].version == "1.2.1"


def _gamma_catalog():
    return merge_catalog(
        [{"guid": "com.dizzy.sailwind.gamma", "repo": "https://github.com/foxyv/dizzy_sailwind_mods"}],
        [{"guid": "com.dizzy.sailwind.gamma", "repo": "https://github.com/foxyv/dizzy_sailwind_mods", "version": "v0.3.3"}],
    )


def test_rank_catalog_matches_folder_name() -> None:
    catalog = _gamma_catalog()
    ranked = rank_catalog_matches("Dizzy.Gamma", "local.dizzygamma", catalog)
    assert ranked
    assert ranked[0][1].primary_guid == "com.dizzy.sailwind.gamma"
    guid, entry = apply_catalog_identity("Dizzy.Gamma", "local.dizzygamma", catalog)
    assert guid == "com.dizzy.sailwind.gamma"
    assert entry is not None
    assert entry.repo.endswith("dizzy_sailwind_mods")


def test_apply_catalog_identity_keeps_unrelated_guid() -> None:
    catalog = _gamma_catalog()
    guid, entry = apply_catalog_identity("MysteryMod", "com.example.mystery", catalog)
    assert guid == "com.example.mystery"
    assert entry is None


def test_apply_catalog_identity_keeps_distinct_guid_on_same_repo() -> None:
    catalog = merge_catalog(
        [
            {
                "guid": "com.winter.betterports",
                "repo": "https://github.com/winterspices/CustomIslandAPI",
                "name": "Better Ports",
            }
        ],
        [{"guid": "com.winter.betterports", "version": "v1.0.1"}],
    )
    guid, entry = apply_catalog_identity(
        "CustomIslandAPI",
        "com.winter.customislandapi",
        catalog,
    )
    assert guid == "com.winter.customislandapi"
    assert entry is None


def test_discover_keeps_custom_island_api_guid(tmp_path: Path) -> None:
    zip_path = tmp_path / "CustomIslandAPI.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            "CustomIslandAPI/CustomIslandAPI.dll",
            b"MZ" + b"\0" * 16 + b"com.winter.customislandapi\0",
        )
    catalog = merge_catalog(
        [
            {
                "guid": "com.winter.betterports",
                "repo": "https://github.com/winterspices/CustomIslandAPI",
                "name": "Better Ports",
            }
        ],
        [{"guid": "com.winter.betterports", "version": "v1.0.1"}],
    )
    found = discover_local_file(
        zip_path,
        catalog=catalog,
        hints=("https://github.com/winterspices/CustomIslandAPI", "CustomIslandAPI.zip"),
    )
    assert len(found) == 1
    assert found[0].guid == "com.winter.customislandapi"
    assert found[0].name == "CustomIslandAPI"


def test_scan_associates_local_folder_with_catalog(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    folder = plugins / "Dizzy.Gamma"
    folder.mkdir(parents=True)
    (folder / "Dizzy.Gamma.dll").write_bytes(b"MZ" + b"\0" * 64)
    log = tmp_path / "LogOutput.log"
    log.write_text("[Info   :   BepInEx] Loading [Dizzy Gamma 0.3.3]\n", encoding="utf-8")
    found = scan_plugins_dir(plugins, catalog=_gamma_catalog(), log_path=log).discovered
    assert found[0].guid == "com.dizzy.sailwind.gamma"
    assert found[0].repo.endswith("dizzy_sailwind_mods")
    assert found[0].version == "0.3.3"


# --- pick_main_dll tests (main-DLL selection algorithm) ---


def test_pick_main_dll_single_dll(tmp_path: Path) -> None:
    dll = tmp_path / "SoloMod.dll"
    dll.write_bytes(b"MZ")
    assert pick_main_dll([dll]) == dll


def test_pick_main_dll_empty() -> None:
    assert pick_main_dll([]) is None


def test_pick_main_dll_all_dependencies(tmp_path: Path) -> None:
    system = tmp_path / "System.Net.Http.dll"
    unity = tmp_path / "UnityEngine.CoreModule.dll"
    system.write_bytes(b"MZ")
    unity.write_bytes(b"MZ")
    picked = pick_main_dll([unity, system])
    assert picked == system  # name-sorted: system < unity


def test_pick_main_dll_filters_dependency(tmp_path: Path) -> None:
    dep = tmp_path / "Newtonsoft.Json.dll"
    main = tmp_path / "SailwindModdingHelper.dll"
    dep.write_bytes(b"MZ")
    main.write_bytes(b"MZ")
    picked = pick_main_dll([dep, main], hints=("SailwindModdingHelper",))
    assert picked == main


def test_pick_main_dll_bepinex_check(tmp_path: Path) -> None:
    plain = tmp_path / "Utils.dll"
    mod = tmp_path / "SomeVehicleMod.dll"
    plain.write_bytes(b"MZ plain bytes")
    mod.write_bytes(b"MZ BepInEx reference")
    picked = pick_main_dll([plain, mod])
    assert picked == mod


def test_pick_main_dll_bepinex_both_uses_tokens(tmp_path: Path) -> None:
    first = tmp_path / "DeckCleaner.dll"
    second = tmp_path / "DeckHardpointApi.dll"
    first.write_bytes(b"MZ BepInEx")
    second.write_bytes(b"MZ BepInEx")
    picked = pick_main_dll([first, second], hints=("DeckCleaner",))
    assert picked == first


def test_pick_main_dll_token_match_no_bepinex(tmp_path: Path) -> None:
    helper = tmp_path / "SailwindModdingHelper.dll"
    utils = tmp_path / "RandomUtils.dll"
    helper.write_bytes(b"MZ")
    utils.write_bytes(b"MZ")
    picked = pick_main_dll([utils, helper], hints=("AppSailwindMods/SailwindModdingHelper",))
    assert picked == helper


def test_pick_main_dll_deterministic_fallback(tmp_path: Path) -> None:
    alpha = tmp_path / "AlphaPatch.dll"
    beta = tmp_path / "BetaTools.dll"
    alpha.write_bytes(b"MZ")
    beta.write_bytes(b"MZ")
    first = pick_main_dll([beta, alpha])
    second = pick_main_dll([alpha, beta])
    assert first == second == alpha  # name-sorted, order-independent


def test_pick_main_dll_no_hints_uses_bepinex(tmp_path: Path) -> None:
    # Generic "plugins" folder, two non-dependency DLLs, only one is a mod.
    mod = tmp_path / "CompassFix.dll"
    lib = tmp_path / "CommonShipyard.dll"
    mod.write_bytes(b"MZ BepInEx")
    lib.write_bytes(b"MZ")
    picked = pick_main_dll([lib, mod])
    assert picked == mod


def test_sailwindmoddinghelper_regression(tmp_path: Path) -> None:
    """Real archive layout of AppSailwindMods/SailwindModdingHelper 2.1.1.

    plugins/Newtonsoft.Json.dll + plugins/SailwindModdingHelper.dll. Before the
    main-DLL fix, the loose junk GUID from Newtonsoft won; now the author GUID
    com.app24.sailwindmoddinghelper must win.
    """
    zip_path = tmp_path / "SailwindModdingHelper_2.1.1.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            "plugins/Newtonsoft.Json.dll",
            b"MZ BepInEx Newtonsoft.Json.Schema v1.0.0",
        )
        zf.writestr(
            "plugins/SailwindModdingHelper.dll",
            b"MZ BepInEx com.app24.sailwindmoddinghelper",
        )
    found = discover_local_file(
        zip_path,
        hints=("https://github.com/AppSailwindMods/SailwindModdingHelper",
               "SailwindModdingHelper_2.1.1.zip"),
    )
    assert len(found) == 1
    assert found[0].guid == "com.app24.sailwindmoddinghelper"
    assert found[0].guid != "bNewtonsoft.Json.Schema"


def test_author_guid_wins_over_dll_collapsed_name(tmp_path: Path) -> None:
    """Assembly-name strings ("SeaLifeMod.dll") must not beat a real com.* GUID.

    Loose scanning of the binary can yield "SeaLifeMod.dll" (the assembly
    name string), which matches the mod name perfectly (+90). The real
    com.* GUID must still win.
    """
    zip_path = tmp_path / "SeaLifeMod_v0.0.1.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            "plugins/SeaLifeMod.dll",
            b"MZ BepInEx com.yourname.sailwind.sealifeplugin SeaLifeMod.dll",
        )
    found = discover_local_file(zip_path)
    assert len(found) == 1
    assert found[0].guid == "com.yourname.sailwind.sealifeplugin"
    assert found[0].guid != "SeaLifeMod.dll"


def test_from_unit_order_independent(tmp_path: Path) -> None:
    """Same GUID whether the dependency DLL comes first or last in rglob order."""
    plugins = tmp_path / "plugins"
    folder = plugins / "plugins"
    folder.mkdir(parents=True)
    (folder / "Newtonsoft.Json.dll").write_bytes(
        b"MZ\0" + b"Newtonsoft.Json.Schema v"
    )
    (folder / "SailwindModdingHelper.dll").write_bytes(
        b"MZ\0" + b"com.app24.sailwindmoddinghelper"
    )
    found = scan_plugins_dir(plugins).discovered
    assert len(found) == 1
    assert found[0].guid == "com.app24.sailwindmoddinghelper"


@pytest.mark.parametrize("nested,local_constructor,display_name", [
    (False, False, "Étoile 船"), (True, False, "Étoile 船"),
    (False, True, "Étoile 船"), (False, False, "Long name " * 20),
])
def test_declared_identity_beats_dependency_catalog_and_filename(
    tmp_path: Path, nested: bool, local_constructor: bool, display_name: str,
) -> None:
    # Existing private/local plugin GUIDs are real identities, not fallback IDs.
    dll = tmp_path / "Example-9.9.9.dll"
    original = managed_dll((("local.example.plugin", display_name, "1.2.3"),), nested=nested, local_constructor=local_constructor)
    dll.write_bytes(original)
    catalog = merge_catalog(
        [{"guid": "local.example.plugin", "repo": "https://github.com/example/Example"}],
        [{"guid": "local.example.plugin", "version": "v9.9.9"}],
    )
    found = discover_local_file(dll, catalog)
    assert [(p.guid, p.name, p.version, p.version_raw) for p in found] == [
        ("local.example.plugin", display_name, "1.2.3", "1.2.3"),
    ]
    assert found[0].repo == "https://github.com/example/Example"
    assert found[0].declared_identity
    assert dll.read_bytes() == original


def test_local_declared_guid_is_not_rekeyed_by_catalog_name(tmp_path: Path) -> None:
    dll = tmp_path / "DizzyGamma-8.8.8.dll"
    dll.write_bytes(managed_dll((("local.custom.gamma", "Dizzy Gamma", "0.2.0"),)))
    found = discover_local_file(dll, _gamma_catalog())
    assert found[0].guid == "local.custom.gamma"
    assert found[0].version == "0.2.0"
    assert found[0].repo == ""


@pytest.mark.parametrize("support", [managed_dll(()), native_dll(), managed_dll(attribute_namespace="AnotherLoader")])
def test_confirmed_support_dll_is_not_a_mod(tmp_path: Path, support: bytes) -> None:
    dll = tmp_path / "SomeMod.dll"
    dll.write_bytes(support)
    assert discover_local_file(dll) == []


def test_plugin_archive_preserves_support_paths_and_declared_version(tmp_path: Path) -> None:
    archive = tmp_path / "Example-9.9.9.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("Example/Main.dll", managed_dll())
        zf.writestr("Example/Support.dll", managed_dll(()))
    found = discover_local_file(archive)
    assert len(found) == 1
    assert found[0].guid == "private.example.plugin"
    assert found[0].name == "Example"
    assert found[0].version == "1.2.3"
    assert found[0].plugin_paths == [archive]


def test_folder_of_companion_plugins_imports_as_the_named_mod(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    folder = plugins / "DangerousWaters"
    folder.mkdir(parents=True)
    (folder / "DangerousWaters.dll").write_bytes(
        managed_dll((("com.roy.dangerouswaters", "Dangerous Waters", "0.1.3"),))
    )
    (folder / "CaelanorHatchFix.dll").write_bytes(
        managed_dll((("com.dixiecapt.sailwind.caelanorhatchfix", "Caelanor Hatch Walk Collider Fix", "1.2.0"),))
    )
    (folder / "CaelanorMastPlatforms.dll").write_bytes(
        managed_dll((("com.dixiecapt.sailwind.caelanormastplatforms", "Caelanor Mast Platforms", "3.0.1"),))
    )
    scan = scan_plugins_dir(plugins)
    assert scan.skipped_plugins == ()
    assert [(item.guid, item.version, item.name) for item in scan.discovered] == [
        ("com.roy.dangerouswaters", "0.1.3", "Dangerous Waters"),
    ]
    archive = tmp_path / "DangerousWaters-0.1.3.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for dll in folder.glob("*.dll"):
            zf.write(dll, f"DangerousWaters/{dll.name}")
    found = discover_local_file(archive)
    assert [(item.guid, item.version) for item in found] == [("com.roy.dangerouswaters", "0.1.3")]
    assert found[0].plugin_paths == [archive]


def test_ambiguity_is_reported_for_import_and_does_not_abort_tree_scan(tmp_path: Path, caplog) -> None:
    plugins = tmp_path / "plugins"
    ambiguous = plugins / "Ambiguous"
    ambiguous.mkdir(parents=True)
    dll = ambiguous / "Bundle.dll"
    dll.write_bytes(managed_dll((("a.one", "One", "1.0"), ("b.two", "Two", "2.0"))))
    good = plugins / "Single.dll"
    good.write_bytes(managed_dll())
    with pytest.raises(AmbiguousPluginError, match=r"One \(a.one\), Two \(b.two\)"):
        discover_local_file(dll)
    scan = scan_plugins_dir(plugins)
    skipped = scan.skipped_plugins
    assert [p.guid for p in scan.discovered] == ["private.example.plugin"]
    assert len(skipped) == 1
    assert "Ambiguous" in skipped[0]
    assert "a.one" in skipped[0] and "b.two" in skipped[0]
    assert "Ambiguous" in caplog.text
    archive = tmp_path / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("Bundle/Bundle.dll", dll.read_bytes())
    with pytest.raises(AmbiguousPluginError, match="Multiple plugin identities"):
        discover_local_file(archive)


def test_reads_declared_dependencies_and_incompatibilities(tmp_path: Path) -> None:
    dll = tmp_path / "Consumer.dll"
    dll.write_bytes(managed_dll(
        (("com.example.consumer", "Consumer", "1.0.0"),),
        dependencies=(("com.example.api", "2.0.0"), ("com.example.hard", 1), ("com.example.soft", 2), ("com.example.both", 3)),
        incompatibilities=("com.example.old",),
    ))
    plugin, = read_plugin_metadata(dll).plugins
    assert plugin.guid == "com.example.consumer"
    assert plugin.dependencies == (
        PluginDependency("com.example.api", True, "2.0.0"),
        PluginDependency("com.example.hard", True),
        PluginDependency("com.example.soft", False),
        PluginDependency("com.example.both", True),
    )
    assert plugin.incompatibilities == ("com.example.old",)


@pytest.mark.parametrize("bad", [b"\x00\x00", b"\x01\x00\xff", b"\x01\x00\x01a", b"\x01\x00\xe0"])
def test_corrupt_plugin_attribute_is_uncertain_not_support(tmp_path: Path, bad: bytes) -> None:
    dll = tmp_path / "Broken.dll"
    dll.write_bytes(managed_dll(bad_attribute=bad))
    assert read_plugin_metadata(dll).status == "unsupported"
    found = discover_local_file(dll)
    assert len(found) == 1
    assert not found[0].declared_identity


def test_unreadable_dll_keeps_bounded_legacy_fallback(tmp_path: Path) -> None:
    assert read_plugin_metadata(tmp_path / "missing.dll").status == "unsupported"
    dll = tmp_path / "Legacy.dll"
    dll.write_bytes(b"MZ com.legacy.mod 1.2.3")
    found = discover_local_file(dll)
    assert found[0].guid == "com.legacy.mod"
    assert not found[0].declared_identity


@pytest.mark.parametrize("version", ["1", "v1.2.3", "1.2.3.4.5", "2147483648.1"])
def test_invalid_declared_version_is_not_authoritative(tmp_path: Path, version: str) -> None:
    dll = tmp_path / "InvalidVersion.dll"
    dll.write_bytes(managed_dll((("a.plugin", "Example", version),)))
    assert read_plugin_metadata(dll).status == "unsupported"


@pytest.mark.parametrize("over_limit", [False, True])
def test_metadata_reader_size_limit(tmp_path: Path, monkeypatch, over_limit: bool) -> None:
    data = managed_dll()
    monkeypatch.setattr("sailwind_mod_sync.game.plugin_metadata.MAX_DLL_BYTES", len(data) - int(over_limit))
    dll = tmp_path / "Example.dll"
    dll.write_bytes(data)
    result = read_plugin_metadata(dll)
    assert result.status == ("unsupported" if over_limit else "plugin")


def test_same_guid_conflicting_versions_in_one_assembly_resolves_safely(tmp_path: Path, caplog) -> None:
    """Age of Exploration v0.3.1 declares the same GUID twice with 0.2.1 and 0.3.0."""
    dll_bytes = managed_dll(
        (
            ("com.example.ageofexploration", "Age of Exploration", "0.2.1"),
            ("com.example.ageofexploration", "Age of Exploration", "0.3.0"),
        )
    )
    # Archive with version in filename uses 0.3.1, not the highest stale declared version (0.3.0).
    archive = tmp_path / "AgeOfExploration-0.3.1.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("AgeOfExploration/AgeOfExploration.dll", dll_bytes)
    with caplog.at_level("WARNING"):
        found = discover_local_file(archive)
    assert len(found) == 1
    assert found[0].guid == "com.example.ageofexploration"
    assert found[0].name == "Age of Exploration"
    assert found[0].version == "0.3.1"
    assert found[0].declared_identity
    assert not found[0].declared_version
    assert "0.2.1" in caplog.text and "0.3.0" in caplog.text

    # Without an archive or log version hint, do not assume 0.3.0 is correct.
    plain_dll = tmp_path / "AgeOfExploration.dll"
    plain_dll.write_bytes(dll_bytes)
    found_plain = discover_local_file(plain_dll)
    assert len(found_plain) == 1
    assert found_plain[0].guid == "com.example.ageofexploration"
    assert found_plain[0].version == "0.0.0"

    # Scanning a game plugins folder uses LogOutput.log version when available.
    plugins = tmp_path / "plugins"
    folder = plugins / "AgeOfExploration"
    folder.mkdir(parents=True)
    (folder / "AgeOfExploration.dll").write_bytes(dll_bytes)
    log = tmp_path / "LogOutput.log"
    log.write_text("[Info   :   BepInEx] Loading [Age of Exploration 0.3.1]\n", encoding="utf-8")
    scan = scan_plugins_dir(plugins, log_path=log)
    assert scan.skipped_plugins == ()
    assert [(item.guid, item.version) for item in scan.discovered] == [("com.example.ageofexploration", "0.3.1")]


def test_same_guid_matching_versions_in_one_assembly_keeps_declared_version(tmp_path: Path, caplog) -> None:
    dll = tmp_path / "DupeSameVersion.dll"
    dll.write_bytes(
        managed_dll(
            (
                ("com.example.same", "Same Mod", "1.2.3"),
                ("com.example.same", "Same Mod", "1.2.3"),
            )
        )
    )
    with caplog.at_level("WARNING"):
        found = discover_local_file(dll)
    assert len(found) == 1
    assert found[0].guid == "com.example.same"
    assert found[0].version == "1.2.3"
    assert found[0].declared_version
    assert "conflicting versions" not in caplog.text


def test_duplicate_guid_across_separate_assemblies_still_rejected(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    folder = plugins / "DupeFolder"
    folder.mkdir(parents=True)
    (folder / "First.dll").write_bytes(managed_dll((("com.example.dupe", "Dupe Mod", "1.0.0"),)))
    (folder / "Second.dll").write_bytes(managed_dll((("com.example.dupe", "Dupe Mod", "1.0.0"),)))
    scan = scan_plugins_dir(plugins)
    assert scan.discovered == ()
    assert len(scan.skipped_plugins) == 1
    assert "Duplicate plugin GUID com.example.dupe" in scan.skipped_plugins[0]
    assert scan.skipped_errors[0].candidates == ()

    archive = tmp_path / "DupeMod-1.0.0.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("DupeMod/First.dll", (folder / "First.dll").read_bytes())
        zf.writestr("DupeMod/Second.dll", (folder / "Second.dll").read_bytes())
    with pytest.raises(AmbiguousPluginError, match="Duplicate plugin GUID com.example.dupe") as exc_info:
        discover_local_file(archive)
    assert exc_info.value.candidates == ()


def test_zip_discovery_applies_archive_and_repo_hints_on_initial_scan(tmp_path: Path) -> None:
    """Generic internal folder with companion plugins resolves via archive or repo hints."""
    main_dll = managed_dll((("com.roy.dangerouswaters", "Dangerous Waters", "0.1.3"),))
    companion_dll = managed_dll((("com.dixiecapt.sailwind.caelanorhatchfix", "Caelanor Hatch Fix", "1.2.0"),))

    archive = tmp_path / "DangerousWaters-0.1.3.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("Bundle/DangerousWaters.dll", main_dll)
        zf.writestr("Bundle/CaelanorHatchFix.dll", companion_dll)
    found = discover_local_file(archive)
    assert [(item.guid, item.version) for item in found] == [("com.roy.dangerouswaters", "0.1.3")]

    generic_archive = tmp_path / "release.zip"
    with zipfile.ZipFile(generic_archive, "w") as zf:
        zf.writestr("Bundle/DangerousWaters.dll", main_dll)
        zf.writestr("Bundle/CaelanorHatchFix.dll", companion_dll)
    found_with_repo = discover_local_file(generic_archive, hints=("https://github.com/roy/DangerousWaters",))
    assert [(item.guid, item.version) for item in found_with_repo] == [("com.roy.dangerouswaters", "0.1.3")]


def test_ambiguous_package_exposes_candidates_for_selection(tmp_path: Path) -> None:
    archive = tmp_path / "MysteryPack-2.0.0.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("Mystery/Alpha.dll", managed_dll((("com.example.alpha", "Alpha", "1.0.0"),)))
        zf.writestr("Mystery/Beta.dll", managed_dll((("com.example.beta", "Beta", "2.0.0"),)))
    with pytest.raises(AmbiguousPluginError) as exc_info:
        discover_local_file(archive)
    assert [(c.guid, c.name, c.version) for c in exc_info.value.candidates] == [
        ("com.example.alpha", "Alpha", "1.0.0"),
        ("com.example.beta", "Beta", "2.0.0"),
    ]

