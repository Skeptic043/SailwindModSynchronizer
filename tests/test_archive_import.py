from __future__ import annotations

import base64
import dataclasses
import zipfile
from pathlib import Path

import py7zr
import pytest

from sailwind_mod_sync.config import AppConfig
from sailwind_mod_sync.http_util import HttpClient
from sailwind_mod_sync.library import archives
from sailwind_mod_sync.library.archives import find_bsdtar, repack_as_zip
from sailwind_mod_sync.library.extract import ExtractError
from sailwind_mod_sync.manager import Manager
from sailwind_mod_sync.paths import AppPaths

# Sample archives from libarchive's own tests (BSD-2-Clause): test_read_format_rar5_compressed.rar
# holds test.bin (1200 bytes); test_read_format_rar.rar (RAR 4) holds test.txt, testdir/test.txt
# and a symbolic link, testlink.
RAR5_SAMPLE = base64.b64decode(
    "UmFyIRoHAQDz4YLrCwEFBwAGAQGAgIAAicZf2iYCAwvpAgSwCaSDAs1wynyABQEIdGVzdC5iaW4KAxOLV6xb+BitHsr0ZQEn"
    "ZWBUH1V2Xb+UknHJz2WWWQxw2WWTGMWSE4ZCSSThkJCSSSQk45JJIQhJJCEJJJCSSEISEs21b3t9Mw6AfR0Drj+eup/3Qf73"
    "2vfdea86X+gAQAEAyCCfn49vX08vHv7uzr6uno5+Xk4+Lh4N/d3NrZ19bV1NPS0M/NzMrJyMfGxcTDwb+9vLu5uLe2tbSzsr"
    "Gvrq2rqqmnpaSjoqGgn52cm5mXlpSTSyUjIR6FAfjoyKiYc6cNmoaEgoB+fHt6eHZ0c3Jxb21raWdlY2FfXVtZV1VTITf1/I"
    "/QJT6JTn+ESXRYowZ5YXajgppimUF+ZC0XadRjLDOMCoR/+glMZpCl9lUKxWVguLAZFoNy4HdeEGwA8xBIyCeZhWNAumoZbY"
    "N5uHg4Bgcg+uYROgpnYYDwNt6Hu9h1fQjfxYQI0YMecKHk0Jg2L44OY6HCIEqeGFFjtjQ/nxUIBsIQ0IhNIxnJAvJQAdd1ZR"
    "AwUEAA=="
)
RAR4_WITH_LINK_SAMPLE = base64.b64decode(
    "UmFyIRoHAM+QcwAADQAAAAAAAACEUnQgkDIAFAAAABQAAAADQqLIvrd22j4UMAgApIEAAHRlc3QudHh0gAi3dto+t3baPnRl"
    "c3QgdGV4dCBkb2N1bWVudA0KnS90IJAyAAgAAAAIAAAAA3tEybbRTNg+FDAIAP+hAAB0ZXN0bGlua8AI0UzYPlBf2j50ZXN0"
    "LnR4dM3gdCCQOgAUAAAAFAAAAANCosi+Y3faPhQwEACkgQAAdGVzdGRpclx0ZXN0LnR4dMDMY3faPmN32j50ZXN0IHRleHQg"
    "ZG9jdW1lbnQNCqHIdOCQMQAAAAAAAAAAAAMAAAAAY3faPhQwBwDtQQAAdGVzdGRpcsDMY3faPmR32j7m53TgkDYAAAAAAAAA"
    "AAADAAAAAJ2r1T4UMAwA7UEAAHRlc3RlbXB0eWRpcoDMnavVPsVd2j7EPXsAQAcA"
)

needs_bsdtar = pytest.mark.skipif(find_bsdtar() is None, reason="bsdtar (libarchive) is not installed")


class _NoHttp(HttpClient):
    def __init__(self) -> None:
        self.token = ""
        self._owns_client = False
        self._client = None

    def close(self) -> None:
        return None


def _dll_bytes(guid: str, version: str) -> bytes:
    return b"MZ" + b"\0" * 32 + guid.encode("ascii") + b"\0" + version.encode("ascii") + b"\0" * 16


def _write_7z(path: Path, files: dict[str, bytes]) -> Path:
    with py7zr.SevenZipFile(path, "w") as seven:
        for name, data in files.items():
            seven.writestr(data, name)
    return path


def _zip_names(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def test_7z_mod_imports_into_the_pack(paths: AppPaths, tmp_path: Path) -> None:
    archive = _write_7z(tmp_path / "SmartLanterns-1.2.0.7z", {
        "SmartLanterns/SmartLanterns.dll": _dll_bytes("com.example.smartlanterns", "1.2.0"),
        "SmartLanterns/assets/lantern.bundle": b"bundle bytes",
    })
    manager = Manager(paths=paths, config=AppConfig(), http=_NoHttp())
    pack = manager.packs.create("Lanterns")

    pinned = manager.import_local_mod(archive, pack.id)

    assert pinned.guid == "com.example.smartlanterns"
    assert pinned.version == "1.2.0"
    plugins = manager.packs.plugins_dir(pack.id)
    assert (plugins / "SmartLanterns" / "SmartLanterns.dll").is_file()
    assert (plugins / "SmartLanterns" / "assets" / "lantern.bundle").read_bytes() == b"bundle bytes"
    assert not list(paths.root.glob(".repack-*")), "the temporary zip was left behind"
    manager.close()


def test_7z_repacks_every_file(tmp_path: Path) -> None:
    archive = _write_7z(tmp_path / "Mod.7z", {"a/b.txt": b"b", "c.txt": b"c"})
    zipped = repack_as_zip(archive, tmp_path / "out" / "Mod.zip")
    assert _zip_names(zipped) == {"a/b.txt": b"b", "c.txt": b"c"}


def test_7z_with_a_path_outside_its_folder_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    archive = _write_7z(tmp_path / "Evil.7z", {"evil.txt": b"x"})
    real_list = py7zr.SevenZipFile.list

    def listing(self):
        return [dataclasses.replace(entry, filename="../evil.txt") for entry in real_list(self)]

    monkeypatch.setattr(py7zr.SevenZipFile, "list", listing)
    with pytest.raises(ExtractError, match="outside its own folder"):
        repack_as_zip(archive, tmp_path / "Evil.zip")


def test_damaged_7z_says_so(tmp_path: Path) -> None:
    archive = tmp_path / "Broken.7z"
    archive.write_bytes(b"not a 7z archive")
    with pytest.raises(ExtractError, match="Could not read Broken.7z"):
        repack_as_zip(archive, tmp_path / "Broken.zip")


@needs_bsdtar
def test_rar_repacks_with_bsdtar(tmp_path: Path) -> None:
    archive = tmp_path / "Sample.rar"
    archive.write_bytes(RAR5_SAMPLE)
    files = _zip_names(repack_as_zip(archive, tmp_path / "Sample.zip"))
    assert list(files) == ["test.bin"]
    assert len(files["test.bin"]) == 1200


@needs_bsdtar
def test_rar_with_links_is_refused(tmp_path: Path) -> None:
    archive = tmp_path / "Links.rar"
    archive.write_bytes(RAR4_WITH_LINK_SAMPLE)
    with pytest.raises(ExtractError, match="contains links"):
        repack_as_zip(archive, tmp_path / "Links.zip")


def test_rar_without_bsdtar_explains_what_to_do(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archives, "find_bsdtar", lambda: None)
    archive = tmp_path / "QuickSave.rar"
    archive.write_bytes(RAR5_SAMPLE)
    with pytest.raises(archives.RarToolMissing, match="needs bsdtar") as raised:
        repack_as_zip(archive, tmp_path / "QuickSave.zip")
    assert "https://github.com/foxyv/SailwindModSynchronizer/blob/master/docs/rar.md" in str(raised.value)


def test_oversized_archive_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archives, "MAX_UNPACKED_BYTES", 10)
    archive = _write_7z(tmp_path / "Big.7z", {"big.bin": b"x" * 100})
    with pytest.raises(ExtractError, match="unpacks to"):
        repack_as_zip(archive, tmp_path / "Big.zip")


def test_7z_release_download_is_stored_as_a_zip(tmp_path: Path) -> None:
    from sailwind_mod_sync.library.download import ensure_mod_artifact
    from sailwind_mod_sync.library.store import LibraryStore

    repo = "example/SevenZipMod"
    asset_name = "SevenZipMod-1.0.0.7z"
    archive_bytes = _write_7z(tmp_path / asset_name, {
        "SevenZipMod/SevenZipMod.dll": _dll_bytes("com.example.sevenzipmod", "1.0.0"),
    }).read_bytes()
    asset_url = f"https://github.com/{repo}/releases/download/v1.0.0/{asset_name}"
    release = {
        "tag_name": "v1.0.0",
        "name": "v1.0.0",
        "html_url": f"https://github.com/{repo}/releases/tag/v1.0.0",
        "assets": [{"name": asset_name, "browser_download_url": asset_url}],
    }

    class ReleaseHttp:
        token = ""

        def get_json(self, url, extra_headers=None, etag=None):
            return release, None, False

        def download(self, url, dest, progress=None):
            assert url == asset_url
            dest.write_bytes(archive_bytes)

    store = LibraryStore(AppPaths(tmp_path / "data"))
    meta = ensure_mod_artifact(
        store, ReleaseHttp(), guid="com.example.sevenzipmod", repo=f"https://github.com/{repo}",
        version="1.0.0", version_raw="v1.0.0", plugin_folders=["SevenZipMod"],
    )

    assert meta.plugin_folders == ["SevenZipMod"]
    assert (store.mod_extracted(meta.guid, meta.version) / "SevenZipMod" / "SevenZipMod.dll").is_file()
    stored = store.mod_zip_path(meta.guid, meta.version, meta)
    assert stored.name == "SevenZipMod-1.0.0.zip"
    assert not list(store.mod_dir(meta.guid, meta.version).glob("*.7z")), "the .7z was kept beside the zip"


def test_rar_release_without_bsdtar_links_the_help_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sailwind_mod_sync.library.download import ensure_mod_artifact
    from sailwind_mod_sync.library.store import LibraryStore

    monkeypatch.setattr(archives, "find_bsdtar", lambda: None)
    repo = "siskyn/Sailwind_SmartLanterns"
    asset_url = f"https://github.com/{repo}/releases/download/0.0.4/Smart_Lanterns.rar"
    release = {
        "tag_name": "0.0.4",
        "html_url": f"https://github.com/{repo}/releases/tag/0.0.4",
        "assets": [{"name": "Smart_Lanterns.rar", "browser_download_url": asset_url}],
    }

    class ReleaseHttp:
        token = ""

        def get_json(self, url, extra_headers=None, etag=None):
            return release, None, False

        def download(self, url, dest, progress=None):
            dest.write_bytes(RAR5_SAMPLE)

    store = LibraryStore(AppPaths(tmp_path / "data"))
    with pytest.raises(archives.RarToolMissing) as raised:
        ensure_mod_artifact(
            store, ReleaseHttp(), guid="com.couladin.SmartLanterns", repo=f"https://github.com/{repo}",
            version="0.0.4", version_raw="0.0.4", plugin_folders=["Smart_Lanterns"],
        )
    message = str(raised.value)
    assert "docs/rar.md" in message
    assert "Import Mod DLL/ZIP" not in message, "should not send people to download the .rar by hand"
    assert not list(store.mod_dir("com.couladin.SmartLanterns", "0.0.4").glob("*.rar"))
