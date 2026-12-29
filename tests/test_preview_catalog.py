import json
import sys
from pathlib import Path

from sailwind_mod_sync.catalog.mvc import load_cached_catalog, refresh_catalog


def test_preview_supplements_refresh_and_cache_without_replacing_upstream(paths, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    root = Path(__file__).resolve().parents[1] / "catalog"
    mods = json.loads((root / "ModList.json").read_text(encoding="utf-8"))
    versions = json.loads((root / "release_versions.json").read_text(encoding="utf-8"))
    books = next(row for row in mods if row["name"] == "Books & Paints")
    gallus = next(row for row in mods if row["name"] == "Gallus Refit")
    (tmp_path / "preview.json").write_text(json.dumps([books, gallus]), encoding="utf-8")
    (tmp_path / "versions.json").write_text(json.dumps(versions), encoding="utf-8")
    assert load_cached_catalog(paths) is None  # First launch still fetches the full catalog.
    live = [dict(books, name="Updated name")]
    responses = iter([[], [], live, [dict(books, version="9.9.9")]])
    monkeypatch.setattr("sailwind_mod_sync.catalog.mvc._fetch_json_list", lambda *a, **kw: next(responses))
    for entries in (refresh_catalog(paths, None), load_cached_catalog(paths)):
        assert len(entries) == 2
        assert {entry.name for entry in entries} == {"Updated name", "Gallus Refit"}
        assert next(e for e in entries if e.repo == books["repo"]).latest_raw == "9.9.9"
    assert json.loads(paths.extra_modlist_file.read_text(encoding="utf-8")) == live
