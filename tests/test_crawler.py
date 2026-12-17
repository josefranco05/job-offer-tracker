"""The frontier, and whole-site crawls against Postgres and a mocked network."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
from fakes import load_page, make_fetcher
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from finder.crawl import frontier
from finder.crawl.blocklist import Blocklist
from finder.crawl.crawler import DAILY, MAX_SITE_INTERVAL, SiteJob, crawl_sites, site_delay
from finder.crawl.fetcher import Fetcher, FetchError
from finder.crawl.frontier import FoundUrl, Outcome
from finder.models.database import (
    AtsBoard,
    CrawlRun,
    Domain,
    FrontierUrl,
    OfferRow,
    session_scope,
)
from finder.pipeline import BoardResult
from finder.roles import RoleConfig, RoleFilter

pytestmark = pytest.mark.db

T0 = datetime(2026, 12, 17, 12, tzinfo=UTC)
ROLES = RoleFilter(RoleConfig(include=["python", "back end", "platform engineer", "data engineer"]))
BLOCKLIST = Blocklist(["linkedin.com"])
HOME = "https://acme.com"
PYTHON, PLATFORM = f"{HOME}/careers/senior-python-engineer", f"{HOME}/careers/platform-engineer"


# --- Frontier -----------------------------------------------------------------------------


async def _site(session: AsyncSession) -> int:
    session.add(Domain(domain="acme.com"))
    run = CrawlRun(kind="crawl", params={})
    session.add(run)
    await session.flush()
    return run.id


async def _enqueue(session: AsyncSession, *found: FoundUrl, now: datetime = T0) -> None:
    await frontier.enqueue(session, "acme.com", found, blocklist=BLOCKLIST, now=now)


async def test_claims_by_priority_and_never_twice(migrated_engine: AsyncEngine) -> None:
    async with session_scope(migrated_engine) as s:
        run_id = await _site(s)
        await _enqueue(
            s,
            FoundUrl("https://acme.com/low", 1, 10),
            FoundUrl("https://acme.com/high", 1, 50),
            FoundUrl("https://acme.com/low", 1, 60),  # same URL, better priority
            FoundUrl("https://acme.com/deep", 9, 99),
            FoundUrl("https://linkedin.com/jobs", 0, 99),
            FoundUrl("https://acme.com/" + "x" * 3000, 0, 99),
        )
    async with session_scope(migrated_engine) as one, session_scope(migrated_engine) as two:
        first = await frontier.claim(one, "acme.com", now=T0, run_id=run_id, max_depth=3)
        # The first transaction is still open, so its row is locked: skipped, not waited for.
        second = await frontier.claim(two, "acme.com", now=T0, run_id=run_id, max_depth=3)
        third = await frontier.claim(two, "acme.com", now=T0, run_id=run_id, max_depth=3)
    assert first is not None and second is not None
    assert [first.url, second.url] == ["https://acme.com/low", "https://acme.com/high"]
    assert third is None


async def _status(engine: AsyncEngine, url: str) -> str:
    async with session_scope(engine) as s:
        row = await s.scalar(select(FrontierUrl).where(FrontierUrl.url == url))
    assert row is not None
    return row.status


async def test_pages_come_due_again(migrated_engine: AsyncEngine) -> None:
    url = "https://acme.com/careers"
    async with session_scope(migrated_engine) as s:
        run_id = await _site(s)
        await _enqueue(s, FoundUrl(url, 0, 1))
        row = await frontier.claim(s, "acme.com", now=T0, run_id=run_id, max_depth=3)
        assert row is not None
        outcome = Outcome("done", timedelta(days=1), http_status=200)
        await frontier.finish(s, row.id, outcome, now=T0)

    async with session_scope(migrated_engine) as s:
        # Seen again in a link, or in a sitemap that says it hasn't changed: nothing to do.
        await _enqueue(s, FoundUrl(url, 0, 1))
        await _enqueue(s, FoundUrl(url, 0, 1, lastmod=T0 - timedelta(days=3)))
        await frontier.requeue_due(s, "acme.com", now=T0 + timedelta(hours=5))
    assert await _status(migrated_engine, url) == "done"
    async with session_scope(migrated_engine) as s:
        await _enqueue(s, FoundUrl(url, 0, 1, lastmod=T0 + timedelta(hours=1)))
    assert await _status(migrated_engine, url) == "pending"  # changed since

    async with session_scope(migrated_engine) as s:
        await frontier.drop(s, [url], now=T0)
        await frontier.requeue_due(s, "acme.com", now=T0 + timedelta(days=29))
    assert await _status(migrated_engine, url) == "skipped"
    async with session_scope(migrated_engine) as s:
        await frontier.requeue_due(s, "acme.com", now=T0 + timedelta(days=31))
    assert await _status(migrated_engine, url) == "pending"


async def test_urls_of_a_dead_run_are_taken_again(migrated_engine: AsyncEngine) -> None:
    async with session_scope(migrated_engine) as s:
        run_id = await _site(s)
        await _enqueue(s, FoundUrl("https://acme.com/a", 0, 1))
        await frontier.claim(s, "acme.com", now=T0, run_id=run_id, max_depth=3)
    for hours, expected in ((1, "in_progress"), (3, "pending")):
        async with session_scope(migrated_engine) as s:
            await frontier.requeue_due(s, "acme.com", now=T0 + timedelta(hours=hours))
        assert await _status(migrated_engine, "https://acme.com/a") == expected


# --- Whole sites --------------------------------------------------------------------------


class Web:
    """The mocked network: a few pages, 404 for everything else."""

    def __init__(self, router: respx.MockRouter) -> None:
        self._router = router
        self.pages: dict[str, httpx.Response] = {}
        self.requests: list[httpx.Request] = []
        router.route().mock(side_effect=self._answer)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        found = self.pages.get(str(request.url).rstrip("/"))
        if found is None:
            return httpx.Response(404)
        if request.headers.get("if-none-match", "") == found.headers.get("etag"):
            return httpx.Response(304)
        return httpx.Response(found.status_code, headers=found.headers, content=found.content)

    def page(self, url: str, html: str, status: int = 200, **headers: str) -> None:
        self.pages[url] = httpx.Response(status, html=html, headers=headers)

    def asked(self, url: str) -> int:
        return sum(str(r.url).rstrip("/") == url for r in self.requests)


@pytest.fixture
def web() -> Iterator[Web]:
    with respx.mock(assert_all_called=False) as router:
        yield Web(router)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as c:
        yield c


class FakeBrowser:
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.rendered: list[str] = []

    async def render(self, url: str) -> str:
        self.rendered.append(url)
        if url not in self.pages:
            raise FetchError(url, "http_error", 404)
        return self.pages[url]


async def _crawl(
    engine: AsyncEngine,
    client: httpx.AsyncClient,
    now: datetime = T0,
    *,
    fetcher: Fetcher | None = None,
    renderer: FakeBrowser | None = None,
    **job: Any,
) -> BoardResult:
    limits: dict[str, Any] = {"max_pages": 50, "max_depth": 3}
    report = await crawl_sites(
        engine,
        fetcher or make_fetcher(client, max_retries=0),
        [SiteJob("acme.com", **(limits | job))],
        roles=ROLES,
        blocklist=BLOCKLIST,
        renderer=renderer,
        clock=lambda: now,
    )
    (result,) = report.boards
    return result


async def _offers(engine: AsyncEngine) -> dict[str, OfferRow]:
    async with session_scope(engine) as s:
        return {o.source_url: o for o in await s.scalars(select(OfferRow))}


def _company_site(web: Web) -> None:
    web.page(HOME, '<a href="/careers">Careers</a><a href="/pricing">Pricing</a>')
    web.page(f"{HOME}/careers", load_page("listing.html"))
    web.page(PYTHON, load_page("posting_jsonld.html"), etag='"1"')
    web.page(PLATFORM, load_page("posting_plain.html"), etag='"2"')


async def test_crawl_finds_and_classifies_offers(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    _company_site(web)
    result = await _crawl(migrated_engine, client, company="Acme")
    assert (result.found, result.new, result.eligible, result.error) == (2, 2, 2, None)
    offers = await _offers(migrated_engine)
    assert set(offers) == {PYTHON, PLATFORM}
    assert offers[PYTHON].extraction_method == "jsonld"
    assert offers[PYTHON].eligibility_method == "structured"
    assert offers[PLATFORM].extraction_method == "microdata"
    assert {o.source_type for o in offers.values()} == {"crawl"}
    # Other roles, other sites, the blog and unrelated pages were never requested.
    asked = {str(r.url) for r in web.requests}
    assert not any(
        word in url for url in asked for word in ("executive", "pricing", "blog", "elsewhere")
    )
    async with session_scope(migrated_engine) as s:
        site = await s.get(Domain, "acme.com")
        assert site is not None
        assert (site.eligible_count, site.runs_without_eligible) == (2, 0)
        assert site.next_crawl_at == T0 + DAILY
        run = await s.scalar(select(CrawlRun))
        assert run is not None
        assert (run.kind, run.status, run.offers_new) == ("crawl", "completed", 2)


async def test_second_crawl_only_rereads_what_is_due(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    _company_site(web)
    await _crawl(migrated_engine, client)
    web.requests.clear()
    await _crawl(migrated_engine, client, T0 + timedelta(days=1))
    assert web.asked(f"{HOME}/careers") == 1 and web.asked(PYTHON) == 0

    web.requests.clear()
    result = await _crawl(migrated_engine, client, T0 + timedelta(days=4))
    assert web.asked(PYTHON) == web.asked(PLATFORM) == 1
    conditional = {str(r.url) for r in web.requests if "if-none-match" in r.headers}
    assert conditional == {PLATFORM}  # the other has a validThrough, so it's read again
    assert (result.new, result.found, result.closed) == (0, 0, 0)  # nothing to extract
    for offer in (await _offers(migrated_engine)).values():
        assert (offer.status, offer.last_seen) == ("open", T0 + timedelta(days=4))


async def test_offer_unlisted_twice_is_closed(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    _company_site(web)
    await _crawl(migrated_engine, client)
    web.page(
        f"{HOME}/careers", load_page("listing.html").replace("/careers/platform-engineer", "/x")
    )
    first = await _crawl(migrated_engine, client, T0 + timedelta(days=1))
    assert first.closed == 0
    second = await _crawl(migrated_engine, client, T0 + timedelta(days=2))
    assert second.closed == 1
    offers = await _offers(migrated_engine)
    assert (offers[PLATFORM].status, offers[PYTHON].status) == ("closed", "open")


async def test_broken_listing_closes_nothing(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    _company_site(web)
    await _crawl(migrated_engine, client)
    web.page(f"{HOME}/careers", "oops", status=500)
    for day in (1, 2, 3):
        await _crawl(migrated_engine, client, T0 + timedelta(days=day), max_pages=20)
    assert {o.status for o in (await _offers(migrated_engine)).values()} == {"open"}


async def test_gone_and_expired_postings_close(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    _company_site(web)
    await _crawl(migrated_engine, client)
    del web.pages[PLATFORM]
    result = await _crawl(migrated_engine, client, T0 + timedelta(days=4))
    assert result.closed == 1
    result = await _crawl(migrated_engine, client, datetime(2027, 3, 5, tzinfo=UTC))
    assert result.closed == 1  # same page, but its validThrough has passed
    assert {o.status for o in (await _offers(migrated_engine)).values()} == {"closed"}


async def test_page_and_depth_caps(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    _company_site(web)
    capped = await _crawl(migrated_engine, client, max_pages=3)
    assert capped.pages == 3
    assert sum("robots.txt" not in str(r.url) for r in web.requests) == 3
    # The queue survives, so the next run continues where this one stopped.
    result = await _crawl(migrated_engine, client, T0 + timedelta(minutes=5))
    assert capped.found + result.found == 2


async def test_depth_zero_follows_nothing(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    _company_site(web)
    result = await _crawl(migrated_engine, client, max_depth=0)
    assert result.found == 0 and web.asked(PYTHON) == 0


async def test_robots_are_respected(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    _company_site(web)
    web.pages[f"{HOME}/robots.txt"] = httpx.Response(
        200, text="User-agent: *\nDisallow: /careers/platform-"
    )
    result = await _crawl(migrated_engine, client)
    assert result.found == 1 and web.asked(PLATFORM) == 0
    async with session_scope(migrated_engine) as s:
        row = await s.scalar(select(FrontierUrl).where(FrontierUrl.url == PLATFORM))
        assert row is not None
        assert (row.status, row.skip_reason) == ("skipped", "robots_disallow")


async def test_sitemap_leads_to_postings(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    url = f"{HOME}/careers/backend-engineer"
    web.pages[f"{HOME}/robots.txt"] = httpx.Response(200, text=f"Sitemap: {HOME}/jobs.xml")
    web.pages[f"{HOME}/jobs.xml"] = httpx.Response(200, text=load_page("sitemap.xml"))
    web.page(url, load_page("posting_plain.html").replace("Platform", "Backend"))
    result = await _crawl(migrated_engine, client)
    assert result.found == 1
    assert not any("de-de" in str(r.url) or "executive" in str(r.url) for r in web.requests)


async def test_ats_board_is_handed_over(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    _company_site(web)
    web.page(
        f"{HOME}/careers",
        "<script src='https://boards.greenhouse.io/embed/job_board/js?for=acme'></script>"
        + load_page("listing.html"),
    )
    result = await _crawl(migrated_engine, client, company="Acme")
    assert result.note == "uses greenhouse:acme"
    assert result.found == 0 and web.asked(PYTHON) == 0  # the adapter does it better
    async with session_scope(migrated_engine) as s:
        board = await s.scalar(select(AtsBoard))
        assert board is not None
        assert (board.ats, board.slug, board.source) == ("greenhouse", "acme", "crawl")
        site = await s.get(Domain, "acme.com")
        assert site is not None and site.next_crawl_at == T0 + MAX_SITE_INTERVAL


async def test_challenge_stops_the_site(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    web.page(f"{HOME}/careers", load_page("cloudflare.html"), status=403)
    web.page(HOME, "<p>hi</p>")
    fetcher = make_fetcher(client, max_retries=0)
    result = await _crawl(migrated_engine, client, fetcher=fetcher)
    assert result.note == "blocked (challenge)"
    assert "acme.com" in fetcher.blocked
    assert str(web.requests[-1].url) == f"{HOME}/careers"  # nothing after it


async def test_login_wall_stops_the_site(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    web.pages[f"{HOME}/careers"] = httpx.Response(302, headers={"location": "/login"})
    web.page(f"{HOME}/login", "<form>")
    result = await _crawl(migrated_engine, client)
    assert result.note == "blocked (login_wall)"


async def test_company_that_moved(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    web.pages[HOME] = httpx.Response(301, headers={"location": "https://newacme.com/"})
    web.page("https://newacme.com", "<p>hello</p>")
    result = await _crawl(migrated_engine, client, company="Acme")
    assert result.note == "moved to newacme.com"
    async with session_scope(migrated_engine) as s:
        moved = await s.get(Domain, "newacme.com")
        assert moved is not None and (moved.company, moved.source) == ("Acme", "directory")


async def test_javascript_pages_use_the_browser(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    shell = '<div id="root"></div>'
    for url in (HOME, f"{HOME}/careers", PYTHON, PLATFORM):
        web.page(url, shell)
    browser = FakeBrowser(
        {
            f"{HOME}/careers": load_page("listing.html"),
            PYTHON: load_page("posting_jsonld.html"),
            PLATFORM: load_page("posting_plain.html"),
        }
    )
    result = await _crawl(migrated_engine, client, renderer=browser)
    assert result.found == 2
    assert web.asked(PYTHON) == 0  # known by then: straight to the browser
    async with session_scope(migrated_engine) as s:
        site = await s.get(Domain, "acme.com")
        assert site is not None and site.js_required


async def test_no_browser_when_it_adds_nothing(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    web.page(f"{HOME}/careers", "<p>No open positions right now.</p>")
    browser = FakeBrowser({f"{HOME}/careers": "<p>No open positions right now.</p>"})
    await _crawl(migrated_engine, client, renderer=browser)
    assert browser.rendered == [f"{HOME}/careers"]
    async with session_scope(migrated_engine) as s:
        site = await s.get(Domain, "acme.com")
        assert site is not None and not site.js_required


async def test_unreachable_site(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    web.pages[f"{HOME}/robots.txt"] = httpx.Response(503)
    assert (await _crawl(migrated_engine, client)).note == "unreachable"
    favorite = await _crawl(migrated_engine, client, T0 + timedelta(days=40), favorite=True)
    assert favorite.error is not None  # the owner asked for this one


async def test_favorites_keep_every_role(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, web: Web
) -> None:
    _company_site(web)
    other = load_page("posting_jsonld.html").replace("Senior Python Engineer", "Account Executive")
    web.page(PYTHON, other)
    assert (await _crawl(migrated_engine, client, favorite=True)).found == 2


def test_site_delay() -> None:
    days = [site_delay(n) / timedelta(days=1) for n in (1, 2, 3, 4, 50)]
    assert days == [3, 6, 12, 24, 30]
    assert site_delay(0) == site_delay(50, favorite=True) == DAILY
