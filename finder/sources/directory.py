"""Directory of remote companies: github.com/remoteintech/remote-jobs (ISC license).

One Markdown file per company under ``src/companies/``, with front matter: ``title``, ``website``,
``careers_url`` (often missing) and ``region`` (``worldwide``, ``americas``, ``americas-europe``,
``europe``, ``asia-pacific``, ``other``). The repository is downloaded as one archive, so reading
~900 companies costs a single request.
"""

from __future__ import annotations

import io
import logging
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass

import httpx
import yaml

from finder.crawl.fetcher import Fetcher, FetchError
from finder.normalize import normalize_domain
from finder.seeds import SeedError, validate_domain
from finder.sources.base import SourceError

log = logging.getLogger(__name__)

NAME = "remoteintech"
ARCHIVE = "https://codeload.github.com/remoteintech/remote-jobs/tar.gz/refs/heads/main"
# DECISION: regions that can't include Colombia are left out, and so is "other" (usually one
# country). Those companies would cost hundreds of requests for offers the owner can't apply to.
OPEN_REGIONS = frozenset({"worldwide", "americas", "americas-europe"})
MAX_FILE_BYTES = 200_000


@dataclass(frozen=True)
class DirectoryCompany:
    name: str
    domain: str
    careers_url: str | None


def parse_company(markdown: str) -> DirectoryCompany | None:
    """``None`` when the company doesn't hire in an open region or has no usable website."""
    parts = markdown.split("---", 2)
    if len(parts) < 3 or parts[0].strip():  # noqa: PLR2004
        return None
    try:
        meta = yaml.safe_load(parts[1])
    except yaml.YAMLError:
        return None
    if not isinstance(meta, dict) or meta.get("region") not in OPEN_REGIONS:
        return None
    try:
        domain = validate_domain(normalize_domain(str(meta.get("website") or "")) or "")
    except SeedError:
        return None
    careers = str(meta.get("careers_url") or "")
    return DirectoryCompany(
        name=str(meta.get("title") or domain),
        domain=domain,
        careers_url=careers if careers.startswith(("https://", "http://")) else None,
    )


def _files(archive: bytes) -> Iterator[str]:
    # Members are only read into memory, never extracted to disk.
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar:
            wanted = "/src/companies/" in member.name and member.name.endswith(".md")
            if not wanted or not member.isfile() or member.size > MAX_FILE_BYTES:
                continue
            handle = tar.extractfile(member)
            if handle is not None:
                yield handle.read().decode("utf-8", errors="replace")


def parse_archive(archive: bytes) -> list[DirectoryCompany]:
    companies = [c for text in _files(archive) if (c := parse_company(text)) is not None]
    return list({c.domain: c for c in companies}.values())


async def fetch_directory(fetcher: Fetcher) -> list[DirectoryCompany]:
    try:
        resp = await fetcher.get(ARCHIVE)
    except FetchError as exc:
        raise SourceError("directory", NAME, exc.reason, exc.status) from exc
    if resp.status_code != httpx.codes.OK:
        raise SourceError("directory", NAME, "http_error", resp.status_code)
    try:
        companies = parse_archive(resp.content)
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise SourceError("directory", NAME, "invalid_archive") from exc
    if not companies:
        raise SourceError("directory", NAME, "unexpected_payload")
    log.info("directory loaded", extra={"companies": len(companies)})
    return companies
