"""Generate the shared release-index.json from ModList catalogs using batched GraphQL queries.

Usage:
    python scripts/build_release_index.py --output release-index.json [--previous prev/release-index.json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from sailwind_mod_sync.catalog.github import batch_latest_releases, canonicalize_repo_url
from sailwind_mod_sync.catalog.release_index import merge_release_index
from sailwind_mod_sync.constants import GITHUB_RAW_MODLIST, JSDELIVR_MODLIST
from sailwind_mod_sync.http_util import HttpClient, HttpError


def _load_json_list(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def _fetch_mvc_modlist(http: HttpClient) -> tuple[list[dict], bool]:
    for url in (GITHUB_RAW_MODLIST, JSDELIVR_MODLIST):
        try:
            data, _, _ = http.get_json(url)
        except HttpError:
            continue
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)], True
    return [], False


def _collect_repos(entries: list[dict]) -> list[str]:
    repos: list[str] = []
    seen: set[str] = set()
    for item in entries:
        raw = str(item.get("repo") or "").strip()
        if not raw:
            continue
        try:
            canon = canonicalize_repo_url(raw)
        except ValueError:
            continue
        key = canon.lower()
        if key not in seen:
            seen.add(key)
            repos.append(canon)
    return repos


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, required=True, help="path to write release-index.json")
    parser.add_argument("--previous", type=Path, default=None, help="optional previous release-index.json to merge")
    parser.add_argument("--modlist", type=Path, default=REPO_ROOT / "catalog" / "ModList.json")
    parser.add_argument("--skip-mvc", action="store_true", help="skip fetching ModVersionChecker ModList.json")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    previous = None
    if args.previous and args.previous.is_file():
        try:
            previous = json.loads(args.previous.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            previous = None

    http = HttpClient(token)
    try:
        entries = _load_json_list(args.modlist)
        mvc_ok = True
        if not args.skip_mvc:
            mvc_entries, mvc_ok = _fetch_mvc_modlist(http)
            entries.extend(mvc_entries)
        repos = _collect_repos(entries)
        scanned = batch_latest_releases(http, repos)
    finally:
        http.close()

    index = merge_release_index(previous, scanned, repos, prune_removed=mvc_ok)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote {len(index['repos'])} repo(s) to {args.output} ({len(scanned)} refreshed live)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
