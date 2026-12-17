"""Extraction cascade for crawled pages (CLAUDE.md §7.5): JSON-LD → microdata / OpenGraph → LLM.

The ATS step comes earlier: a page that embeds an ATS goes to that ATS's adapter (see
``finder/crawl/crawler.py``). The first extractor that yields a title, a company and a description
wins, and is recorded in ``extraction_method``.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urljoin

from pydantic import ValidationError

from finder.crawl.discovery import is_posting_url, same_site
from finder.crawl.page import Page
from finder.eligibility.classifier import StructuredLocation
from finder.extract.jsonld import StructuredPosting, extract_jsonld
from finder.extract.llm import extract_with_llm
from finder.extract.microdata import extract_microdata, page_location, page_title
from finder.llm.base import LLMProvider
from finder.models.offer import ExtractionMethod, Offer
from finder.normalize import canonicalize_url, normalize_company
from finder.sources.base import RawPosting, build_offer

log = logging.getLogger(__name__)

MIN_DESCRIPTION_CHARS = 100


@dataclass(frozen=True)
class Site:
    """The company website being crawled."""

    domain: str
    company: str | None = None

    @property
    def label(self) -> str:
        return self.company or self.domain.split(".")[0].replace("-", " ").title()


@dataclass(frozen=True)
class Extracted:
    offer: Offer
    location: StructuredLocation | None  # for the eligibility stage
    expired: bool = False


def structured_postings(page: Page) -> tuple[ExtractionMethod, list[StructuredPosting]]:
    if found := extract_jsonld(page):
        return "jsonld", found
    return "microdata", extract_microdata(page)


def _squash(name: str) -> str:
    return "".join(ch for ch in normalize_company(name) if ch.isalnum())


def _with_company(raw: RawPosting, site: Site) -> RawPosting:
    """Fill in the company. The site's domain is only the employer's if the site is its own, not a
    job board's."""
    if not raw.company:
        return dataclasses.replace(raw, company=site.label, company_domain=site.domain)
    name, label = _squash(raw.company), _squash(site.domain.split(".")[0])
    own = bool(name) and (name in label or label in name or name == _squash(site.label))
    if own or (raw.company_domain and same_site(raw.company_domain, site.domain)):
        return dataclasses.replace(raw, company_domain=site.domain)
    return raw


def _build(
    raw: RawPosting,
    site: Site,
    *,
    method: ExtractionMethod,
    now: datetime,
    location: StructuredLocation | None = None,
    expired: bool = False,
) -> Extracted | None:
    """``None`` unless the posting has a title, a company and a description."""
    try:
        offer = build_offer(_with_company(raw, site), now=now, crawl_method=method)
    except (ValidationError, ValueError) as exc:
        log.warning("skip", extra={"reason": "bad_record", "url": raw.url, "error": repr(exc)})
        return None
    if not offer.title or len(offer.description_text) < MIN_DESCRIPTION_CHARS:
        return None
    return Extracted(offer, location, expired)


def _own_url(page: Page, site: Site) -> str:
    """``rel=canonical`` if it's a job page too; on some sites every page names the homepage."""
    canonical = urljoin(page.url, page.canonical_link) if page.canonical_link else ""
    usable = same_site(canonical, site.domain) and is_posting_url(canonical)
    return canonical if usable else page.url


async def extract_page(
    page: Page,
    site: Site,
    *,
    requested_url: str,
    link_text: str | None = None,
    method: ExtractionMethod,
    postings: Sequence[StructuredPosting],
    is_posting: bool,
    now: datetime,
    llm: LLMProvider | None = None,
) -> list[Extracted]:
    """Offers on a page. ``postings`` (from ``structured_postings``) may be several on a listing.

    ``requested_url`` becomes the ``source_url`` of a posting page, so later crawls recognize it.
    ``link_text`` is what a listing called it, often with the location.
    """
    single = is_posting and len(postings) == 1
    found: list[Extracted] = []
    for posting in postings:
        raw = posting.raw
        if single:
            # Merge what the markup lacks from the page itself.
            raw = dataclasses.replace(
                raw,
                # Not the JobPosting's own url: many sites put their homepage there.
                url=_own_url(page, site),
                title=raw.title or page_title(page, site.company) or "",
                description_html=raw.description_html or page.main_html,
            )
        elif canonicalize_url(raw.url) == canonicalize_url(page.url):
            continue  # no page of its own; its link, if any, will be crawled
        built = _build(
            raw,
            site,
            method=method,
            now=now,
            location=posting.location,
            expired=posting.expired(now),
        )
        if built is not None:
            found.append(_with_source(built, requested_url) if single else built)
    if found or not is_posting:
        return found

    title = page_title(page, site.company)
    if title and page.main_html:
        raw = RawPosting(
            url=_own_url(page, site),
            title=title,
            company="",
            description_html=page.main_html,
            location_raw=page_location(page, title, link_text),
        )
        if (built := _build(raw, site, method="microdata", now=now)) is not None:
            return [_with_source(built, requested_url)]
    llm_raw = await extract_with_llm(page, llm, company=site.company)
    if llm_raw is None:
        return []
    built = _build(llm_raw, site, method="llm", now=now)
    return [_with_source(built, requested_url)] if built is not None else []


def _with_source(extracted: Extracted, url: str) -> Extracted:
    offer = extracted.offer.model_copy(update={"source_url": url})
    return dataclasses.replace(extracted, offer=offer)
