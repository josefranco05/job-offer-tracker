"""URL input (milestone 7): the posting's own web page, read under the shared crawling rules.

A URL the finder already stored is read from the database instead, with its offer ID, so the CV is
linked to the offer. Otherwise the page is fetched once through ``web.fetch`` (robots.txt,
blocklist, rate limit and blocked hosts apply) and read like the finder reads a posting page:
JSON-LD or microdata, then the page's own title and text, then the LLM.
"""

from __future__ import annotations

import dataclasses
import logging

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from db.engine import session_scope
from db.models import OfferRow
from llm.base import LLMProvider
from schemas.normalize import canonicalize_url, clean_whitespace, html_to_text
from tailor.offer import Posting, PostingError, posting_from_row
from web.config import FetchSettings
from web.extract.llm import extract_with_llm
from web.extract.microdata import page_title
from web.extract.structured import structured_postings
from web.fetch.factory import open_fetcher
from web.fetch.fetcher import Fetcher, FetchError
from web.page import Page

log = logging.getLogger(__name__)

# Less text than this is a teaser or a page that needs JavaScript, not a posting to tailor for.
MIN_DESCRIPTION_CHARS = 200


async def posting_by_url(session: AsyncSession, url: str) -> Posting | None:
    """The stored offer at ``url``, if the finder already has it. Tracking parameters don't
    count."""
    row = await session.scalar(
        select(OfferRow)
        .where(or_(OfferRow.canonical_url == canonicalize_url(url), OfferRow.source_url == url))
        .order_by(OfferRow.last_seen.desc())
        .limit(1)
    )
    return None if row is None else posting_from_row(row)


def posting_from_page(page: Page, *, company: str | None, title: str | None) -> Posting | None:
    """The posting on a fetched page, from its markup and text. ``None`` when the page doesn't say
    enough on its own (the LLM may still read it). ``company`` and ``title`` override the page."""
    _, postings = structured_postings(page)
    if len(postings) > 1:
        # Several JobPostings: a listing, unless one of them is this very page.
        here = canonicalize_url(page.url)
        postings = [p for p in postings if canonicalize_url(p.raw.url) == here]
        if len(postings) != 1:
            raise PostingError("that page lists several jobs; give the URL of one of them")
    raw = postings[0].raw if postings else None
    description = ""
    if raw is not None:
        description = clean_whitespace(raw.description_text or "") or html_to_text(
            raw.description_html
        )
    if len(description) < MIN_DESCRIPTION_CHARS:
        # Some sites put only a teaser in the markup; the page itself has the rest.
        description = max(description, page.main_text, key=len)
    # DECISION: no company from og:site_name or the domain: on ATS-hosted pages that's the ATS's
    # name. Without a hiring organization in the markup (or --company), the LLM reads the page.
    found_company = clean_whitespace(company or (raw.company if raw else ""))
    found_title = clean_whitespace(
        title or (raw.title if raw else "") or page_title(page, company) or ""
    )
    if not found_company or not found_title or len(description) < MIN_DESCRIPTION_CHARS:
        return None
    return Posting(None, found_company, found_title, description, url=page.url)


async def read_posting(
    url: str,
    *,
    fetcher: Fetcher,
    llm: LLMProvider | None,
    company: str | None = None,
    title: str | None = None,
) -> Posting:
    """Fetch ``url`` under the crawling rules and read the posting on it: markup first, then
    the page's own text, then the LLM (purpose ``extract``)."""
    try:
        response = await fetcher.get(url)
    except FetchError as exc:
        log.info("posting not fetched", extra={"reason": exc.reason, "url": url})
        raise PostingError(
            f"couldn't fetch {url} ({exc.reason}). Paste the posting into a file and use --file."
        ) from exc
    if response.status_code != 200:  # noqa: PLR2004
        raise PostingError(f"{url} answered HTTP {response.status_code}")
    if "html" not in response.headers.get("content-type", "text/html"):
        raise PostingError(f"{url} isn't a web page; paste the posting into a file and use --file")
    page = Page(str(response.url), response.text)
    found = posting_from_page(page, company=company, title=title)
    if found is None and llm is not None:
        raw = await extract_with_llm(page, llm, company=company)
        if raw is not None:
            found = Posting(
                None,
                clean_whitespace(company or raw.company),
                clean_whitespace(title or raw.title),
                raw.description_text or "",
                url=page.url,
            )
    if found is None or len(found.description) < MIN_DESCRIPTION_CHARS:
        log.info("posting not read", extra={"reason": "no_posting_on_page", "url": url})
        raise PostingError(
            f"couldn't read a job posting at {url}. If the page needs JavaScript, paste its text "
            "into a file and use --file (with --company if the page doesn't name it)."
        )
    return found


async def posting_from_url(
    url: str,
    *,
    engine: AsyncEngine,
    fetch_settings: FetchSettings,
    llm: LLMProvider | None,
    company: str | None = None,
    title: str | None = None,
) -> Posting:
    """A stored offer if the finder has this URL, else the page itself. Hosts the fetcher has
    blocked, or that robots.txt forbids, are refused here as everywhere else."""
    async with session_scope(engine) as session:
        stored = await posting_by_url(session, url)
    if stored is not None:
        return dataclasses.replace(
            stored, company=company or stored.company, title=title or stored.title
        )
    # One page: a single connection is plenty, and politeness costs nothing here.
    async with open_fetcher(fetch_settings, engine=engine, max_connections=1) as fetcher:
        return await read_posting(url, fetcher=fetcher, llm=llm, company=company, title=title)
