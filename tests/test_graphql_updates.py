from __future__ import annotations

import httpx
import pytest

from sailwind_mod_sync.catalog.github import (
    GITHUB_GRAPHQL_URL,
    batch_latest_releases,
)
from sailwind_mod_sync.config import AppConfig
from sailwind_mod_sync.http_util import HttpClient, HttpError
from sailwind_mod_sync.manager import Manager, TokenAuthError
from sailwind_mod_sync.models import CatalogEntry, ReleaseAsset, RemoteRelease
from sailwind_mod_sync.paths import AppPaths


class _FakeGraphQLHttp(HttpClient):
    def __init__(self, handler, token: str = "ghp_test") -> None:
        self.token = token
        self._owns_client = False
        self._client = None
        self._handler = handler
        self.post_calls: list[tuple[str, dict]] = []

    def close(self) -> None:
        return None

    def post_json(self, url: str, payload: dict, extra_headers: dict[str, str] | None = None):
        self.post_calls.append((url, payload))
        return self._handler(url, payload)


def _gql_release(
    tag: str,
    *,
    prerelease: bool = False,
    draft: bool = False,
    published_at: str = "2026-10-01T00:00:00Z",
    assets: list[dict] | None = None,
    assets_has_next: bool = False,
) -> dict:
    if assets is None:
        assets = [{"name": f"Mod-{tag}.zip", "downloadUrl": f"https://example.invalid/{tag}.zip", "size": 1234}]
    return {
        "tagName": tag,
        "name": tag,
        "isDraft": draft,
        "isPrerelease": prerelease,
        "publishedAt": published_at,
        "createdAt": published_at,
        "url": f"https://github.com/example/mod/releases/tag/{tag}",
        "releaseAssets": {"nodes": assets, "pageInfo": {"hasNextPage": assets_has_next}},
    }


def test_http_client_post_json_sends_token_and_handles_rate_limit() -> None:
    seen_auth: list[str | None] = []

    def transport_handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("Authorization"))
        if request.url.path == "/rate-limited":
            return httpx.Response(403, text="API rate limit exceeded")
        return httpx.Response(200, json={"data": {"ok": True}})

    client = httpx.Client(transport=httpx.MockTransport(transport_handler))
    http = HttpClient(token="ghp_secret", client=client)
    try:
        result = http.post_json(GITHUB_GRAPHQL_URL, {"query": "query { viewer { login } }"})
        assert result == {"data": {"ok": True}}
        assert seen_auth == ["Bearer ghp_secret"]
        with pytest.raises(HttpError) as exc_info:
            http.post_json("https://api.github.com/rate-limited", {"query": ""})
        assert exc_info.value.status_code == 403
    finally:
        client.close()


def test_batch_latest_releases_batches_aliases_and_preserves_prerelease_rules() -> None:
    def handler(_url: str, _payload: dict) -> dict:
        return {
            "data": {
                "r0": {
                    "releases": {
                        "nodes": [
                            _gql_release("v2.0.0-beta.1", prerelease=True, published_at="2026-10-03T00:00:00Z"),
                            _gql_release("v1.5.0", published_at="2026-10-02T00:00:00Z"),
                            _gql_release("v9.9.9", draft=True, published_at="2026-10-04T00:00:00Z"),
                        ],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    }
                },
                "r1": {
                    "releases": {
                        "nodes": [
                            _gql_release("v1.0.0", assets=[], published_at="2026-10-02T00:00:00Z"),
                            _gql_release("v0.9.0", published_at="2026-10-01T00:00:00Z"),
                        ],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    }
                },
            }
        }

    http = _FakeGraphQLHttp(handler)
    fallback_calls: list[str] = []
    results = batch_latest_releases(
        http,
        [
            "https://github.com/alice/alpha",
            "https://github.com/bob/beta",
            "https://github.com/alice/alpha/",  # duplicate repo fetched once
        ],
        batch_size=10,
        fallback=lambda _h, url, **kw: (fallback_calls.append(url) or (None, None)),
    )
    assert len(http.post_calls) == 1
    assert fallback_calls == []
    alpha_stable, alpha_pre = results["https://github.com/alice/alpha"]
    assert alpha_stable is not None and alpha_stable.tag == "v1.5.0"
    assert alpha_stable.published_at == "2026-10-02T00:00:00Z"
    assert alpha_pre is not None and alpha_pre.tag == "v2.0.0-beta.1"
    beta_stable, beta_pre = results["https://github.com/bob/beta"]
    assert beta_stable is not None and beta_stable.tag == "v0.9.0"
    assert beta_pre is None


def test_batch_latest_releases_paginates_when_first_page_has_no_stable_release() -> None:
    calls = 0

    def handler(_url: str, payload: dict) -> dict:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "data": {
                    "r0": {
                        "releases": {
                            "nodes": [_gql_release("v2.0.0-rc.1", prerelease=True, published_at="2026-10-05T00:00:00Z")],
                            "pageInfo": {"hasNextPage": True, "endCursor": "cursor-1"},
                        }
                    }
                }
            }
        assert "cursor-1" in payload["query"]
        return {
            "data": {
                "repository": {
                    "releases": {
                        "nodes": [_gql_release("v1.4.0", published_at="2026-10-01T00:00:00Z")],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    }
                }
            }
        }

    http = _FakeGraphQLHttp(handler)
    results = batch_latest_releases(http, ["https://github.com/alice/alpha"], batch_size=10)
    assert calls == 2
    stable, pre = results["https://github.com/alice/alpha"]
    assert stable is not None and stable.tag == "v1.4.0"
    assert pre is not None and pre.tag == "v2.0.0-rc.1"


def test_batch_latest_releases_handles_partial_errors_truncated_assets_and_gitlab() -> None:
    def handler(_url: str, _payload: dict) -> dict:
        return {
            "data": {
                "r0": {
                    "releases": {
                        "nodes": [_gql_release("v1.0.0")],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    }
                },
                "r1": None,  # NOT_FOUND -> skip without REST fallback
                "r2": {
                    "releases": {
                        "nodes": [_gql_release("v3.0.0", assets=[], assets_has_next=True)],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    }
                },
            },
            "errors": [{"type": "NOT_FOUND", "path": ["r1"], "message": "Could not resolve to a Repository"}],
        }

    http = _FakeGraphQLHttp(handler)
    fallback_urls: list[str] = []

    def fake_fallback(_http, repo_url: str, **_kwargs):
        fallback_urls.append(repo_url)
        return RemoteRelease(
            tag="v3.0.0",
            name="v3.0.0",
            assets=[ReleaseAsset(name="Mod.zip", download_url="https://example.invalid/Mod.zip")],
        ), None

    results = batch_latest_releases(
        http,
        [
            "https://github.com/alice/good",
            "https://github.com/alice/missing",
            "https://github.com/alice/many-assets",
            "https://gitlab.com/carol/glmod",
        ],
        fallback=fake_fallback,
    )
    assert "https://github.com/alice/good" in results
    assert "https://github.com/alice/missing" not in results
    assert "https://github.com/alice/many-assets" in results
    assert "https://gitlab.com/carol/glmod" in results
    assert fallback_urls == [
        "https://github.com/alice/many-assets",
        "https://gitlab.com/carol/glmod",
    ]


def test_batch_latest_releases_stops_on_rate_limit_without_hammering_rest() -> None:
    def handler(_url: str, _payload: dict) -> dict:
        return {"errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded"}]}

    http = _FakeGraphQLHttp(handler)
    fallback_urls: list[str] = []
    results = batch_latest_releases(
        http,
        ["https://github.com/alice/a", "https://github.com/alice/b"],
        batch_size=1,
        max_workers=1,
        fallback=lambda _h, url, **kw: (fallback_urls.append(url) or (None, None)),
    )
    assert results == {}
    assert len(http.post_calls) == 1
    assert fallback_urls == []


def test_scan_updates_applies_single_repo_fetch_to_all_matching_entries(paths: AppPaths) -> None:
    def handler(_url: str, _payload: dict) -> dict:
        return {
            "data": {
                "r0": {
                    "releases": {
                        "nodes": [_gql_release("v2.3.0")],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    }
                }
            }
        }

    http = _FakeGraphQLHttp(handler, token="ghp_test")
    manager = Manager(paths=paths, config=AppConfig(github_token="ghp_test"), http=http)
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/example/shared-repo",
            guids=["com.example.modA"],
            primary_guid="com.example.modA",
            name="Mod A",
            latest_raw="v1.0.0",
            latest_version="1.0.0",
            available=True,
        ),
        CatalogEntry(
            repo="https://github.com/example/shared-repo",
            guids=["com.example.modB"],
            primary_guid="com.example.modB",
            name="Mod B",
            latest_raw="v1.0.0",
            latest_version="1.0.0",
            available=True,
        ),
    ]
    try:
        latest = manager.scan_updates(live=True)
    finally:
        manager.close()
    assert len(http.post_calls) == 1
    assert latest["com.example.modA"] == "v2.3.0"
    assert latest["com.example.modB"] == "v2.3.0"
    assert [entry.latest_raw for entry in manager.catalog] == ["v2.3.0", "v2.3.0"]


def test_scan_updates_graphql_401_raises_token_auth_error(paths: AppPaths) -> None:
    def handler(_url: str, _payload: dict) -> dict:
        raise HttpError("HTTP 401", status_code=401)

    http = _FakeGraphQLHttp(handler, token="ghp_bad")
    manager = Manager(paths=paths, config=AppConfig(github_token="ghp_bad"), http=http)
    manager.catalog = [
        CatalogEntry(
            repo="https://github.com/example/mod",
            guids=["com.example.mod"],
            primary_guid="com.example.mod",
            name="Mod",
            latest_raw="v1.0.0",
            latest_version="1.0.0",
            available=True,
        )
    ]
    try:
        with pytest.raises(TokenAuthError):
            manager.scan_updates(live=True)
    finally:
        manager.close()


def test_batch_latest_releases_concurrent_stops_on_401_and_closed_client() -> None:
    def auth_fail(_url: str, _payload: dict) -> dict:
        raise HttpError("HTTP 401", status_code=401)

    http = _FakeGraphQLHttp(auth_fail, token="ghp_bad")
    with pytest.raises(HttpError) as exc_info:
        batch_latest_releases(
            http,
            [f"https://github.com/owner/repo{i}" for i in range(6)],
            batch_size=2,
            max_workers=3,
        )
    assert exc_info.value.status_code == 401

    def closed_fail(_url: str, _payload: dict) -> dict:
        raise RuntimeError("Cannot send a request, as the client has been closed.")

    fallback_calls: list[str] = []
    http_closed = _FakeGraphQLHttp(closed_fail, token="ghp_ok")
    results = batch_latest_releases(
        http_closed,
        [f"https://github.com/owner/repo{i}" for i in range(6)],
        batch_size=2,
        max_workers=3,
        fallback=lambda _h, url, **kw: (fallback_calls.append(url) or (None, None)),
    )
    assert results == {}
    assert fallback_calls == []


def test_batch_latest_releases_uses_latest_release_when_drafted_earlier_than_created_at_page() -> None:
    older_draft_published_newest = _gql_release("2.0.0", published_at="2026-10-10T00:00:00Z")
    older_draft_published_newest["createdAt"] = "2026-09-01T00:00:00Z"
    newer_created_older_published = _gql_release("1.0.5", published_at="2026-10-05T00:00:00Z")

    def handler(_url: str, payload: dict) -> dict:
        assert "latestRelease" in payload["query"]
        return {
            "data": {
                "r0": {
                    "latestRelease": older_draft_published_newest,
                    "releases": {
                        "nodes": [newer_created_older_published],
                        "pageInfo": {"hasNextPage": True, "endCursor": "cursor-older"},
                    },
                }
            }
        }

    http = _FakeGraphQLHttp(handler)
    fallback_calls: list[str] = []
    results = batch_latest_releases(
        http,
        ["https://github.com/alice/drafted-early"],
        fallback=lambda _h, url, **kw: (fallback_calls.append(url) or (None, None)),
    )
    assert len(http.post_calls) == 1
    assert fallback_calls == []
    stable, pre = results["https://github.com/alice/drafted-early"]
    assert stable is not None and stable.tag == "2.0.0"
    assert pre is None


def test_batch_latest_releases_falls_back_to_rest_when_unpaged_latest_release_has_no_mod_file() -> None:
    source_only_latest = _gql_release("2.0.0", assets=[], published_at="2026-10-10T00:00:00Z")
    source_only_latest["createdAt"] = "2026-09-01T00:00:00Z"

    def handler(_url: str, _payload: dict) -> dict:
        return {
            "data": {
                "r0": {
                    "latestRelease": source_only_latest,
                    "releases": {
                        "nodes": [_gql_release("1.0.5", published_at="2026-10-05T00:00:00Z")],
                        "pageInfo": {"hasNextPage": True, "endCursor": "cursor-older"},
                    },
                }
            }
        }

    http = _FakeGraphQLHttp(handler)
    fallback_urls: list[str] = []

    def fake_fallback(_http, repo_url: str, **_kwargs):
        fallback_urls.append(repo_url)
        return RemoteRelease(
            tag="1.9.0",
            name="1.9.0",
            assets=[ReleaseAsset(name="Mod.zip", download_url="https://example.invalid/1.9.0.zip")],
        ), None

    results = batch_latest_releases(
        http,
        ["https://github.com/alice/divergent"],
        fallback=fake_fallback,
    )
    assert fallback_urls == ["https://github.com/alice/divergent"]
    stable, _ = results["https://github.com/alice/divergent"]
    assert stable is not None and stable.tag == "1.9.0"


def test_batch_latest_releases_falls_back_to_rest_when_pagination_hits_max_pages() -> None:
    page_counter = 0

    def handler(_url: str, _payload: dict) -> dict:
        nonlocal page_counter
        page_counter += 1
        node = _gql_release(f"v2.0.0-rc.{page_counter}", prerelease=True, published_at=f"2026-10-{20 - page_counter:02d}T00:00:00Z")
        if page_counter == 1:
            return {
                "data": {
                    "r0": {
                        "latestRelease": None,
                        "releases": {
                            "nodes": [node],
                            "pageInfo": {"hasNextPage": True, "endCursor": f"cursor-{page_counter}"},
                        },
                    }
                }
            }
        return {
            "data": {
                "repository": {
                    "releases": {
                        "nodes": [node],
                        "pageInfo": {"hasNextPage": True, "endCursor": f"cursor-{page_counter}"},
                    }
                }
            }
        }

    http = _FakeGraphQLHttp(handler)
    fallback_urls: list[str] = []

    def fake_fallback(_http, repo_url: str, **_kwargs):
        fallback_urls.append(repo_url)
        return RemoteRelease(
            tag="1.0.0",
            name="1.0.0",
            assets=[ReleaseAsset(name="Mod.zip", download_url="https://example.invalid/1.0.0.zip")],
        ), None

    results = batch_latest_releases(
        http,
        ["https://github.com/alice/many-prereleases"],
        fallback=fake_fallback,
    )
    assert fallback_urls == ["https://github.com/alice/many-prereleases"]
    stable, _ = results["https://github.com/alice/many-prereleases"]
    assert stable is not None and stable.tag == "1.0.0"


