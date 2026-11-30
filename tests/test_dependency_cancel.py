from __future__ import annotations

from pathlib import Path

import pytest

from sailwind_mod_sync.config import AppConfig
from sailwind_mod_sync.library.special_mods import COOP_GUID, PLAYER_MODEL_GUID
from sailwind_mod_sync.manager import ChangeCancelled, Manager
from sailwind_mod_sync.models import ArtifactMeta, PinnedMod
from sailwind_mod_sync.packs.dependencies import DependencyPlan
from sailwind_mod_sync.paths import AppPaths


def _library_artifact(manager: Manager, guid: str, version: str) -> None:
    """Put a downloaded artifact for ``guid`` in the library, as a download would."""
    meta = ArtifactMeta(
        guid=guid, version=version, version_raw=version, repo=f"https://github.com/example/{guid}",
        source_url="", sha256="", filename=f"{guid}.zip", plugin_folders=[guid],
    )
    manager.library.write_mod_meta(meta, version)
    manager.library.mod_extracted(guid, version).mkdir(parents=True, exist_ok=True)


def test_cancelling_a_dependency_prompt_leaves_the_pack_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = Manager(paths=AppPaths(tmp_path / "data"), config=AppConfig())
    pack = manager.packs.create("Co-op Night")
    _library_artifact(manager, COOP_GUID, "1.0.0")

    def pin_bundled_player_model(pack_id, coop_key, **kwargs):
        # Stands in for the real bundled Player Model pin, which runs before the dependency check.
        current = manager.packs.get(pack_id)
        current.mods.append(PinnedMod(guid=PLAYER_MODEL_GUID, version="1.0.0", repo="https://github.com/example/pm"))
        manager.packs.save(current)

    monkeypatch.setattr(manager, "_pin_bundled_player_model", pin_bundled_player_model)
    monkeypatch.setattr(
        manager, "dependency_plan",
        lambda pack_id, guid, key: DependencyPlan(guid, download=["com.example.needed"]),
    )

    with pytest.raises(ChangeCancelled):
        manager.add_library_mod_to_pack(pack.id, COOP_GUID, "1.0.0", resolve_dependencies=lambda plan: None)

    after = manager.packs.get(pack.id)
    assert after.find_mod(COOP_GUID) is None
    assert after.find_mod(PLAYER_MODEL_GUID) is None, "a cancelled add left the Player Model pinned"
