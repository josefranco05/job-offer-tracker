"""Source adapter protocol and the shared ATS-record → ``Offer`` builder."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, ClassVar, Protocol

import httpx
from pydantic import ValidationError

from finder.crawl.fetcher import Fetcher, FetchError
from finder.dedupe import offer_id
from finder.models.offer import Eligibility, ExtractionMethod, Offer, Salary, SourceType
from finder.normalize import (
    canonicalize_url,
    clean_whitespace,
    company_domain_from_url,
    html_to_text,
    infer_remote_type,
    normalize_employment_type,
    normalize_title,
    parse_salary_text,
)

log = logging.getLogger(__name__)

Clock = Callable[[], datetime]

# DECISION: ATS adapters don't decide eligibility; that's the eligibility stage (§7.6), which
# reads the structured location/remote fields kept on the offer. Until it runs, every offer is
# `unknown` with zero confidence, so nothing reaches the default `show` view unvetted.
UNCLASSIFIED = Eligibility(
    verdict="unknown", confidence=0.0, regions=[], evidence=None, method="ats"
)


class SourceError(Exception):
    def __init__(self, ats: str, slug: str, reason: str, status: int | None = None) -> None:
        super().__init__(f"{ats}:{slug}: {reason}" + (f" (HTTP {status})" if status else ""))
        self.ats = ats
        self.slug = slug
        self.reason = reason
        self.status = status


class BoardNotFoundError(SourceError):
    """The board slug doesn't exist (404). Usually a typo in seeds.yaml."""


@dataclass(frozen=True)
class BoardContext:
    """What the adapter knows about the board besides the feed itself (from seeds.yaml)."""

    slug: str
    company: str | None = None
    company_domain: str | None = None


class SourceAdapter(Protocol):
    name: ClassVar[str]

    async def fetch_offers(self, slug: str, *, context: BoardContext | None = None) -> list[Offer]:
        """Fetch every open posting on the board, normalized into ``Offer``s."""
        ...


@dataclass
class RawPosting:
    """ATS fields after adapter-specific unpacking, before normalization."""

    url: str
    title: str
    company: str
    description_html: str | None = None
    description_text: str | None = None
    apply_url: str | None = None
    location_raw: str | None = None
    remote_hint: str | None = None
    employment_type: str | None = None
    salary: Salary | None = None
    salary_text: str | None = None
    date_posted: datetime | None = None
    company_domain: str | None = None


def build_offer(
    raw: RawPosting,
    *,
    now: datetime,
    ats: str | None = None,
    feed: str | None = None,
    crawl_method: ExtractionMethod | None = None,
) -> Offer:
    """Normalize a posting from an ATS board (``ats``), a job feed (``feed``) or a crawled page
    (``crawl_method``: how it was extracted)."""
    source_type: SourceType = "crawl" if crawl_method else "feed" if feed else "ats_api"
    canonical = canonicalize_url(raw.url)
    title = clean_whitespace(raw.title)
    title_normalized, seniority = normalize_title(title)
    text = clean_whitespace(raw.description_text or "") or html_to_text(raw.description_html)
    salary = raw.salary or parse_salary_text(raw.salary_text) or parse_salary_text(text)
    return Offer(
        id=offer_id(canonical),
        source_url=raw.url,
        canonical_url=canonical,
        apply_url=raw.apply_url,
        source_type=source_type,
        ats=ats,
        feed=feed,
        company=clean_whitespace(raw.company),
        # DECISION: feed offers have no company domain, not even when the feed gives one. The dedupe
        # fingerprint prefers the domain over the name, so a job listed on two feeds would only
        # collapse if both gave it.
        # A crawled page may be a job board, so there only the extractor knows the company's domain.
        company_domain=raw.company_domain
        if source_type == "crawl"
        else None
        if feed
        else raw.company_domain or company_domain_from_url(raw.url),
        title=title,
        title_normalized=title_normalized,
        seniority=seniority,
        description_text=text,
        description_html=raw.description_html,
        location_raw=raw.location_raw,
        remote_type=infer_remote_type(raw.remote_hint, raw.location_raw, title),
        employment_type=normalize_employment_type(raw.employment_type),
        salary=salary,
        date_posted=raw.date_posted,
        first_seen=now,
        last_seen=now,
        status="open",
        extraction_method=crawl_method or ("feed" if feed else "ats"),
        eligibility=UNCLASSIFIED,
    )


def company_label(context: BoardContext) -> str:
    """Seeded company name, or the slug made readable (``acme-labs`` → ``Acme Labs``)."""
    if context.company:
        return context.company
    return context.slug.replace("-", " ").replace("_", " ").title()


class BaseSource:
    """Shared plumbing: fetch through the polite fetcher, map records, skip bad ones.

    ``slug`` identifies the board in logs and errors; feeds have none and pass "".
    """

    name: ClassVar[str]

    def __init__(self, fetcher: Fetcher, *, clock: Clock | None = None) -> None:
        self._fetcher = fetcher
        self._clock = clock or (lambda: datetime.now(UTC))

    def _build(self, raw: RawPosting, now: datetime) -> Offer:
        raise NotImplementedError

    async def _get(self, slug: str, url: str, *, accept: str) -> httpx.Response:
        try:
            resp = await self._fetcher.get(url, headers={"Accept": accept})
        except FetchError as exc:
            raise SourceError(self.name, slug, exc.reason, exc.status) from exc
        if resp.status_code != httpx.codes.OK:
            raise SourceError(self.name, slug, "http_error", resp.status_code)
        return resp

    async def _get_json(self, slug: str, url: str) -> Any:
        resp = await self._get(slug, url, accept="application/json")
        try:
            return resp.json()
        except ValueError as exc:
            raise SourceError(self.name, slug, "invalid_json") from exc

    def _build_all(
        self, slug: str, records: list[Any], to_raw: Callable[[Any], RawPosting | None]
    ) -> list[Offer]:
        now = self._clock()
        offers: list[Offer] = []
        for record in records:
            try:
                raw = to_raw(record)
                if raw is not None:
                    offers.append(self._build(raw, now))
            except (KeyError, TypeError, ValueError, ValidationError) as exc:
                record_id = record.get("id") if isinstance(record, dict) else None
                log.warning(
                    "skip",
                    extra={
                        "reason": "bad_record",
                        "source": self.name,
                        "slug": slug,
                        "record_id": record_id,
                        "error": repr(exc),
                    },
                )
        return offers


class BaseAtsAdapter(BaseSource):
    def _build(self, raw: RawPosting, now: datetime) -> Offer:
        return build_offer(raw, ats=self.name, now=now)

    async def fetch_offers(self, slug: str, *, context: BoardContext | None = None) -> list[Offer]:
        raise NotImplementedError

    async def _get(self, slug: str, url: str, *, accept: str) -> httpx.Response:
        try:
            return await super()._get(slug, url, accept=accept)
        except SourceError as exc:
            if exc.status == httpx.codes.NOT_FOUND:
                raise BoardNotFoundError(self.name, slug, "board_not_found", exc.status) from exc
            raise
