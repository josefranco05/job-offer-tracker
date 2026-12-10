"""ATS adapter registry and URL fingerprinting (CLAUDE.md §7.1).

HTML fingerprinting (embedded widget scripts on crawled career pages) arrives with the crawler in
milestone 4; URL fingerprinting is here already so ``seed add`` accepts board URLs.
"""

from __future__ import annotations

import re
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
