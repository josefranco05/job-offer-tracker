"""URL input (milestone 7): a posting read from its page under the shared crawling rules."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx
from fakes import FakeLLM, load_page, make_fetcher, make_offer
from sqlalchemy.ext.asyncio import AsyncEngine

from db.engine import session_scope
from db.models import Domain
from finder.store import upsert_offers
from offers.posting import PostingError
from offers.posting_url import (
    MIN_DESCRIPTION_CHARS,
    posting_by_url,
    posting_from_page,
    posting_from_url,
    read_posting,
)
from web.config import FetchSettings
from web.extract.llm import ExtractedPosting
from web.page import Page

URL = "https://acme.com/careers/senior-python-engineer"
ROBOTS = "https://acme.com/robots.txt"
BODY = "We build payment systems for Latin America. " * 12  # well over MIN_DESCRIPTION_CHARS


def _jsonld(*postings: tuple[str, str]) -> str:
    items = ",".join(
        f'{{"@type": "JobPosting", "title": "{title}", "url": "{url}", '
        f'"hiringOrganization": {{"name": "Acme"}}, "description": "<p>{BODY}</p>"}}'
        for title, url in postings
    )
    return f'<script type="application/ld+json">[{items}]</script><main><p>{BODY}</p></main>'


def _plain(title: str = "Platform Engineer") -> str:
    head = f"<head><title>{title} | Acme</title></head>"
    return f"<html>{head}<body><h1>{title}</h1><p>{BODY}</p></body></html>"


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as c:
        yield c


# --- reading a page ---------------------------------------------------------------------------


def test_jsonld_gives_title_company_and_description() -> None:
    posting = posting_from_page(
        Page(URL, _jsonld(("Senior Python Engineer", URL))), company=None, title=None
    )
    assert posting is not None
    assert (posting.company, posting.title, posting.offer_id) == (
        "Acme",
        "Senior Python Engineer",
        None,
    )
    assert posting.description.startswith("We build payment systems")
    assert posting.url == URL


def test_short_markup_description_falls_back_to_the_page_text() -> None:
    page = Page(URL, load_page("posting_jsonld.html"))  # 132-character description in the markup
    posting = posting_from_page(page, company=None, title=None)
    assert posting is not None
    assert len(posting.description) >= MIN_DESCRIPTION_CHARS


def test_page_without_a_company_needs_one_given() -> None:
    page = Page(URL, _plain())
    assert posting_from_page(page, company=None, title=None) is None
    posting = posting_from_page(page, company="Acme", title=None)
    assert posting is not None
    assert posting.title == "Platform Engineer"


def test_overrides_win_over_the_page() -> None:
    page = Page(URL, _jsonld(("Senior Python Engineer", URL)))
    posting = posting_from_page(page, company="Acme Pagos", title="Backend Engineer")
    assert posting is not None
    assert (posting.company, posting.title) == ("Acme Pagos", "Backend Engineer")


def test_a_listing_is_refused_but_its_own_posting_is_found() -> None:
    other = "https://acme.com/careers/data-engineer"
    with pytest.raises(PostingError, match="several jobs"):
        posting_from_page(
            Page("https://acme.com/careers", _jsonld(("A", URL), ("B", other))),
            company=None,
            title=None,
        )
    posting = posting_from_page(
        Page(URL, _jsonld(("Senior Python Engineer", URL), ("B", other))), company=None, title=None
    )
    assert posting is not None
    assert posting.title == "Senior Python Engineer"


def test_too_little_text_is_not_a_posting() -> None:
    page = Page(URL, "<h1>Platform Engineer</h1><p>Apply now.</p>")
    assert posting_from_page(page, company="Acme", title=None) is None


# --- fetching ---------------------------------------------------------------------------------


async def test_reads_a_page_through_the_fetcher(client: httpx.AsyncClient) -> None:
    with respx.mock() as router:
        router.get(ROBOTS).respond(200, text="User-agent: *\nAllow: /\n")
        router.get(URL).respond(200, html=_jsonld(("Senior Python Engineer", URL)))
        posting = await read_posting(URL, fetcher=make_fetcher(client), llm=None)
    assert posting.title == "Senior Python Engineer"


async def test_robots_disallow_is_respected(client: httpx.AsyncClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS).respond(200, text="User-agent: *\nDisallow: /careers\n")
        page = router.get(URL).respond(200, html=_plain())
        with pytest.raises(PostingError, match="--file"):
            await read_posting(URL, fetcher=make_fetcher(client), llm=None)
        assert not page.called


async def test_blocklisted_site_is_never_requested(client: httpx.AsyncClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        route = router.get(url__regex=r".*").respond(200)
        with pytest.raises(PostingError, match="blocklist"):
            await read_posting(
                "https://www.linkedin.com/jobs/view/1",
                fetcher=make_fetcher(client, blocklist=["linkedin.com"]),
                llm=None,
            )
        assert not route.called


@pytest.mark.parametrize(
    ("status", "content_type", "message"),
    [(404, "text/html", "HTTP 404"), (200, "application/pdf", "isn't a web page")],
)
async def test_bad_answers_are_explained(
    client: httpx.AsyncClient, status: int, content_type: str, message: str
) -> None:
    with respx.mock() as router:
        router.get(ROBOTS).respond(404)
        router.get(URL).respond(status, content=b"x", headers={"content-type": content_type})
        with pytest.raises(PostingError, match=message):
            await read_posting(URL, fetcher=make_fetcher(client), llm=None)


async def test_llm_reads_what_the_markup_lacks(client: httpx.AsyncClient) -> None:
    answer = ExtractedPosting(
        is_posting=True,
        title="Platform Engineer",
        company="Acme",
        location=None,
        workplace="remote",
        employment_type=None,
        salary=None,
    )
    llm = FakeLLM(answer)
    with respx.mock() as router:
        router.get(ROBOTS).respond(404)
        router.get(URL).respond(200, html=_plain())
        posting = await read_posting(URL, fetcher=make_fetcher(client), llm=llm)
    assert (posting.company, posting.title) == ("Acme", "Platform Engineer")
    assert [p.purpose for p in llm.prompts] == ["extract"]


async def test_nothing_readable_suggests_file(client: httpx.AsyncClient) -> None:
    with respx.mock() as router:
        router.get(ROBOTS).respond(404)
        router.get(URL).respond(200, html="<div id='app'></div><script>render()</script>")
        with pytest.raises(PostingError, match="JavaScript"):
            await read_posting(URL, fetcher=make_fetcher(client), llm=None)


# --- a URL the finder already stored ----------------------------------------------------------


@pytest.mark.db
async def test_stored_offer_is_used_without_fetching(
    migrated_engine: AsyncEngine, tmp_path: Path
) -> None:
    offer = make_offer(canonical_url=URL, company="Acme", title="Senior Python Engineer")
    async with session_scope(migrated_engine) as session:
        await upsert_offers(session, [offer], now=datetime(2026, 12, 18, tzinfo=UTC))
    tracked = URL + "?utm_source=newsletter"
    async with session_scope(migrated_engine) as session:
        found = await posting_by_url(session, tracked)
    assert found is not None
    assert found.offer_id == offer.id
    # No route is mocked: a request would fail the test.
    with respx.mock():
        posting = await posting_from_url(
            tracked,
            engine=migrated_engine,
            fetch_settings=FetchSettings(config_dir=tmp_path),
            llm=None,
            title="Backend Engineer",
        )
    assert (posting.offer_id, posting.company, posting.title) == (
        offer.id,
        "Acme",
        "Backend Engineer",
    )


@pytest.mark.db
async def test_unknown_url_is_fetched_and_its_host_remembered(
    migrated_engine: AsyncEngine, tmp_path: Path
) -> None:
    with respx.mock() as router:
        router.get(ROBOTS).respond(200, text="User-agent: *\nAllow: /\n")
        router.get(URL).respond(200, html=_jsonld(("Senior Python Engineer", URL)))
        posting = await posting_from_url(
            URL, engine=migrated_engine, fetch_settings=FetchSettings(config_dir=tmp_path), llm=None
        )
    assert posting.offer_id is None
    assert posting.title == "Senior Python Engineer"
    async with session_scope(migrated_engine) as session:
        row = await session.get(Domain, "acme.com")
    assert row is not None
    assert row.robots_txt == "User-agent: *\nAllow: /\n"


@pytest.mark.db
async def test_host_blocked_by_the_finder_is_refused(
    migrated_engine: AsyncEngine, tmp_path: Path
) -> None:
    async with session_scope(migrated_engine) as session:
        session.add(Domain(domain="acme.com", status="blocked", block_reason="cloudflare"))
    with respx.mock(assert_all_called=False) as router:
        route = router.get(url__regex=r".*").respond(200)
        with pytest.raises(PostingError, match="blocked"):
            await posting_from_url(
                URL,
                engine=migrated_engine,
                fetch_settings=FetchSettings(config_dir=tmp_path),
                llm=None,
            )
        assert not route.called
