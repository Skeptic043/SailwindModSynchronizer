from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from sailwind_mod_sync.catalog.release_index import (
    fetch_release_index,
    format_utc,
    fresh_index_releases,
    merge_release_index,
)
from sailwind_mod_sync.config import AppConfig
from sailwind_mod_sync.constants import RELEASE_INDEX_URL
from sailwind_mod_sync.http_util import HttpClient
from sailwind_mod_sync.manager import Manager
from sailwind_mod_sync.models import CatalogEntry, ReleaseAsset, RemoteRelease
from sailwind_mod_sync.paths import AppPaths


def _release(tag: str, *, prerelease: bool = False, with_asset: bool = True) -> RemoteRelease:
    assets = (
        [ReleaseAsset(name=f"Mod-{tag}.zip", download_url=f"https://example.invalid/{tag}.zip", size=512)]
        if with_asset
        else []
    )
    return RemoteRelease(
        tag=tag,
        name=tag,
        assets=assets,
        html_url=f"https://github.com/example/mod/releases/tag/{tag}",
        prerelease=prerelease,
    )


def test_merge_release_index_retains_last_known_good_and_prunes_removed() -> None:
    t0 = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(minutes=30)

    first = merge_release_index(
        None,
        {
            "https://github.com/alice/kept": (_release("v1.0.0"), _release("v1.1.0-rc.1", prerelease=True)),
            "https://github.com/bob/flaky": (_release("v2.0.0"), None),
            "https://github.com/carol/removed": (_release("v3.0.0"), None),
        },
        [
            "https://github.com/alice/kept",
            "https://github.com/bob/flaky",
            "https://github.com/carol/removed",
        ],
        now=t0,
    )
    assert set(first["repos"]) == {
        "https://github.com/alice/kept",
        "https://github.com/bob/flaky",
        "https://github.com/carol/removed",
    }

    # On the second run, flaky failed (not in scanned) and removed left the catalog.
    second = merge_release_index(
        first,
        {
            "https://github.com/alice/kept": (_release("v1.2.0"), None),
        },
        [
            "https://github.com/alice/kept",
            "https://github.com/bob/flaky",
        ],
        now=t1,
        prune_removed=True,
    )
    assert set(second["repos"]) == {
        "https://github.com/alice/kept",
        "https://github.com/bob/flaky",
    }
    assert second["repos"]["https://github.com/alice/kept"]["stable"]["tag"] == "v1.2.0"
    assert second["repos"]["https://github.com/alice/kept"]["checked_at"] == format_utc(t1)
    # Flaky retains last-known-good version and original checked_at timestamp.
    assert second["repos"]["https://github.com/bob/flaky"]["stable"]["tag"] == "v2.0.0"
    assert second["repos"]["https://github.com/bob/flaky"]["checked_at"] == format_utc(t0)


def test_fetch_release_index_caches_with_etag_and_handles_304_and_404(paths: AppPaths) -> None:
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    payload = merge_release_index(
        None,
        {"https://github.com/alice/mod": (_release("v1.0.0"), None)},
        ["https://github.com/alice/mod"],
        now=now,
    )
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json=payload, headers={"ETag": '"etag-1"'})
        if calls == 2:
            assert request.headers.get("If-None-Match") == '"etag-1"'
            return httpx.Response(304)
        return httpx.Response(404, text="Not Found")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    http = HttpClient(client=client)
    try:
        first = fetch_release_index(http, paths)
        assert first is not None and "https://github.com/alice/mod" in first["repos"]
        second = fetch_release_index(http, paths)
        assert second == first
        third = fetch_release_index(http, paths)
        # 404 falls back to cached index.
        assert third == first
    finally:
        client.close()


def test_unreadable_cached_release_index_is_ignored(paths: AppPaths) -> None:
    from sailwind_mod_sync.catalog.release_index import load_cached_release_index

    paths.release_index_file.parent.mkdir(parents=True, exist_ok=True)
    paths.release_index_file.write_bytes(b"\xff\xfe not text")
    assert load_cached_release_index(paths) is None


def test_fresh_index_releases_filters_stale_entries() -> None:
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    fresh_idx = merge_release_index(
        None,
        {"https://github.com/alice/fresh": (_release("v1.0.0"), None)},
        ["https://github.com/alice/fresh"],
        now=now - timedelta(minutes=30),
    )
    stale_idx = merge_release_index(
        fresh_idx,
        {"https://github.com/bob/stale": (_release("v2.0.0"), None)},
        ["https://github.com/alice/fresh", "https://github.com/bob/stale"],
        now=now - timedelta(hours=4),
    )
    # Restore fresh timestamp on alice/fresh so only bob/stale is stale.
    stale_idx["repos"]["https://github.com/alice/fresh"]["checked_at"] = format_utc(now - timedelta(minutes=30))

    found = fresh_index_releases(
        stale_idx,
        ["https://github.com/alice/fresh", "https://github.com/bob/stale"],
        max_age_seconds=7200,
        now=now,
    )
    assert set(found) == {"https://github.com/alice/fresh"}


def test_scan_updates_with_index_uses_fresh_entries_and_falls_back_for_custom_repo(
    paths: AppPaths, monkeypatch
) -> None:
    now = datetime.now(timezone.utc)
    index_payload = merge_release_index(
        None,
        {"https://github.com/alice/catalogmod": (_release("v2.0.0"), _release("v2.1.0-beta.1", prerelease=True))},
        ["https://github.com/alice/catalogmod"],
        now=now - timedelta(minutes=10),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == RELEASE_INDEX_URL:
            return httpx.Response(200, json=index_payload)
        return httpx.Response(404)

    live_calls: list[str] = []

    def fake_latest(_http, repo_url: str, **_kwargs):
        live_calls.append(repo_url)
        return _release("v3.0.0"), None

    monkeypatch.setattr("sailwind_mod_sync.manager.latest_releases", fake_latest)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    http = HttpClient(token="", client=client)
    manager = Manager(paths=paths, config=AppConfig(), http=http)
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/alice/catalogmod",
            guids=["com.alice.catalogmod"],
            primary_guid="com.alice.catalogmod",
            name="CatalogMod",
            latest_raw="v1.0.0",
            latest_version="1.0.0",
            available=True,
        ),
        CatalogEntry(
            repo="https://github.com/bob/custommod",
            guids=["com.bob.custommod"],
            primary_guid="com.bob.custommod",
            name="CustomMod",
            latest_raw="v1.0.0",
            latest_version="1.0.0",
            available=True,
            custom=True,
        ),
    ]
    try:
        latest = manager.scan_updates(live=True, use_index=True)
    finally:
        manager.close()
        client.close()

    # CatalogMod came from the index without hitting GitHub API; CustomMod fell back live.
    assert live_calls == ["https://github.com/bob/custommod"]
    assert latest["com.alice.catalogmod"] == "v2.0.0"
    assert manager.catalog[0].prerelease_raw == "v2.1.0-beta.1"
    assert latest["com.bob.custommod"] == "v3.0.0"


def test_scan_updates_with_index_tokenless_skips_mass_fallback_when_index_missing(
    paths: AppPaths, monkeypatch
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    live_calls: list[str] = []
    monkeypatch.setattr(
        "sailwind_mod_sync.manager.latest_releases",
        lambda _h, url, **_kw: (live_calls.append(url) or (_release("v2.0.0"), None)),
    )
    client = httpx.Client(transport=httpx.MockTransport(handler))
    http = HttpClient(token="", client=client)
    manager = Manager(paths=paths, config=AppConfig(), http=http)
    manager.catalog = [
        CatalogEntry(
            repo=f"https://github.com/owner/mod{i}",
            guids=[f"com.owner.mod{i}"],
            primary_guid=f"com.owner.mod{i}",
            name=f"Mod {i}",
            latest_raw="v1.0.0",
            latest_version="1.0.0",
            available=True,
        )
        for i in range(15)
    ]
    try:
        manager.scan_updates(live=True, use_index=True)
    finally:
        manager.close()
        client.close()

    # Tokenless startup scan does not hammer REST for 15+ unindexed repos when index is 404.
    assert live_calls == []
    assert manager.last_update_scan_checked == 0
    assert manager.last_update_scan_skipped == 15


def test_scan_updates_with_index_does_not_regress_newer_known_versions(paths: AppPaths) -> None:
    now = datetime.now(timezone.utc)
    older_index = merge_release_index(
        None,
        {"https://github.com/alice/catalogmod": (_release("v1.0.0"), None)},
        ["https://github.com/alice/catalogmod"],
        now=now - timedelta(minutes=30),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == RELEASE_INDEX_URL:
            return httpx.Response(200, json=older_index)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    http = HttpClient(token="", client=client)
    manager = Manager(paths=paths, config=AppConfig(), http=http)
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/alice/catalogmod",
            guids=["com.alice.catalogmod"],
            primary_guid="com.alice.catalogmod",
            name="CatalogMod",
            latest_raw="v2.0.0",
            latest_version="2.0.0",
            prerelease_raw="v3.0.0-beta",
            available=True,
        ),
    ]
    try:
        latest = manager.scan_updates(live=True, use_index=True)
    finally:
        manager.close()
        client.close()

    assert latest["com.alice.catalogmod"] == "v2.0.0"
    assert manager.catalog[0].latest_raw == "v2.0.0"
    assert manager.catalog[0].latest_version == "2.0.0"
    assert manager.catalog[0].prerelease_raw == "v3.0.0-beta"
    assert not paths.scanned_versions_file.exists()


@pytest.mark.parametrize(
    ("token", "age_hours", "from_index"),
    [
        ("", 8, True),  # GitHub often rebuilds the index many hours apart
        ("", 25, False),
        ("token", 2, True),
        ("token", 8, False),  # a token can get newer results from GitHub itself
    ],
)
def test_index_age_accepted_by_update_scan_depends_on_token(
    paths: AppPaths, monkeypatch, token: str, age_hours: int, from_index: bool
) -> None:
    repos = [f"https://github.com/owner/mod{i}" for i in range(15)]
    index = merge_release_index(
        None,
        {repo: (_release("v2.0.0"), None) for repo in repos},
        repos,
        now=datetime.now(timezone.utc) - timedelta(hours=age_hours),
    )
    asked: list[str] = []

    def live(_http, urls, **_kwargs):
        asked.extend(urls)
        return {url.lower(): (_release("v3.0.0"), None) for url in urls}

    monkeypatch.setattr("sailwind_mod_sync.manager.batch_latest_releases", live)
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=index)))
    manager = Manager(paths=paths, config=AppConfig(), http=HttpClient(token=token, client=client))
    manager.catalog = [
        CatalogEntry(
            repo=repo, guids=[repo], primary_guid=repo, name=repo,
            latest_raw="v1.0.0", latest_version="1.0.0", available=True,
        )
        for repo in repos
    ]
    try:
        manager.scan_updates(live=True, use_index=True)
    finally:
        manager.close()
        client.close()

    assert asked == (repos if token and not from_index else [])
    assert manager.last_update_scan_skipped == (15 if not token and not from_index else 0)
    expected = "v2.0.0" if from_index else ("v3.0.0" if token else "v1.0.0")
    assert {entry.latest_raw for entry in manager.catalog} == {expected}


def test_automatic_mod_checks_can_be_changed_without_a_token(paths: AppPaths, monkeypatch) -> None:
    from PySide6.QtWidgets import QApplication
    from sailwind_mod_sync.ui.settings_dialog import SettingsDialog

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    _app = QApplication.instance() or QApplication([])
    config = AppConfig()
    dialog = SettingsDialog(config, paths)
    assert dialog.auto_scan.isEnabled()
    dialog.auto_scan.setChecked(False)
    dialog.apply_to(config)
    assert config.auto_scan_mods is False


@pytest.mark.parametrize(
    ("token", "index_online", "answered", "newest", "message"),
    [
        ("", True, 1, "v2.0.0", "Update scan complete"),
        (
            "", True, 0, "v2.0.0",
            "Update scan stopped by GitHub's rate limit after 15 of 16 repositories. "
            "A GitHub token in Settings raises the limit.",
        ),
        (
            "", False, 12, "v3.0.0",
            "Update scan stopped by GitHub's rate limit after 12 of 16 repositories. "
            "A GitHub token in Settings raises the limit.",
        ),
        ("token", True, 16, "v3.0.0", "Update scan complete"),
        ("token", True, 0, "v1.0.0", "Update scan stopped by GitHub's rate limit after 0 of 16 repositories."),
    ],
)
def test_manual_update_check_reports_what_it_covered(
    window, manager, monkeypatch, token: str, index_online: bool, answered: int, newest: str, message: str,
) -> None:
    _app, window = window
    listed = [f"https://github.com/owner/mod{i}" for i in range(15)]
    repos = [*listed, "https://github.com/owner/unlisted"]
    index = merge_release_index(
        None, {repo: (_release("v2.0.0"), None) for repo in listed}, listed,
        now=datetime.now(timezone.utc) - timedelta(hours=8),
    )
    release = {
        "tag_name": "v3.0.0", "name": "v3.0.0", "published_at": "2026-12-24T00:00:00Z",
        "assets": [{"name": "Mod.zip", "browser_download_url": "https://example.invalid/Mod.zip", "size": 1}],
    }
    remaining = [answered]

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == RELEASE_INDEX_URL:
            return httpx.Response(200, json=index) if index_online else httpx.Response(404)
        if request.url.path == "/graphql" and answered:
            return httpx.Response(502)  # Each repository is then looked up on its own.
        if not remaining[0]:
            return httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, json={"message": "API rate limit exceeded"})
        remaining[0] -= 1
        return httpx.Response(200, json=[release])

    manager.catalog = [
        CatalogEntry(
            repo=repo, guids=[repo], primary_guid=repo, name=repo,
            latest_raw="v1.0.0", latest_version="1.0.0", available=True,
        )
        for repo in repos
    ]
    monkeypatch.setattr(window, "_run", lambda work, done, _title: done(work(None)))
    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(manager, "http", HttpClient(token=token, client=client))
    try:
        window._scan_updates()
    finally:
        client.close()

    assert manager.catalog[0].latest_raw == newest
    assert window.statusBar().currentMessage() == message


def test_scan_updates_live_scan_remains_authoritative_without_index(paths: AppPaths, monkeypatch) -> None:
    monkeypatch.setattr(
        "sailwind_mod_sync.manager.latest_releases",
        lambda _h, _url, **_kw: (_release("v1.5.0"), None),
    )
    client = httpx.Client(transport=httpx.MockTransport(lambda _req: httpx.Response(404)))
    http = HttpClient(token="", client=client)
    manager = Manager(paths=paths, config=AppConfig(), http=http)
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/alice/catalogmod",
            guids=["com.alice.catalogmod"],
            primary_guid="com.alice.catalogmod",
            name="CatalogMod",
            latest_raw="v2.0.0",
            latest_version="2.0.0",
            prerelease_raw="v3.0.0-beta",
            available=True,
        ),
    ]
    try:
        latest = manager.scan_updates(live=True, use_index=False)
    finally:
        manager.close()
        client.close()

    assert latest["com.alice.catalogmod"] == "v1.5.0"
    assert manager.catalog[0].latest_raw == "v1.5.0"
    assert manager.catalog[0].prerelease_raw == ""



def test_release_date_matches_catalog_version_and_survives_scan(manager, paths, monkeypatch):
    import json
    from dataclasses import replace
    from sailwind_mod_sync.catalog.mvc import build_catalog

    entry = manager.catalog[0]
    date = "2026-02-15T15:40:00Z"
    cache = paths.etag_dir / "example_test.release.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"tag_name": "v1.0.0", "published_at": date}), encoding="utf-8")
    assert build_catalog(paths, [replace(entry)], [])[0].published_at == date
    assert not build_catalog(paths, [replace(entry, latest_raw="2.0.0")], [])[0].published_at
    release = replace(_release("v2.0.0"), published_at="2026-03-01T00:00:00Z")
    monkeypatch.setattr("sailwind_mod_sync.manager.batch_latest_releases", lambda *a, **kw: {entry.repo: (release, None)})
    manager.scan_updates(live=True)
    assert entry.published_at == release.published_at
    cache.unlink()
    assert build_catalog(paths, [replace(entry, published_at="")], [])[0].published_at == release.published_at
    assert not build_catalog(paths, [replace(entry, latest_raw="v3.0.0", published_at="")], [])[0].published_at
