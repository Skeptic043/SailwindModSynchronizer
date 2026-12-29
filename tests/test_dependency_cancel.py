from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from plugin_metadata_fixture import coop_release_files

from sailwind_mod_sync.config import AppConfig
from sailwind_mod_sync.library.special_mods import COOP_GUID, COOP_REPO, PLAYER_MODEL_GUID
from sailwind_mod_sync.manager import ChangeCancelled, Manager
from sailwind_mod_sync.packs.dependencies import DependencyPlan
from sailwind_mod_sync.paths import AppPaths


def test_cancelling_a_dependency_prompt_leaves_the_pack_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = Manager(paths=AppPaths(tmp_path / "data"), config=AppConfig())
    pack = manager.packs.create("Co-op Night")
    release = tmp_path / "SailwindCoop-v0.6.0.zip"
    with zipfile.ZipFile(release, "w") as zf:
        for name, data in coop_release_files("0.6.0", "0.2.0").items():
            zf.writestr(name, data)
    manager.library.ingest_mod_zip(COOP_GUID, "0.6.0", release, version_raw="v0.6.0", repo=COOP_REPO,
                                   source_url="", keep_folders=["SailwindCoop"])
    monkeypatch.setattr(
        manager, "dependency_plan",
        lambda pack_id, guid, key: DependencyPlan(guid, download=["com.example.needed"]),
    )

    with pytest.raises(ChangeCancelled):
        manager.add_library_mod_to_pack(pack.id, COOP_GUID, "0.6.0", resolve_dependencies=lambda plan: None)

    after = manager.packs.get(pack.id)
    assert after.find_mod(COOP_GUID) is None
    assert after.find_mod(PLAYER_MODEL_GUID) is None, "a cancelled add left the Player Model pinned"
    assert not any(manager.packs.plugins_dir(pack.id).iterdir())
