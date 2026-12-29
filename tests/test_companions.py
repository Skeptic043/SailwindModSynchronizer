"""Mods a release ships beside the one its catalog entry installs, each in a plugin folder of its own."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from plugin_metadata_fixture import managed_dll

from sailwind_mod_sync.catalog.mvc import find_entry, merge_catalog
from sailwind_mod_sync.config import AppConfig
from sailwind_mod_sync.http_util import HttpClient
from sailwind_mod_sync.library.download import ensure_mod_artifact
from sailwind_mod_sync.manager import Manager
from sailwind_mod_sync.models import ArtifactMeta, CatalogEntry, Companion, ReleaseAsset, RemoteRelease
from sailwind_mod_sync.packs.dependencies import DependencyPlan
from sailwind_mod_sync.paths import AppPaths

SHIP, CUTTER = "com.example.ship", "examplecutter"
REPO = "https://github.com/example/ship"


class _Releases(HttpClient):
    """Serves the ship's releases and counts how often a file is downloaded."""

    def __init__(self) -> None:
        self.token = ""
        self._owns_client = False
        self._client = None
        self.files: dict[str, bytes] = {}
        self.downloads = 0

    def close(self) -> None:
        return None

    def download(self, url, dest, progress=None) -> None:
        self.downloads += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.files[url])


def _ship_zip(path: Path, version: str, *, cutter: bool = True, extra: dict[str, bytes] | None = None,
              needs_cutter: bool = False) -> Path:
    files = {
        "Ship/Ship.dll": managed_dll(((SHIP, "Ship", version),),
                                     dependencies=((CUTTER, 1),) if needs_cutter else ()),
        "Ship/hull.bin": f"hull {version}".encode(),
    }
    if cutter:
        files["CutterBoat/CutterBoat.dll"] = managed_dll(((CUTTER, "Ship's Cutter", "1.0.0"),))
        files["CutterBoat/paint.txt"] = f"paint {version}".encode()
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in (files | (extra or {})).items():
            zf.writestr(name, data)
    return path


def _entry(guid: str, name: str, folder: str, version: str) -> CatalogEntry:
    return CatalogEntry(name=name, repo=REPO, guids=[guid], primary_guid=guid, latest_raw=version,
                        latest_version=version, available=True, plugin_folders=[folder])


@pytest.fixture
def shipyard(paths: AppPaths, tmp_path: Path, monkeypatch):
    http = _Releases()
    manager = Manager(paths=paths, config=AppConfig(), http=http)
    manager.catalog = [_entry(SHIP, "Ship", "Ship", "1.3.0")]

    def release(version: str, **options) -> None:
        name = f"Ship_{version}.zip"
        http.files[f"{REPO}/releases/download/{version}/{name}"] = _ship_zip(
            tmp_path / name, version, **options).read_bytes()

    def fetch(_http, _repo, tag=None, **_kwargs):
        url = f"{REPO}/releases/download/{tag}/Ship_{tag}.zip"
        if url not in http.files:
            raise FileNotFoundError(url)
        return RemoteRelease(tag=tag, name=tag, assets=[ReleaseAsset(f"Ship_{tag}.zip", url)])

    monkeypatch.setattr("sailwind_mod_sync.library.download.fetch_release", fetch)
    manager.release = release
    yield manager
    manager.close()


def _install(manager: Manager, pack_id: str, version: str, guid: str = SHIP, **options):
    return manager.set_pack_mod_version(pack_id, guid, version, version, repo=REPO, **options)


def _pins(manager: Manager, pack_id: str) -> dict:
    return {mod.guid: mod for mod in manager.packs.get(pack_id).mods}


def test_update_keeps_a_companion_mod_installed_with_the_ship(shipyard: Manager, tmp_path: Path) -> None:
    """A hand-imported release installs both folders; the next catalog update used to delete the cutter."""
    pack = shipyard.packs.create("Ships")
    local = _ship_zip(tmp_path / "Ship_1.2.0.zip", "1.2.0")
    shipyard.library.ingest_mod_zip(SHIP, "1.2.0", local, version_raw="1.2.0", repo=REPO, source_url=str(local))
    shipyard.add_library_mod_to_pack(pack.id, SHIP, "1.2.0", repo=REPO)
    plugins = shipyard.packs.plugins_dir(pack.id)
    assert _pins(shipyard, pack.id)[SHIP].plugin_folders == ["CutterBoat", "Ship"]
    shipyard.release("1.3.0")

    shipyard.update_mod(pack.id, SHIP)

    pins = _pins(shipyard, pack.id)
    assert (plugins / "CutterBoat" / "CutterBoat.dll").is_file()
    assert (plugins / "CutterBoat" / "paint.txt").read_text() == "paint 1.3.0"
    assert pins[SHIP].plugin_folders == ["Ship"]
    assert (pins[CUTTER].plugin_folders, pins[CUTTER].version, pins[CUTTER].enabled) == (["CutterBoat"], "1.3.0", True)
    assert find_entry(shipyard.catalog, CUTTER, REPO) is not None


def test_update_keeps_the_players_edits_to_a_companion(shipyard: Manager, tmp_path: Path) -> None:
    pack = shipyard.packs.create("Ships")
    local = _ship_zip(tmp_path / "Ship_1.2.0.zip", "1.2.0")
    shipyard.library.ingest_mod_zip(SHIP, "1.2.0", local, version_raw="1.2.0", repo=REPO, source_url=str(local))
    shipyard.add_library_mod_to_pack(pack.id, SHIP, "1.2.0", repo=REPO)
    paint = shipyard.packs.plugins_dir(pack.id) / "CutterBoat" / "paint.txt"
    paint.write_text("my own paint")
    asked = []
    shipyard.release("1.3.0")

    shipyard.update_mod(pack.id, SHIP, resolve_conflicts=lambda conflicts: asked.extend(conflicts) or set())

    assert [conflict.relpath for conflict in asked] == ["CutterBoat/paint.txt"]
    assert paint.read_text() == "my own paint"


@pytest.mark.parametrize("answer", [True, False])
def test_installing_offers_the_companion_by_name(shipyard: Manager, answer: bool) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.3.0")
    asked = []

    def resolve(pack_id, guid, companion):
        asked.append((pack_id, guid, companion.guid, companion.name))
        return answer

    _install(shipyard, pack.id, "1.3.0", resolve_companions=resolve)

    assert asked == [(pack.id, SHIP, CUTTER, "Ship's Cutter")]
    assert sorted(_pins(shipyard, pack.id)) == ([SHIP, CUTTER] if answer else [SHIP])
    assert (shipyard.packs.plugins_dir(pack.id) / "CutterBoat" / "CutterBoat.dll").is_file() is answer
    assert shipyard.http.downloads == 1


def test_a_declined_companion_is_not_offered_on_every_update(shipyard: Manager) -> None:
    pack = shipyard.packs.create("Ships")
    asked = []

    def decline(_pack_id, _guid, companion):
        asked.append(companion.guid)
        return False

    for version in ("1.1.0", "1.2.0", "1.3.0"):
        shipyard.release(version, cutter=version != "1.1.0")
        _install(shipyard, pack.id, version, resolve_companions=decline)

    # 1.1.0 has no cutter, 1.2.0 brings it, and 1.3.0 still has it.
    assert asked == [CUTTER]


def test_update_all_offers_a_new_companion_once(shipyard: Manager) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.1.0", cutter=False)
    shipyard.release("1.3.0")
    _install(shipyard, pack.id, "1.1.0")
    asked = []

    updated, failures = shipyard.update_mods(
        pack.id, [SHIP], resolve_dependencies=lambda plan: True,
        resolve_companions=lambda _pack, _guid, companion: not asked.append(companion.guid),
    )

    assert ([pin.guid for pin in updated], failures, asked) == ([SHIP], [], [CUTTER])
    assert sorted(_pins(shipyard, pack.id)) == [SHIP, CUTTER]


def test_an_artifact_from_before_companions_were_recorded_still_offers_them(shipyard: Manager) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.3.0")
    _install(shipyard, pack.id, "1.3.0")
    old = shipyard.library.read_mod_meta(SHIP, "1.3.0").to_dict()
    del old["companions"]
    shipyard.library.write_mod_meta(ArtifactMeta.from_dict(old), "1.3.0")
    other = shipyard.packs.create("Second")

    _install(shipyard, other.id, "1.3.0", resolve_companions=lambda *_: True)

    assert sorted(_pins(shipyard, other.id)) == [SHIP, CUTTER]
    assert shipyard.http.downloads == 1


def test_a_required_companion_is_added_without_asking(shipyard: Manager) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.3.0", needs_cutter=True)

    _install(shipyard, pack.id, "1.3.0", resolve_companions=lambda *_: pytest.fail("asked about a required mod"))

    assert sorted(_pins(shipyard, pack.id)) == [SHIP, CUTTER]


def test_a_failed_update_leaves_the_companion_with_the_ship(shipyard: Manager, tmp_path: Path, monkeypatch) -> None:
    pack = shipyard.packs.create("Ships")
    local = _ship_zip(tmp_path / "Ship_1.2.0.zip", "1.2.0")
    shipyard.library.ingest_mod_zip(SHIP, "1.2.0", local, version_raw="1.2.0", repo=REPO, source_url=str(local))
    shipyard.add_library_mod_to_pack(pack.id, SHIP, "1.2.0", repo=REPO)
    before = shipyard.packs.get(pack.id).to_dict()
    shipyard.release("1.3.0")
    change = shipyard._change_pack_mod

    def fail_on_ship(pack_id, pinned, *args, **options):
        if pinned.guid == SHIP:
            raise OSError("disk full")
        return change(pack_id, pinned, *args, **options)

    monkeypatch.setattr(shipyard, "_change_pack_mod", fail_on_ship)
    with pytest.raises(OSError, match="disk full"):
        shipyard.update_mod(pack.id, SHIP)

    assert shipyard.packs.get(pack.id).to_dict() == before
    plugins = shipyard.packs.plugins_dir(pack.id)
    assert (plugins / "CutterBoat" / "paint.txt").read_text() == "paint 1.2.0"


def test_a_companion_installs_from_the_ships_download(shipyard: Manager) -> None:
    shipyard.catalog.append(_entry(CUTTER, "Ship's Cutter", "CutterBoat", "1.3.0"))
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.3.0")
    _install(shipyard, pack.id, "1.3.0")

    pin = _install(shipyard, pack.id, "1.3.0", guid=CUTTER)

    assert (pin.version, pin.plugin_folders) == ("1.3.0", ["CutterBoat"])
    assert shipyard.http.downloads == 1
    # Its own archive, not another copy of the whole ship.
    with zipfile.ZipFile(shipyard.library.mod_zip_path(CUTTER, "1.3.0")) as zf:
        assert {name.split("/")[0] for name in zf.namelist()} == {"CutterBoat"}


def test_support_dlls_in_their_own_folder_stay_with_the_mod(shipyard: Manager) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.3.0", cutter=False, extra={"SailLib/SailLib.dll": managed_dll(())})

    pin = _install(shipyard, pack.id, "1.3.0", resolve_companions=lambda *_: pytest.fail("offered a library"))

    assert pin.plugin_folders == ["Ship"]
    assert (shipyard.packs.plugins_dir(pack.id) / "Ship" / "SailLib" / "SailLib.dll").is_file()
    extracted = shipyard.library.mod_extracted(SHIP, "1.3.0")
    written = extracted.stat().st_mtime_ns
    ensure_mod_artifact(shipyard.library, shipyard.http, guid=SHIP, repo=REPO, version="1.3.0",
                        plugin_folders=["Ship"])
    assert extracted.stat().st_mtime_ns == written, "the cached package is reused, not unpacked again"


def test_another_build_of_the_same_mod_is_not_a_companion(shipyard: Manager) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.3.0", cutter=False, extra={
        "ShipLite/ShipLite.dll": managed_dll(((SHIP, "Ship", "1.3.0"),)),
    })

    pin = _install(shipyard, pack.id, "1.3.0", resolve_companions=lambda *_: pytest.fail("offered the same mod"))

    assert pin.plugin_folders == ["Ship"]


def test_a_required_companion_comes_from_the_same_download(shipyard: Manager) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.catalog.append(_entry(CUTTER, "Ship's Cutter", "CutterBoat", "1.3.0"))
    shipyard.release("1.3.0", needs_cutter=True)
    plans = []

    _install(shipyard, pack.id, "1.3.0", resolve_dependencies=lambda plan: plans.append(dict(plan.fetch)) or True)

    assert plans == [{}], "the review offered to download the cutter again"
    assert sorted(_pins(shipyard, pack.id)) == [SHIP, CUTTER]
    assert shipyard.http.downloads == 1


def test_a_disabled_ship_keeps_its_companion_disabled(shipyard: Manager, tmp_path: Path) -> None:
    pack = shipyard.packs.create("Ships")
    local = _ship_zip(tmp_path / "Ship_1.2.0.zip", "1.2.0")
    shipyard.library.ingest_mod_zip(SHIP, "1.2.0", local, version_raw="1.2.0", repo=REPO, source_url=str(local))
    shipyard.add_library_mod_to_pack(pack.id, SHIP, "1.2.0", repo=REPO)
    shipyard.set_mod_enabled(pack.id, SHIP, False)
    shipyard.release("1.3.0")

    shipyard.update_mod(pack.id, SHIP, resolve_companions=lambda *_: pytest.fail("already in the pack"))

    assert {guid: pin.enabled for guid, pin in _pins(shipyard, pack.id).items()} == {SHIP: False, CUTTER: False}
    shipyard.set_mod_enabled(pack.id, CUTTER, True)
    assert (shipyard.packs.plugins_dir(pack.id) / "CutterBoat" / "CutterBoat.dll").is_file()


def test_a_companion_keeps_its_whole_folder(shipyard: Manager) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.3.0", cutter=False, extra={
        "CutterBoat/bin/CutterBoat.dll": managed_dll(((CUTTER, "Ship's Cutter", "1.0.0"),)),
        "CutterBoat/assets/hull.bin": b"hull",
        "CutterBoat/readme.txt": b"readme",
    })

    _install(shipyard, pack.id, "1.3.0", resolve_companions=lambda *_: True)

    assert _pins(shipyard, pack.id)[CUTTER].plugin_folders == ["CutterBoat"]
    folder = shipyard.packs.plugins_dir(pack.id) / "CutterBoat"
    assert sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()) == [
        "assets/hull.bin", "bin/CutterBoat.dll", "readme.txt"]


def test_a_shared_pack_downloads_both_mods_once_and_keeps_them_apart(shipyard: Manager) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.3.0")
    _install(shipyard, pack.id, "1.3.0", resolve_companions=lambda *_: True)
    for guid in (SHIP, CUTTER):
        shipyard.library.delete_mod(guid, "1.3.0")

    shipyard.resolve_pack_artifacts(pack.id)

    assert shipyard.http.downloads == 2  # The first install, then one for both mods.
    for guid in (SHIP, CUTTER):
        shipyard.set_mod_enabled(pack.id, guid, False)
        shipyard.set_mod_enabled(pack.id, guid, True)
    assert {guid: pin.plugin_folders for guid, pin in _pins(shipyard, pack.id).items()} == {
        SHIP: ["Ship"], CUTTER: ["CutterBoat"]}


@pytest.mark.parametrize("update_all", [False, True])
def test_a_hand_copied_companion_folder_does_not_stop_the_update(shipyard: Manager, update_all: bool) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.1.0", cutter=False)
    shipyard.release("1.3.0")
    _install(shipyard, pack.id, "1.1.0")
    by_hand = shipyard.packs.plugins_dir(pack.id) / "CutterBoat"
    by_hand.mkdir()
    (by_hand / "CutterBoat.dll").write_bytes(b"MZ")
    moved = []
    options = dict(resolve_companions=lambda *_: True,
                   resolve_unowned_folders=lambda guid, folders: not moved.append((guid, folders)))

    if update_all:
        _, failures = shipyard.update_mods(pack.id, [SHIP], resolve_dependencies=lambda plan: True, **options)
        assert failures == []
    else:
        shipyard.update_mod(pack.id, SHIP, **options)

    assert moved == [(CUTTER, ["CutterBoat"])]
    assert {guid: pin.version for guid, pin in _pins(shipyard, pack.id).items()} == {SHIP: "1.3.0", CUTTER: "1.3.0"}


def test_importing_a_newer_ship_leaves_the_separate_companion_alone(shipyard: Manager, tmp_path: Path) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.3.0")
    _install(shipyard, pack.id, "1.3.0", resolve_companions=lambda *_: True)

    shipyard.import_local_mod(_ship_zip(tmp_path / "Ship.zip", "1.4.0"), pack.id)

    pins = _pins(shipyard, pack.id)
    assert (pins[SHIP].version, pins[SHIP].plugin_folders) == ("1.4.0", ["Ship"])
    assert (pins[CUTTER].version, pins[CUTTER].plugin_folders) == ("1.3.0", ["CutterBoat"])


def test_two_mods_can_ship_the_same_support_folder(shipyard: Manager, tmp_path: Path) -> None:
    pack = shipyard.packs.create("Ships")
    library = {"SailLib/SailLib.dll": managed_dll(())}
    shipyard.release("1.3.0", cutter=False, extra=library)
    other = tmp_path / "Other.zip"
    with zipfile.ZipFile(other, "w") as zf:
        zf.writestr("Other/Other.dll", managed_dll((("example.other", "Other", "1.0.0"),)))
        zf.writestr("SailLib/SailLib.dll", library["SailLib/SailLib.dll"])
    shipyard.library.ingest_mod_zip("example.other", "1.0.0", other, version_raw="1.0.0", repo="",
                                    source_url="", keep_folders=["Other"])
    shipyard.add_library_mod_to_pack(pack.id, "example.other", "1.0.0")

    _install(shipyard, pack.id, "1.3.0")

    shipyard.set_mod_enabled(pack.id, "example.other", False)
    assert (shipyard.packs.plugins_dir(pack.id) / "Ship" / "SailLib" / "SailLib.dll").is_file()


def test_keeping_a_hand_copied_companion_still_updates_the_ship(shipyard: Manager) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.1.0", cutter=False)
    shipyard.release("1.3.0")
    _install(shipyard, pack.id, "1.1.0")
    by_hand = shipyard.packs.plugins_dir(pack.id) / "CutterBoat"
    by_hand.mkdir()
    (by_hand / "CutterBoat.dll").write_bytes(b"MZ")

    shipyard.update_mod(pack.id, SHIP, resolve_companions=lambda *_: True, resolve_unowned_folders=lambda *_: False)

    assert {guid: pin.version for guid, pin in _pins(shipyard, pack.id).items()} == {SHIP: "1.3.0"}
    assert (by_hand / "CutterBoat.dll").read_bytes() == b"MZ"


def test_cancelling_the_companions_own_review_still_installs_the_ship(shipyard: Manager, monkeypatch) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.3.0")
    monkeypatch.setattr(shipyard, "dependency_plan", lambda _pack, guid, _key: DependencyPlan(
        guid, download=["example.needed"] if guid == CUTTER else []))

    _install(shipyard, pack.id, "1.3.0", resolve_companions=lambda *_: True, resolve_dependencies=lambda plan: None)

    assert sorted(_pins(shipyard, pack.id)) == [SHIP]


def test_a_companion_uses_the_catalogs_spelling_of_its_guid(shipyard: Manager) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.catalog.append(_entry("ExampleCutter", "Ship's Cutter", "CutterBoat", "1.3.0"))
    shipyard.release("1.2.0", needs_cutter=True)
    shipyard.release("1.3.0", needs_cutter=True)

    for version in ("1.2.0", "1.3.0"):
        _install(shipyard, pack.id, version)

    assert {guid: pin.version for guid, pin in _pins(shipyard, pack.id).items()} == {
        SHIP: "1.3.0", "ExampleCutter": "1.3.0"}


def test_a_required_companion_without_its_download_is_left_to_the_review(shipyard: Manager) -> None:
    pack = shipyard.packs.create("Ships")
    shipyard.release("1.3.0", needs_cutter=True)
    first = shipyard.packs.create("First")
    _install(shipyard, first.id, "1.3.0")
    shipyard.library.mod_zip_path(SHIP, "1.3.0").unlink()
    shipyard.library.delete_mod(CUTTER, "1.3.0")

    _install(shipyard, pack.id, "1.3.0")

    assert sorted(_pins(shipyard, pack.id)) == [SHIP]


def test_the_catalog_lists_swan_and_the_ships_cutter_separately() -> None:
    catalog = Path(__file__).parent.parent / "catalog"
    entries = merge_catalog(json.loads((catalog / "ModList.json").read_text("utf-8")),
                            json.loads((catalog / "release_versions.json").read_text("utf-8")))

    folders = {entry.primary_guid: entry.plugin_folders for entry in entries if "Swan-class" in entry.repo}

    assert folders == {"com.swan.ship": ["Swan"], "cutterboat": ["CutterBoat"]}


@pytest.mark.parametrize("button", ["Add", "Skip"])
def test_the_prompt_names_both_mods_and_the_pack(manager: Manager, monkeypatch, button: str) -> None:
    from PySide6.QtWidgets import QApplication, QMessageBox

    from sailwind_mod_sync.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow(manager)
    pack = manager.packs.create("Ships")
    shown = []

    def click(box):
        shown.append((box.text(), [item.text() for item in box.buttons()]))
        next(item for item in box.buttons() if item.text() == button).click()

    monkeypatch.setattr(QMessageBox, "exec", click)
    answer = window._resolve_companion(pack.id, "example.test", Companion(CUTTER, "Ship's Cutter", "1.0.0", "CutterBoat"))

    assert answer is (button == "Add")
    [(text, buttons)] = shown
    assert text == ("The Test download also includes Ship's Cutter, a separate mod.\n\nAdd Ship's Cutter to Ships?")
    assert sorted(buttons) == ["Add", "Skip"]
    window.close()
    window.deleteLater()
    app.processEvents()
