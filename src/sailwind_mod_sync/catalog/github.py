from __future__ import annotations

import base64
import json
import logging
import re
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote, urlparse

from sailwind_mod_sync.http_util import HttpClient, HttpError, ProgressFn
from sailwind_mod_sync.models import (
    ReleaseAsset,
    RemoteRelease,
    is_newer,
    parse_mod_version,
    version_id,
    version_text,
)
from sailwind_mod_sync.paths import AppPaths

log = logging.getLogger(__name__)

GITHUB_DOWNLOAD_HELP_TITLE = "Could not download from GitHub"
GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"
DEFAULT_GRAPHQL_BATCH_SIZE = 20
DEFAULT_GRAPHQL_MAX_WORKERS = 4
GRAPHQL_RELEASES_PAGE_SIZE = 5
GRAPHQL_FOLLOWUP_PAGE_SIZE = 20
GRAPHQL_ASSETS_PAGE_SIZE = 8
GRAPHQL_MAX_PAGES = 5
_GITHUB_DOWNLOAD_PATH = re.compile(
    r"^(https://github\.com/[^/]+/[^/]+)/releases/download/([^/]+)/",
    re.I,
)

GITHUB_RE = re.compile(r"^https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$", re.I)
GITLAB_RE = re.compile(r"^https?://gitlab\.com/(.+?)(?:\.git)?/?$", re.I)
_GIT_PATH_STOP = {
    "-",
    "issues",
    "pull",
    "pulls",
    "merge_requests",
    "releases",
    "tags",
    "tree",
    "blob",
    "commit",
    "commits",
    "wiki",
    "wikis",
    "actions",
    "projects",
    "security",
    "settings",
    "discussions",
    "packages",
    "network",
    "pulse",
    "graphs",
}


class RepoRef:
    def __init__(self, host: str, owner: str, repo: str, full_path: str) -> None:
        self.host = host.lower()
        self.owner = owner
        self.repo = repo
        self.full_path = full_path

    @property
    def is_github(self) -> bool:
        return "github.com" in self.host

    @property
    def is_gitlab(self) -> bool:
        return "gitlab.com" in self.host


def canonicalize_repo_url(url: str) -> str:
    text = (url or "").strip().strip("\"'")
    if not text:
        raise ValueError("Repository URL is empty")
    text = text.rstrip("/")
    if text.lower().endswith(".git"):
        text = text[:-4]
    if not re.match(r"^https?://", text, re.I):
        if re.match(r"^(www\.)?(github\.com|gitlab\.com)/", text, re.I):
            text = f"https://{text}"
        elif "/" in text:
            text = f"https://github.com/{text}"
        else:
            raise ValueError(f"Unsupported repo URL: {url}")
    parsed = urlparse(text)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    parts = [item for item in parsed.path.split("/") if item]
    if parts and parts[-1].lower().endswith(".git"):
        parts[-1] = parts[-1][:-4]
    if host == "github.com":
        if len(parts) < 2:
            raise ValueError(f"Unsupported repo URL: {url}")
        return f"https://github.com/{parts[0]}/{parts[1]}"
    if host == "gitlab.com":
        cut: list[str] = []
        for part in parts:
            if part == "-" or part.lower() in _GIT_PATH_STOP:
                break
            cut.append(part)
        if len(cut) < 2:
            raise ValueError(f"Unsupported repo URL: {url}")
        return f"https://gitlab.com/{'/'.join(cut)}"
    raise ValueError(f"Unsupported repo host: {parsed.netloc or url}")


def parse_repo_url(url: str) -> RepoRef:
    text = canonicalize_repo_url(url)
    github = GITHUB_RE.match(text)
    if github:
        owner, repo = github.group(1), github.group(2)
        return RepoRef("github.com", owner, repo, f"{owner}/{repo}")
    gitlab = GITLAB_RE.match(text)
    if gitlab:
        path = gitlab.group(1).strip("/")
        parts = path.split("/")
        if len(parts) < 2:
            raise ValueError(f"Unsupported repo URL: {url}")
        return RepoRef("gitlab.com", parts[0], parts[-1], path)
    parsed = urlparse(text)
    raise ValueError(f"Unsupported repo host: {parsed.netloc or url}")


def repo_page_url(repo: str) -> str | None:
    if not (repo or "").strip():
        return None
    try:
        return canonicalize_repo_url(repo)
    except ValueError:
        return None


def repo_short_name(repo: str) -> str:
    """Return ``owner/repo`` for a GitHub or GitLab URL, the text itself for anything else, or "" when blank."""
    text = (repo or "").strip()
    if not text:
        return ""
    try:
        return parse_repo_url(text).full_path
    except ValueError:
        return text


def pick_zip_asset(assets: list[ReleaseAsset], guid: str, repo_name: str) -> ReleaseAsset:
    return pick_release_asset(assets, guid, repo_name)


def pick_release_asset(
    assets: list[ReleaseAsset],
    guid: str,
    repo_name: str,
    extra_hints: list[str] | tuple[str, ...] = (),
) -> ReleaseAsset:
    usable = [asset for asset in assets if _is_mod_file(asset)]
    if not usable:
        names = ", ".join(asset.name for asset in assets if asset.name) or "none"
        raise FileNotFoundError(
            f"Release has no zip, dll, 7z or rar download (files: {names}). "
            "This GitHub release only has source code, or no files at all."
        )
    guid_tail = guid.split(".")[-1].lower()
    repo_l = repo_name.lower()
    hints = [hint.lower() for hint in extra_hints if hint]

    # An SDK is for mod authors, so it comes last unless the wanted mod is itself named like one.
    wants_sdk = any("sdk" in wanted for wanted in (guid_tail, *hints))

    def score(asset: ReleaseAsset) -> tuple[bool, int]:
        name = asset.name.lower()
        points = 0
        if name.endswith(".zip"):
            points += 20
        elif name.endswith((".7z", ".rar")):
            points += 15  # repacked into a zip on download; a .zip of the same mod is still preferred
        if guid_tail and guid_tail in name:
            points += 10
        if repo_l and repo_l in name:
            points += 5
        for hint in hints:
            compact = re.sub(r"[^a-z0-9]+", "", hint)
            compact_name = re.sub(r"[^a-z0-9]+", "", name)
            if hint and hint in name:
                points += 12
            elif compact and compact in compact_name:
                points += 12
        if "source" in name:
            points -= 20
        if name.endswith("-sources.zip") or name.endswith("_source.zip"):
            points -= 20
        is_sdk = re.search(r"sdk(?![a-z])", name) is not None
        return wants_sdk or not is_sdk, points

    return max(usable, key=score)


# Release files a mod can be installed from. .7z and .rar are repacked into a .zip on download.
MOD_FILE_SUFFIXES = (".zip", ".dll", ".7z", ".rar")


def _is_mod_file(asset: ReleaseAsset) -> bool:
    return asset.name.lower().endswith(MOD_FILE_SUFFIXES) and bool(asset.download_url)


def _has_mod_file(release: RemoteRelease) -> bool:
    return any(_is_mod_file(asset) for asset in release.assets)


class GitHubDownloadError(RuntimeError):
    """Failed or truncated GitHub asset download, with manual-import instructions."""

    title = GITHUB_DOWNLOAD_HELP_TITLE

    @staticmethod
    def is_help_text(text: str) -> bool:
        return "Import Mod DLL/ZIP" in (text or "")


def github_release_page_url(download_url: str, release_url: str = "", repo_url: str = "") -> str:
    if (release_url or "").strip():
        return release_url.strip()
    match = _GITHUB_DOWNLOAD_PATH.match((download_url or "").strip())
    if match:
        return f"{match.group(1)}/releases/tag/{match.group(2)}"
    return (repo_url or "").strip()


def github_manual_download_help(
    *,
    asset_name: str,
    download_url: str = "",
    release_url: str = "",
    repo_url: str = "",
    reason: str = "",
) -> str:
    name = asset_name or "the mod file"
    page = github_release_page_url(download_url, release_url, repo_url)
    lines = [
        f"Could not finish downloading {name} from GitHub.",
        "",
        "Download it in your browser, then add it in Sailwind Mod Synchronizer:",
    ]
    if page:
        lines.append(f"1. Open the GitHub release page:\n   {page}")
    else:
        lines.append("1. Open the mod's GitHub Releases page.")
    lines.extend(
        [
            f"2. Download {name} (or the matching .zip / .dll / .7z / .rar).",
            "3. In this app, click Import Mod DLL/ZIP on the Pack tab",
            "   (or Download Management → Import mod file…) and choose that file.",
        ]
    )
    if reason:
        lines.extend(["", f"Details: {reason}"])
    return "\n".join(lines)


def download_release_asset(
    http: HttpClient,
    asset: ReleaseAsset,
    dest: Path,
    progress: ProgressFn | None = None,
    *,
    release_url: str = "",
    repo_url: str = "",
) -> None:
    """Download a release file without sending the API token to GitHub's CDN.

    Public ``browser_download_url`` links fail for large assets when Authorization
    is attached. With a token, use the GitHub assets API instead (private repos
    and files over ~50 MB).
    """
    url = asset.api_url if (http.token and asset.api_url) else asset.download_url
    if not url:
        raise FileNotFoundError(f"Release asset {asset.name!r} has no download URL")
    try:
        http.download(url, dest, progress=progress)
        _verify_downloaded_asset(dest, asset)
    except GitHubDownloadError:
        raise
    except Exception as exc:
        _remove_if_exists(dest)
        raise GitHubDownloadError(
            github_manual_download_help(
                asset_name=asset.name,
                download_url=asset.download_url,
                release_url=release_url,
                repo_url=repo_url,
                reason=str(exc).strip() or type(exc).__name__,
            )
        ) from exc


def _verify_downloaded_asset(dest: Path, asset: ReleaseAsset) -> None:
    if not dest.is_file() or dest.stat().st_size <= 0:
        raise HttpError(f"Download of {asset.name or dest.name} was empty")
    expected = int(asset.size or 0)
    actual = dest.stat().st_size
    if expected > 0 and actual != expected:
        raise HttpError(
            f"Incomplete download of {asset.name or dest.name}: got {actual} of {expected} bytes"
        )


def _remove_if_exists(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        log.warning("Could not delete incomplete download %s", path)


def fetch_release(
    http: HttpClient,
    repo_url: str,
    tag: str | None = None,
    paths: AppPaths | None = None,
    progress: ProgressFn | None = None,
) -> RemoteRelease:
    ref = parse_repo_url(repo_url)
    log.info("Fetching %s release tag=%s", ref.full_path, tag or "latest")
    if progress:
        label = tag or "latest"
        progress(f"Checking {ref.full_path} ({label})…")
    if ref.is_github:
        return _github_release(http, ref, tag, paths)
    if ref.is_gitlab:
        return _gitlab_release(http, ref, tag)
    raise ValueError(f"Unsupported repo: {repo_url}")


def _github_release(
    http: HttpClient,
    ref: RepoRef,
    tag: str | None,
    paths: AppPaths | None,
) -> RemoteRelease:
    if tag:
        url = f"https://api.github.com/repos/{ref.full_path}/releases/tags/{tag}"
        etag_path = None
    else:
        url = f"https://api.github.com/repos/{ref.full_path}/releases/latest"
        etag_path = _etag_path(paths, ref) if paths else None
    etag = etag_path.read_text(encoding="utf-8").strip() if etag_path and etag_path.exists() else None
    cache_path = _release_cache_path(paths, ref) if paths and not tag else None
    try:
        data, new_etag, not_modified = http.get_json(url, extra_headers=_github_accept(), etag=etag)
    except HttpError as exc:
        if tag is None and exc.status_code == 404:
            log.info("GitHub /releases/latest 404 for %s; listing releases", ref.full_path)
            return _github_latest_from_list(http, ref, cache_path)
        raise
    if not_modified and cache_path and cache_path.exists():
        log.info("GitHub 304 cache hit for %s", ref.full_path)
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    elif data is None:
        raise HttpError(f"Empty GitHub release response for {ref.full_path}")
    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(data), encoding="utf-8")
    if etag_path is not None and new_etag:
        etag_path.parent.mkdir(parents=True, exist_ok=True)
        etag_path.write_text(new_etag, encoding="utf-8")
    return _parse_github_payload(data)


def _github_latest_from_list(http: HttpClient, ref: RepoRef, cache_path: Path | None) -> RemoteRelease:
    url = f"https://api.github.com/repos/{ref.full_path}/releases"
    data, _, _ = http.get_json(url, extra_headers=_github_accept())
    if not isinstance(data, list) or not data:
        raise HttpError(f"No GitHub releases for {ref.full_path}")
    chosen = _pick_github_list_release(data)
    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(chosen), encoding="utf-8")
    return _parse_github_payload(chosen)


def _pick_github_list_release(items: list) -> dict:
    usable = _published_newest_first(items)
    if not usable:
        raise HttpError("No published GitHub releases")
    stable = [item for item in usable if not item.get("prerelease")]
    return (stable or usable)[0]


def _published_newest_first(items: list) -> list[dict]:
    usable = [item for item in items if isinstance(item, dict) and not item.get("draft")]
    usable.sort(key=lambda item: str(item.get("published_at") or item.get("created_at") or ""), reverse=True)
    return usable


def latest_releases(
    http: HttpClient,
    repo_url: str,
    paths: AppPaths | None = None,
    progress: ProgressFn | None = None,
) -> tuple[RemoteRelease | None, RemoteRelease | None]:
    """Return the repository's release to install and a newer prerelease, from one listing of its releases.

    See ``pick_latest_releases``. GitLab releases have no prerelease flag, so a GitLab repository has no prerelease.
    """
    ref = parse_repo_url(repo_url)
    log.info("Listing %s releases for an update check", ref.full_path)
    if progress:
        progress(f"Checking {ref.full_path}…")
    if ref.is_gitlab:
        return pick_latest_releases([_gitlab_release(http, ref, None)])
    if not ref.is_github:
        raise ValueError(f"Unsupported repo: {repo_url}")
    items = _published_newest_first(_github_release_list(http, ref, paths))
    return pick_latest_releases([_parse_github_payload(item) for item in items])


def batch_latest_releases(
    http: HttpClient,
    repo_urls: Iterable[str],
    paths: AppPaths | None = None,
    progress: ProgressFn | None = None,
    *,
    batch_size: int = DEFAULT_GRAPHQL_BATCH_SIZE,
    max_workers: int = DEFAULT_GRAPHQL_MAX_WORKERS,
    fallback: Callable[..., tuple[RemoteRelease | None, RemoteRelease | None]] | None = None,
    raise_on_401: bool | None = None,
    on_rate_limit: Callable[[], None] | None = None,
) -> dict[str, tuple[RemoteRelease | None, RemoteRelease | None]]:
    """Fetch latest installable and prerelease versions for ``repo_urls`` once per unique repository.

    GitHub repositories use batched GraphQL queries when an API token is configured, with per-repository REST
    fallback on failed or incomplete GraphQL responses. GitLab repositories and unauthenticated GitHub checks
    use ``fallback`` (defaulting to ``latest_releases``). ``on_rate_limit`` is called when GitHub's rate limit stops
    the check early.

    Returns a mapping from lowercase canonical repository URL to ``(stable_or_only, newer_prerelease)``.
    """
    single_fetch = fallback or latest_releases
    fail_on_401 = bool(http.token) if raise_on_401 is None else raise_on_401
    github_repos: list[tuple[str, str, RepoRef]] = []
    other_repos: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw_url in repo_urls:
        try:
            canonical = canonicalize_repo_url(raw_url)
            ref = parse_repo_url(canonical)
        except ValueError:
            continue
        key = canonical.lower()
        if key in seen:
            continue
        seen.add(key)
        if ref.is_github:
            github_repos.append((key, canonical, ref))
        else:
            other_repos.append((key, canonical))

    results: dict[str, tuple[RemoteRelease | None, RemoteRelease | None]] = {}
    fallback_repos: list[tuple[str, str]] = []
    rate_limited = False

    if github_repos and http.token:
        size = max(1, int(batch_size))
        total = len(github_repos)
        chunks = [github_repos[start : start + size] for start in range(0, total, size)]
        workers = max(1, min(int(max_workers), len(chunks)))
        if workers == 1:
            done = 0
            for chunk in chunks:
                if progress:
                    progress(f"Checking GitHub repositories ({min(done + len(chunk), total)}/{total})…")
                chunk_results, chunk_fallback, chunk_rate_limited, closed = _graphql_release_batch(http, chunk)
                results.update(chunk_results)
                fallback_repos.extend(chunk_fallback)
                done += len(chunk)
                if closed:
                    return results
                if chunk_rate_limited:
                    rate_limited = True
                    break
        else:
            stop = threading.Event()
            done = 0
            if progress:
                progress(f"Checking GitHub repositories (0/{total})…")
            auth_error: HttpError | None = None
            closed = False
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sms-gql") as pool:
                future_to_chunk = {
                    pool.submit(_graphql_release_batch, http, chunk, stop): chunk
                    for chunk in chunks
                }
                for future in as_completed(future_to_chunk):
                    chunk = future_to_chunk[future]
                    try:
                        chunk_results, chunk_fallback, chunk_rate_limited, chunk_closed = future.result()
                    except HttpError as exc:
                        if exc.status_code == 401:
                            stop.set()
                            if auth_error is None:
                                auth_error = exc
                            continue
                        fallback_repos.extend((key, canonical) for key, canonical, _ in chunk)
                        continue
                    except Exception:
                        fallback_repos.extend((key, canonical) for key, canonical, _ in chunk)
                        continue
                    results.update(chunk_results)
                    fallback_repos.extend(chunk_fallback)
                    done += len(chunk)
                    if chunk_closed:
                        stop.set()
                        closed = True
                    elif chunk_rate_limited:
                        stop.set()
                        rate_limited = True
                    elif progress:
                        progress(f"Checking GitHub repositories ({min(done, total)}/{total})…")
            if auth_error is not None:
                raise auth_error
            if closed:
                return results
    else:
        fallback_repos.extend((key, canonical) for key, canonical, _ in github_repos)

    if not rate_limited:
        for key, canonical in fallback_repos + other_repos:
            try:
                results[key] = single_fetch(http, canonical, paths=paths, progress=progress)
            except HttpError as exc:
                if exc.status_code == 401 and fail_on_401:
                    raise
                if _is_rate_limit_error(exc):
                    log.warning("Stopping update scan after rate limit on %s: %s", canonical, exc)
                    if on_rate_limit:
                        on_rate_limit()
                    break
                log.warning("Live update check failed for %s: %s", canonical, exc)
            except Exception as exc:
                log.warning("Live update check failed for %s: %s", canonical, exc)
    else:
        if on_rate_limit:
            on_rate_limit()
        for key, canonical in other_repos:
            try:
                results[key] = single_fetch(http, canonical, paths=paths, progress=progress)
            except HttpError as exc:
                if exc.status_code == 401 and fail_on_401:
                    raise
                log.warning("Live update check failed for %s: %s", canonical, exc)
            except Exception as exc:
                log.warning("Live update check failed for %s: %s", canonical, exc)
    return results


_GRAPHQL_RELEASE_FIELDS = (
    "tagName name isDraft isPrerelease publishedAt createdAt url "
    f"releaseAssets(first: {GRAPHQL_ASSETS_PAGE_SIZE}) {{ "
    "nodes { name downloadUrl size } pageInfo { hasNextPage } }"
)


def _build_graphql_batch_query(chunk: list[tuple[str, str, RepoRef]]) -> str:
    parts = [
        f"r{index}: repository(owner: {json.dumps(ref.owner)}, name: {json.dumps(ref.repo)}) {{ "
        f"latestRelease {{ {_GRAPHQL_RELEASE_FIELDS} }} "
        f"releases(first: {GRAPHQL_RELEASES_PAGE_SIZE}, orderBy: {{field: CREATED_AT, direction: DESC}}) {{ "
        f"nodes {{ {_GRAPHQL_RELEASE_FIELDS} }} pageInfo {{ hasNextPage endCursor }} }} }}"
        for index, (_, _, ref) in enumerate(chunk)
    ]
    return "query { " + " ".join(parts) + " }"


def _graphql_release_batch(
    http: HttpClient,
    chunk: list[tuple[str, str, RepoRef]],
    stop: threading.Event | None = None,
) -> tuple[dict[str, tuple[RemoteRelease | None, RemoteRelease | None]], list[tuple[str, str]], bool, bool]:
    if stop is not None and stop.is_set():
        return {}, [], False, False
    query = _build_graphql_batch_query(chunk)
    try:
        payload = http.post_json(GITHUB_GRAPHQL_URL, {"query": query})
    except HttpError as exc:
        if exc.status_code == 401:
            raise
        if _is_rate_limit_error(exc):
            log.warning("GitHub GraphQL rate limit hit: %s", exc)
            return {}, [], True, False
        log.warning("GitHub GraphQL batch failed (%s); falling back to REST for %s repos", exc, len(chunk))
        return {}, [(key, canonical) for key, canonical, _ in chunk], False, False
    except Exception as exc:
        if _is_client_closed_error(exc):
            return {}, [], False, True
        log.warning("GitHub GraphQL batch failed (%s); falling back to REST for %s repos", exc, len(chunk))
        return {}, [(key, canonical) for key, canonical, _ in chunk], False, False

    if not isinstance(payload, dict):
        log.warning("Unexpected GitHub GraphQL response; falling back to REST for %s repos", len(chunk))
        return {}, [(key, canonical) for key, canonical, _ in chunk], False, False

    errors = payload.get("errors")
    alias_errors: dict[str, list[dict]] = {}
    if isinstance(errors, list):
        for err in errors:
            if not isinstance(err, dict):
                continue
            err_type = str(err.get("type") or "").upper()
            err_msg = str(err.get("message") or "")
            if err_type == "RATE_LIMITED" or "rate limit" in err_msg.lower():
                log.warning("GitHub GraphQL rate limit error: %s", err_msg)
                return {}, [], True, False
            path = err.get("path")
            if isinstance(path, list) and path and isinstance(path[0], str):
                alias_errors.setdefault(path[0], []).append(err)

    data = payload.get("data")
    if not isinstance(data, dict):
        log.warning("GitHub GraphQL response missing data; falling back to REST for %s repos", len(chunk))
        return {}, [(key, canonical) for key, canonical, _ in chunk], False, False

    results: dict[str, tuple[RemoteRelease | None, RemoteRelease | None]] = {}
    fallback_repos: list[tuple[str, str]] = []
    rate_limited = False

    for index, (key, canonical, ref) in enumerate(chunk):
        if stop is not None and stop.is_set():
            break
        alias = f"r{index}"
        repo_errors = alias_errors.get(alias, [])
        repo_data = data.get(alias)
        if repo_data is None:
            if any(str(err.get("type") or "").upper() == "NOT_FOUND" for err in repo_errors):
                log.warning("GitHub repository not found via GraphQL: %s", ref.full_path)
                continue
            fallback_repos.append((key, canonical))
            continue
        if repo_errors or not isinstance(repo_data, dict):
            fallback_repos.append((key, canonical))
            continue
        releases_conn = repo_data.get("releases")
        if not isinstance(releases_conn, dict) or not isinstance(releases_conn.get("nodes"), list):
            fallback_repos.append((key, canonical))
            continue
        nodes = [node for node in releases_conn["nodes"] if isinstance(node, dict)]
        page_info = releases_conn.get("pageInfo") if isinstance(releases_conn.get("pageInfo"), dict) else {}
        latest_node = repo_data.get("latestRelease")
        if isinstance(latest_node, dict) and not latest_node.get("isDraft"):
            latest_key = _graphql_node_key(latest_node)
            in_first_page = any(_graphql_node_key(node) == latest_key for node in nodes)
            if not in_first_page:
                latest_release, latest_incomplete = _parse_graphql_release_node(latest_node)
                if latest_incomplete or not _has_mod_file(latest_release):
                    # CREATED_AT order diverged from publication order and latestRelease cannot be installed directly.
                    fallback_repos.append((key, canonical))
                    continue
                nodes.append(latest_node)

        if _needs_more_graphql_pages(nodes, page_info):
            extra_nodes, ok, page_rate_limited = _graphql_fetch_remaining_pages(http, ref, page_info, stop)
            if page_rate_limited:
                rate_limited = True
                break
            if not ok:
                fallback_repos.append((key, canonical))
                continue
            nodes.extend(extra_nodes)

        parsed, incomplete = _parse_graphql_releases(nodes)
        if incomplete:
            log.info("GraphQL release assets truncated for %s; falling back to REST", ref.full_path)
            fallback_repos.append((key, canonical))
            continue
        results[key] = pick_latest_releases(parsed)

    return results, fallback_repos, rate_limited, False


def _graphql_node_key(node: dict) -> tuple[str, str]:
    return (str(node.get("tagName") or ""), str(node.get("url") or ""))


def _needs_more_graphql_pages(nodes: list[dict], page_info: dict) -> bool:
    if not page_info.get("hasNextPage") or not page_info.get("endCursor"):
        return False
    for node in nodes:
        if node.get("isDraft") or node.get("isPrerelease"):
            continue
        release, _ = _parse_graphql_release_node(node)
        if _has_mod_file(release):
            return False
    return True


def _graphql_fetch_remaining_pages(
    http: HttpClient,
    ref: RepoRef,
    page_info: dict,
    stop: threading.Event | None = None,
) -> tuple[list[dict], bool, bool]:
    collected: list[dict] = []
    cursor = page_info.get("endCursor")
    satisfied = False
    for _ in range(GRAPHQL_MAX_PAGES - 1):
        if not cursor or (stop is not None and stop.is_set()):
            return collected, False, False
        query = (
            f"query {{ repository(owner: {json.dumps(ref.owner)}, name: {json.dumps(ref.repo)}) {{ "
            f"releases(first: {GRAPHQL_FOLLOWUP_PAGE_SIZE}, after: {json.dumps(str(cursor))}, "
            f"orderBy: {{field: CREATED_AT, direction: DESC}}) {{ "
            f"nodes {{ {_GRAPHQL_RELEASE_FIELDS} }} pageInfo {{ hasNextPage endCursor }} }} }} }}"
        )
        try:
            payload = http.post_json(GITHUB_GRAPHQL_URL, {"query": query})
        except HttpError as exc:
            if exc.status_code == 401:
                raise
            if _is_rate_limit_error(exc):
                return collected, False, True
            return collected, False, False
        except Exception:
            return collected, False, False
        if not isinstance(payload, dict):
            return collected, False, False
        errors = payload.get("errors")
        if isinstance(errors, list) and errors:
            if any(
                str(err.get("type") or "").upper() == "RATE_LIMITED"
                or "rate limit" in str(err.get("message") or "").lower()
                for err in errors
                if isinstance(err, dict)
            ):
                return collected, False, True
            return collected, False, False
        releases_conn = ((payload.get("data") or {}).get("repository") or {}).get("releases")
        if not isinstance(releases_conn, dict) or not isinstance(releases_conn.get("nodes"), list):
            return collected, False, False
        page_nodes = [node for node in releases_conn["nodes"] if isinstance(node, dict)]
        collected.extend(page_nodes)
        next_info = releases_conn.get("pageInfo") if isinstance(releases_conn.get("pageInfo"), dict) else {}
        if not _needs_more_graphql_pages(page_nodes, next_info):
            satisfied = True
            break
        cursor = next_info.get("endCursor")
    return collected, satisfied, False


def _parse_graphql_release_node(node: dict) -> tuple[RemoteRelease, bool]:
    assets_conn = node.get("releaseAssets") if isinstance(node.get("releaseAssets"), dict) else {}
    raw_assets = assets_conn.get("nodes") if isinstance(assets_conn.get("nodes"), list) else []
    assets = [
        ReleaseAsset(
            name=str(item.get("name") or ""),
            download_url=str(item.get("downloadUrl") or ""),
            size=int(item.get("size") or 0),
        )
        for item in raw_assets
        if isinstance(item, dict) and item.get("downloadUrl")
    ]
    release = RemoteRelease(
        tag=str(node.get("tagName") or ""),
        name=str(node.get("name") or node.get("tagName") or ""),
        assets=assets,
        html_url=str(node.get("url") or ""),
        prerelease=bool(node.get("isPrerelease")),
        published_at=str(node.get("publishedAt") or ""),
    )
    assets_page_info = assets_conn.get("pageInfo") if isinstance(assets_conn.get("pageInfo"), dict) else {}
    assets_incomplete = bool(assets_page_info.get("hasNextPage")) and not _has_mod_file(release)
    return release, assets_incomplete


def _parse_graphql_releases(nodes: list[dict]) -> tuple[list[RemoteRelease], bool]:
    usable = [node for node in nodes if isinstance(node, dict) and not node.get("isDraft")]
    usable.sort(key=lambda item: str(item.get("publishedAt") or item.get("createdAt") or ""), reverse=True)
    releases: list[RemoteRelease] = []
    for node in usable:
        release, assets_incomplete = _parse_graphql_release_node(node)
        if assets_incomplete:
            return [], True
        releases.append(release)
    return releases, False


def _is_rate_limit_error(exc: HttpError) -> bool:
    if exc.status_code == 429:
        return True
    return exc.status_code == 403 and "rate limit" in str(exc).lower()


def _is_client_closed_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return "client has been closed" in text or "winerror 10038" in text


def pick_latest_releases(releases: list[RemoteRelease]) -> tuple[RemoteRelease | None, RemoteRelease | None]:
    """From ``releases``, newest first, return the release to install and a newer prerelease.

    Only releases with a .zip, .dll, .7z or .rar can be installed. The release to install is the newest stable one, or the
    newest prerelease when there is no stable one. The prerelease is the newest one published after the newest stable
    release, even one without a download, with a higher version than it, or None.
    """
    installable = [release for release in releases if _has_mod_file(release)]
    stable = next((release for release in installable if not release.prerelease), None)
    if stable is None:
        return (installable[0] if installable else None), None
    newest_stable_at = next(index for index, release in enumerate(releases) if not release.prerelease)
    floor = release_version_text(releases[newest_stable_at])
    newer = next(
        (
            release
            for release in releases[:newest_stable_at]
            if _has_mod_file(release) and is_newer(release_version_text(release), floor)
        ),
        None,
    )
    return stable, newer


def _github_release_list(http: HttpClient, ref: RepoRef, paths: AppPaths | None) -> list:
    url = f"https://api.github.com/repos/{ref.full_path}/releases?per_page=100"
    cache_path = _release_list_cache_path(paths, ref) if paths else None
    etag_path = cache_path.with_suffix(".etag") if cache_path else None
    cached = cache_path is not None and cache_path.exists() and etag_path is not None and etag_path.exists()
    etag = etag_path.read_text(encoding="utf-8").strip() if cached else None
    data, new_etag, not_modified = http.get_json(url, extra_headers=_github_accept(), etag=etag)
    if not_modified and cached:
        log.info("GitHub 304 cache hit for %s releases", ref.full_path)
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise HttpError(f"Unexpected GitHub releases payload for {ref.full_path}")
    if cache_path is not None and etag_path is not None and new_etag and not not_modified:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(data), encoding="utf-8")
        etag_path.write_text(new_etag, encoding="utf-8")
    return data


def _github_accept() -> dict[str, str]:
    return {"Accept": "application/vnd.github+json"}


def _parse_github_payload(data: dict) -> RemoteRelease:
    assets = [
        ReleaseAsset(
            name=str(item.get("name") or ""),
            download_url=str(item.get("browser_download_url") or ""),
            size=int(item.get("size") or 0),
            api_url=str(item.get("url") or ""),
        )
        for item in data.get("assets") or []
        if item.get("browser_download_url")
    ]
    return RemoteRelease(
        tag=str(data.get("tag_name") or ""),
        name=str(data.get("name") or data.get("tag_name") or ""),
        assets=assets,
        html_url=str(data.get("html_url") or ""),
        body=str(data.get("body") or ""),
        prerelease=bool(data.get("prerelease")),
        published_at=str(data.get("published_at") or ""),
    )


def _gitlab_release(http: HttpClient, ref: RepoRef, tag: str | None) -> RemoteRelease:
    project = quote(ref.full_path, safe="")
    if tag:
        url = f"https://gitlab.com/api/v4/projects/{project}/releases/{quote(tag, safe='')}"
        data, _, _ = http.get_json(url)
        if not isinstance(data, dict):
            raise HttpError("Unexpected GitLab release payload")
        return _parse_gitlab_payload(data)
    url = f"https://gitlab.com/api/v4/projects/{project}/releases"
    data, _, _ = http.get_json(url)
    if not isinstance(data, list) or not data:
        raise HttpError(f"No GitLab releases for {ref.full_path}")
    return _parse_gitlab_payload(data[0])


def _parse_gitlab_payload(data: dict) -> RemoteRelease:
    links = ((data.get("assets") or {}).get("links")) or []
    assets = [
        ReleaseAsset(
            name=str(item.get("name") or ""),
            download_url=str(item.get("direct_asset_url") or item.get("url") or ""),
        )
        for item in links
        if item.get("direct_asset_url") or item.get("url")
    ]
    return RemoteRelease(
        tag=str(data.get("tag_name") or ""),
        name=str(data.get("name") or data.get("tag_name") or ""),
        assets=assets,
        html_url=str(data.get("_links", {}).get("self") or ""),
        published_at=str(data.get("released_at") or ""),
    )


def release_version(release: RemoteRelease) -> str | None:
    return parse_mod_version(release.tag) or parse_mod_version(release.name) or version_id(release.tag)


def release_version_text(release: RemoteRelease) -> str:
    """Return the release's version as its author wrote it: the tag, or the version in its name when the tag has none."""
    if parse_mod_version(release.tag):
        return release.tag
    return version_text(release.name) or release.tag or release.name


def list_releases(
    http: HttpClient,
    repo_url: str,
    limit: int = 12,
    progress: ProgressFn | None = None,
) -> list[RemoteRelease]:
    ref = parse_repo_url(repo_url)
    if progress:
        progress(f"Listing releases for {ref.full_path}…")
    if ref.is_github:
        url = f"https://api.github.com/repos/{ref.full_path}/releases?per_page={max(1, limit)}"
        data, _, _ = http.get_json(url, extra_headers=_github_accept())
        if not isinstance(data, list):
            raise HttpError(f"Unexpected GitHub releases payload for {ref.full_path}")
        items = [item for item in data if isinstance(item, dict) and not item.get("draft")]
        return [_parse_github_payload(item) for item in items[:limit]]
    if ref.is_gitlab:
        project = quote(ref.full_path, safe="")
        url = f"https://gitlab.com/api/v4/projects/{project}/releases"
        data, _, _ = http.get_json(url)
        if not isinstance(data, list):
            raise HttpError(f"Unexpected GitLab releases payload for {ref.full_path}")
        return [_parse_gitlab_payload(item) for item in data[:limit] if isinstance(item, dict)]
    raise ValueError(f"Unsupported repo: {repo_url}")


def fetch_readme(http: HttpClient, repo_url: str, progress: ProgressFn | None = None) -> str:
    ref = parse_repo_url(repo_url)
    if progress:
        progress(f"Fetching README for {ref.full_path}…")
    if ref.is_github:
        url = f"https://api.github.com/repos/{ref.full_path}/readme"
        raw = http.get_bytes(url, extra_headers={"Accept": "application/vnd.github.raw"})
        return _decode_readme(raw)
    if ref.is_gitlab:
        project = quote(ref.full_path, safe="")
        last_error: Exception | None = None
        for name in ("README.md", "readme.md", "README", "README.rst"):
            url = (
                f"https://gitlab.com/api/v4/projects/{project}/repository/files/"
                f"{quote(name, safe='.')}/raw"
            )
            try:
                return _decode_readme(http.get_bytes(url))
            except HttpError as exc:
                last_error = exc
        raise last_error or HttpError(f"No README found for {ref.full_path}")
    raise ValueError(f"Unsupported repo: {repo_url}")


def _decode_readme(raw: bytes) -> str:
    text = raw.decode("utf-8", errors="replace").replace("\x00", "")
    stripped = text.lstrip()
    if stripped.startswith("{") and '"content"' in stripped[:400]:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict) and payload.get("encoding") == "base64" and payload.get("content"):
            decoded = base64.b64decode(payload["content"])
            text = decoded.decode("utf-8", errors="replace").replace("\x00", "")
    if len(text) > 400_000:
        return text[:400_000] + "\n\n…(truncated)"
    return text


def _etag_path(paths: AppPaths, ref: RepoRef) -> Path:
    key = ref.full_path.replace("/", "_")
    return paths.etag_dir / f"{key}.etag"


def _release_cache_path(paths: AppPaths, ref: RepoRef) -> Path:
    key = ref.full_path.replace("/", "_")
    return paths.etag_dir / f"{key}.release.json"


def _release_list_cache_path(paths: AppPaths, ref: RepoRef) -> Path:
    key = ref.full_path.replace("/", "_")
    return paths.etag_dir / f"{key}.releases.json"


def cached_release_date(paths: AppPaths, repo: str, version: str) -> str:
    """Recover dates for catalogs saved before update scans retained publication times."""
    try:
        ref = parse_repo_url(repo)
    except ValueError:
        return ""
    if not ref.is_github:
        return ""
    wanted = version_id(version)
    if not wanted:
        return ""
    for cache in (_release_cache_path(paths, ref), _release_list_cache_path(paths, ref)):
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for item in data if isinstance(data, list) else [data]:
            if not isinstance(item, dict) or not item.get("published_at") or item.get("draft"):
                continue
            release = RemoteRelease(str(item.get("tag_name") or ""), str(item.get("name") or ""), [])
            if version_id(release_version_text(release)) == wanted:
                return str(item["published_at"])
    return ""


def release_download_size(
    release: RemoteRelease | None,
    guid: str,
    repo: str,
    extra_hints: Iterable[str] = (),
) -> int:
    """Return the byte size of the release asset Mod Sync would download, or 0 when unavailable."""
    if release is None or not release.assets:
        return 0
    try:
        repo_name = parse_repo_url(repo).repo
    except ValueError:
        repo_name = (repo or "").rstrip("/").split("/")[-1]
    try:
        asset = pick_release_asset(release.assets, guid, repo_name, extra_hints=tuple(extra_hints))
    except FileNotFoundError:
        return 0
    size = int(asset.size or 0)
    return size if size > 0 else 0


def cached_release_size(
    paths: AppPaths,
    repo: str,
    version: str,
    guid: str,
    extra_hints: Iterable[str] = (),
) -> int:
    """Recover download sizes from local release caches or the cached release index."""
    try:
        canonical = canonicalize_repo_url(repo)
        ref = parse_repo_url(canonical)
    except ValueError:
        return 0
    wanted = version_id(version)
    if not wanted:
        return 0
    hints = tuple(extra_hints)
    if ref.is_github:
        for cache in (_release_cache_path(paths, ref), _release_list_cache_path(paths, ref)):
            try:
                data = json.loads(cache.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for item in data if isinstance(data, list) else [data]:
                if not isinstance(item, dict) or item.get("draft"):
                    continue
                release = _parse_github_payload(item)
                if version_id(release_version_text(release)) == wanted:
                    size = release_download_size(release, guid, canonical, hints)
                    if size > 0:
                        return size
    if paths.release_index_file.is_file():
        try:
            index = json.loads(paths.release_index_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            index = None
        repos = index.get("repos") if isinstance(index, dict) else None
        entry = repos.get(canonical.lower()) if isinstance(repos, dict) else None
        if isinstance(entry, dict):
            from sailwind_mod_sync.catalog.release_index import deserialize_release

            for slot in ("stable", "prerelease"):
                release = deserialize_release(entry.get(slot))
                if release is not None and version_id(release_version_text(release)) == wanted:
                    size = release_download_size(release, guid, canonical, hints)
                    if size > 0:
                        return size
    return 0
