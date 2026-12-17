"""ATS adapter registry and URL fingerprinting (CLAUDE.md §7.1).

``fingerprint_url`` reads one URL; ``find_boards`` reads a whole page or posting, where the board
shows up as a link, an iframe or the ATS's embed script.
"""

from __future__ import annotations

import html
import re
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

from finder.crawl.fetcher import Fetcher
from finder.seeds import AtsName
from finder.sources.ashby import AshbyAdapter
from finder.sources.base import BaseAtsAdapter
from finder.sources.greenhouse import GreenhouseAdapter
from finder.sources.lever import LeverAdapter

ADAPTERS: dict[AtsName, type[BaseAtsAdapter]] = {
    "greenhouse": GreenhouseAdapter,
    "lever": LeverAdapter,
    "ashby": AshbyAdapter,
}

_SLUG = r"(?P<slug>[A-Za-z0-9][A-Za-z0-9._-]*)"
_URL_PATTERNS: list[tuple[AtsName, re.Pattern[str]]] = [
    ("greenhouse", re.compile(rf"^(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?:embed/)?{_SLUG}")),
    ("greenhouse", re.compile(rf"^boards-api\.greenhouse\.io/v1/boards/{_SLUG}")),
    ("lever", re.compile(rf"^jobs(?:\.eu)?\.lever\.co/{_SLUG}")),
    ("lever", re.compile(rf"^api(?:\.eu)?\.lever\.co/v0/postings/{_SLUG}")),
    ("ashby", re.compile(rf"^jobs\.ashbyhq\.com/{_SLUG}")),
    ("ashby", re.compile(rf"^api\.ashbyhq\.com/posting-api/job-board/{_SLUG}")),
]
_NOT_SLUGS = frozenset({"embed", "v1", "jobs", "job_board", "js"})


def make_adapter(
    ats: AtsName, fetcher: Fetcher, *, clock: Callable[[], datetime] | None = None
) -> BaseAtsAdapter:
    return ADAPTERS[ats](fetcher, clock=clock)


def fingerprint_url(url: str) -> tuple[AtsName, str] | None:
    """``https://jobs.lever.co/acme/123`` → ``("lever", "acme")``; ``None`` if not an ATS URL."""
    parts = urlsplit(url if "://" in url else f"https://{url}")
    host_path = f"{(parts.hostname or '').lower()}{parts.path}"
    # Greenhouse embed: boards.greenhouse.io/embed/job_board?for=acme
    if host_path.startswith(("boards.greenhouse.io/embed/", "job-boards.greenhouse.io/embed/")):
        slug = parse_qs(parts.query).get("for", [None])[0]
        return ("greenhouse", slug) if slug else None
    for ats, pattern in _URL_PATTERNS:
        m = pattern.match(host_path)
        if m and m.group("slug").lower() not in _NOT_SLUGS:
            return ats, m.group("slug")
    return None


# The URL as it appears in HTML, JSON ("https:\\/\\/jobs.lever.co\\/acme") or entity-escaped HTML.
_ATS_URL = re.compile(
    r"(?:[\w-]+\.)*(?:greenhouse\.io|lever\.co|ashbyhq\.com)/[^\s\"'<>\\)\]|]*", re.IGNORECASE
)


def find_boards(text: str) -> Counter[tuple[AtsName, str]]:
    """Boards whose URL appears in ``text`` (HTML or plain), with how often."""
    plain = html.unescape(text.replace("\\/", "/").replace("&#x2F;", "/"))
    found: Counter[tuple[AtsName, str]] = Counter()
    for m in _ATS_URL.finditer(plain):
        board = fingerprint_url(m.group(0).rstrip(".,;:"))
        if board is not None:
            found[board] += 1
    return found
