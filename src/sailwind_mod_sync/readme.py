"""Fetch a mod's README as GitHub renders it, with its images, for the README panel."""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from html import escape, unescape
from urllib.parse import urljoin

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from sailwind_mod_sync.catalog.github import fetch_readme, parse_repo_url
from sailwind_mod_sync.http_util import HttpClient, HttpError

log = logging.getLogger(__name__)

IMAGE_WORKERS = 6
# Wider images are scaled down when decoded; the panel never needs more.
MAX_IMAGE_WIDTH = 1400

_IMG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_HREF_RE = re.compile(r"""(<a\b[^>]*?\shref\s*=\s*)("[^"]*"|'[^']*')""", re.IGNORECASE)
_ATTR_TEMPLATE = r"""\s{name}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))"""


@dataclass
class ImageRef:
    url: str
    alt: str
    # Percent of the panel width, when the README asks for one ("32%" galleries).
    percent: float | None
    # Pixel width the README asks for, if any.
    width: int | None


@dataclass
class ReadmePage:
    """GitHub's rendered HTML with each image tag swapped for a NUL-delimited index marker."""

    html: str = ""
    markdown: str = ""
    images: list[ImageRef] = field(default_factory=list)
    loaded: dict[str, QImage] = field(default_factory=dict)
    # Images whose download failed. One that downloaded but can't be decoded isn't
    # listed: fetching it again would give the same bytes.
    failed: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        """False when an image failed to download, so the page is fetched again next time."""
        return not self.failed


def fetch_readme_page(http: HttpClient, repo_url: str) -> ReadmePage | None:
    """The repository's README, or None when it has none."""
    ref = parse_repo_url(repo_url)
    if not ref.is_github:
        return ReadmePage(markdown=fetch_readme(http, repo_url))
    try:
        raw = http.get_bytes(
            f"https://api.github.com/repos/{ref.full_path}/readme",
            extra_headers={"Accept": "application/vnd.github.html"},
        )
    except HttpError as exc:
        if exc.status_code == 404:
            return None
        raise
    page = prepare_html(raw.decode("utf-8", errors="replace"), ref.full_path)
    page.loaded, page.failed = _download_images(http, page.images)
    return page


def prepare_html(html: str, full_path: str) -> ReadmePage:
    """Point relative images and links at the repository and mark where each image goes."""
    raw_base = f"https://raw.githubusercontent.com/{full_path}/HEAD/"
    blob_base = f"https://github.com/{full_path}/blob/HEAD/"
    images: list[ImageRef] = []

    def image(match: re.Match[str]) -> str:
        tag = match.group(0)
        src = unescape(_attr(tag, "src") or "")
        if not src:
            return ""
        width = (_attr(tag, "width") or "").strip()
        percent = None
        pixels = None
        if width.endswith("%"):
            try:
                percent = float(width[:-1])
            except ValueError:
                percent = None
        elif width.isdigit():
            pixels = int(width)
        images.append(ImageRef(urljoin(raw_base, src), unescape(_attr(tag, "alt") or ""), percent, pixels))
        return f"\x00{len(images) - 1}\x00"

    def link(match: re.Match[str]) -> str:
        quoted = match.group(2)
        href = unescape(quoted[1:-1])
        if href.startswith("#") or re.match(r"^[a-z][a-z0-9+.-]*:", href, re.IGNORECASE):
            return match.group(0)
        return f'{match.group(1)}"{escape(urljoin(blob_base, href))}"'

    html = _IMG_RE.sub(image, html)
    html = _HREF_RE.sub(link, html)
    return ReadmePage(html=html, images=images)


def image_resource(index: int) -> str:
    """Name the panel registers image ``index`` under, so long signed URLs never need to match."""
    return f"readme-img:{index}"


def layout_html(page: ReadmePage, available: int) -> str:
    """The page's HTML with every image sized for a panel ``available`` pixels wide."""

    def place(match: re.Match[str]) -> str:
        index = int(match.group(1))
        ref = page.images[index]
        image = page.loaded.get(ref.url)
        if image is None or image.isNull() or image.width() <= 0:
            return f"[{escape(ref.alt or 'image')}]"
        if ref.percent is not None:
            width = available * min(ref.percent, 100.0) / 100.0
        else:
            width = min(ref.width or image.width(), available)
        width = max(1, int(width))
        height = max(1, round(image.height() * width / image.width()))
        return f'<img src="{image_resource(index)}" width="{width}" height="{height}">'

    return re.sub(r"\x00(\d+)\x00", place, page.html)


def _download_images(http: HttpClient, images: list[ImageRef]) -> tuple[dict[str, QImage], list[str]]:
    """(decoded images by URL, URLs whose download failed)"""
    urls = list(dict.fromkeys(ref.url for ref in images))

    def load(url: str) -> tuple[str, QImage | None, bool]:
        try:
            data = http.get_bytes(url)
        except Exception as exc:
            log.info("Could not download README image %s: %s", url, exc)
            return url, None, True
        image = QImage()
        image.loadFromData(data)
        if image.isNull():
            log.info("README image %s is in a format this app can't show", url)
            return url, None, False
        if image.width() > MAX_IMAGE_WIDTH:
            image = image.scaledToWidth(MAX_IMAGE_WIDTH, Qt.TransformationMode.SmoothTransformation)
        return url, image, False

    if not urls:
        return {}, []
    loaded: dict[str, QImage] = {}
    failed: list[str] = []
    with ThreadPoolExecutor(min(IMAGE_WORKERS, len(urls))) as pool:
        for url, image, download_failed in pool.map(load, urls):
            if image is not None:
                loaded[url] = image
            elif download_failed:
                failed.append(url)
    return loaded, failed


def _attr(tag: str, name: str) -> str | None:
    match = re.search(_ATTR_TEMPLATE.format(name=name), tag, re.IGNORECASE)
    if not match:
        return None
    return next(group for group in match.groups() if group is not None)
