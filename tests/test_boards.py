"""ATS board discovery: finding boards in text, guessing slugs, scheduling polls."""

from __future__ import annotations

import io
import tarfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
from fakes import load_fixture, make_fetcher, make_offer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from db.engine import session_scope
from db.models import AtsBoard, CrawlRun, Domain, OfferRow
from finder.pipeline import discover_boards, poll_ats
from finder.roles import RoleConfig, RoleFilter
from finder.seeds import AtsName, BoardSeed
from finder.sources.base import SourceError
from finder.sources.boards import BoardLead, add_boards, due_boards, poll_delay, slug_guesses
from finder.sources.directory import ARCHIVE, DirectoryCompany, fetch_directory, parse_company
from finder.sources.registry import find_boards
from finder.store import upsert_offers
from schemas.offer import Eligibility

T0 = datetime(2026, 12, 17, 12, tzinfo=UTC)
ELIGIBLE = Eligibility(verdict="eligible", confidence=0.95, regions=["LATAM"], method="ats")


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as c:
        yield c


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('<a href="https://jobs.lever.co/acme/123?x=1">Apply</a>', {("lever", "acme")}),
        ("Apply at jobs.ashbyhq.com/Acme.", {("ashby", "Acme")}),
        ("<script src='https://boards.greenhouse.io/embed/job_board/js?for=acme'>",
         {("greenhouse", "acme")}),
        ("<iframe src=&quot;https://boards.greenhouse.io/embed/job_app?for=acme&amp;token=1&quot;>",
         {("greenhouse", "acme")}),
        (r'{"url":"https:\/\/job-boards.greenhouse.io\/acme\/jobs\/1"}', {("greenhouse", "acme")}),
        ("https:&#x2F;&#x2F;jobs.lever.co&#x2F;globex", {("lever", "globex")}),
        ("fetch('https://api.ashbyhq.com/posting-api/job-board/acme')", {("ashby", "acme")}),
        ("https://www.greenhouse.io/ and https://lever.co/pricing", set()),
        ("https://example.com/lever.co", set()),
    ],
)  # fmt: skip
def test_find_boards(text: str, expected: set[tuple[str, str]]) -> None:
    assert set(find_boards(text)) == expected


@pytest.mark.parametrize(
    ("company", "domain", "expected"),
    [
        ("Acme Labs, Inc.", None, ["acmelabs", "acme-labs"]),
        ("Acme (YC S21)", "acme.io", ["acme"]),
        ("Globex", "getglobex.com", ["globex", "getglobex"]),
        ("Café Río", None, ["caferio", "cafe-rio"]),
        ("X", None, []),
        ("日本", None, []),
    ],
)
def test_slug_guesses(company: str, domain: str | None, expected: list[str]) -> None:
    assert slug_guesses(company, domain) == expected


def test_poll_delay_backs_off() -> None:
    days = [poll_delay(n) / timedelta(hours=20) for n in range(4)]
    assert days == [1, 2, 4, 8]
    assert poll_delay(50) == timedelta(days=30)


# --- Company directory --------------------------------------------------------------------


def company_file(region: str = "worldwide", **extra: str) -> str:
    fields = {"title": '"Acme"', "website": "https://www.acme.com/", "region": region} | extra
    lines = "\n".join(f"{k}: {v}" for k, v in fields.items())
    return f"---\n{lines}\naddedAt: 2019-05-03\n---\n\n## Company blurb\n\nWe make --- things.\n"


def archive(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, text in files.items():
            info = tarfile.TarInfo(f"remote-jobs-main/{name}")
            info.size = len(text.encode())
            tar.addfile(info, io.BytesIO(text.encode()))
    return buffer.getvalue()


def test_parse_company() -> None:
    assert parse_company(company_file(careers_url="https://acme.com/careers")) == DirectoryCompany(
        "Acme", "acme.com", "https://acme.com/careers"
    )
    assert parse_company(company_file("americas")) is not None
    assert parse_company(company_file("europe")) is None
    assert parse_company(company_file(website="soon")) is None
    assert parse_company("---\n: [\n---\n") is None
    assert parse_company("no front matter") is None


async def test_fetch_directory_errors(client: httpx.AsyncClient) -> None:
    for response, reason in [
        (httpx.Response(404), "http_error"),
        (httpx.Response(200, content=b"not a tarball"), "invalid_archive"),
        (httpx.Response(200, content=archive({"README.md": "hi"})), "unexpected_payload"),
    ]:
        with respx.mock as router:
            router.get("https://codeload.github.com/robots.txt").respond(404)
            router.get(ARCHIVE).mock(return_value=response)
            with pytest.raises(SourceError) as exc:
                await fetch_directory(make_fetcher(client))
        assert exc.value.reason == reason


# --- Against Postgres ---------------------------------------------------------------------


async def _boards(engine: AsyncEngine) -> dict[tuple[str, str], AtsBoard]:
    async with session_scope(engine) as s:
        return {(b.ats, b.slug): b for b in await s.scalars(select(AtsBoard))}


@pytest.mark.db
async def test_discover_boards(migrated_engine: AsyncEngine, client: httpx.AsyncClient) -> None:
    offer = make_offer(
        canonical_url="https://jobicy.com/jobs/1",
        source_type="feed",
        extraction_method="feed",
        ats=None,
        feed="jobicy",
        company="Globex",
        description_html='<a href="https://jobs.lever.co/globex-corp/1">Apply</a>',
        eligibility=ELIGIBLE,
    )
    async with session_scope(migrated_engine) as s:
        await upsert_offers(s, [offer], now=T0)
    files = {
        "src/companies/acme.md": company_file(),
        "src/companies/euro.md": company_file("europe", website="https://euro.example"),
        "src/pages/about.md": company_file(website="https://other.example"),
    }
    for run in range(2):
        with respx.mock(assert_all_called=False) as router:
            router.get("https://codeload.github.com/robots.txt").respond(404)
            download = router.get(ARCHIVE).respond(content=archive(files))
            report = await discover_boards(
                migrated_engine, make_fetcher(client), clock=lambda: T0 + timedelta(hours=1)
            )
        assert report.error is None
        if run == 0:
            assert report.boards == {"offer_link": 1, "feed_company": 3, "directory": 3}
            assert report.sites == 1 and download.called
        else:  # nothing new, and the directory isn't downloaded again within a week
            assert (report.boards, report.sites) == ({}, 0) and not download.called

    boards = await _boards(migrated_engine)
    link = boards["lever", "globex-corp"]
    assert (link.status, link.company, link.found_in) == ("active", "Globex", offer.canonical_url)
    assert boards["ashby", "acme"].status == "candidate"
    async with session_scope(migrated_engine) as s:
        site = await s.get(Domain, "acme.com")
        assert site is not None and (site.source, site.company) == ("directory", "Acme")
        runs = (await s.scalars(select(CrawlRun))).all()
        assert {r.kind for r in runs} == {"discover"}
        assert runs[0].offers_found == 0


@pytest.mark.db
async def test_add_boards_upgrades_guesses_but_not_recent_misses(
    migrated_engine: AsyncEngine,
) -> None:
    guess = BoardLead("lever", "acme", "directory", guessed=True)
    link = BoardLead("lever", "Acme", "offer_link", found_in="https://x.com/1")

    async def add(lead: BoardLead, now: datetime) -> AtsBoard:
        async with session_scope(migrated_engine) as s:
            await add_boards(s, [lead], now=now)
        (board,) = (await _boards(migrated_engine)).values()
        return board

    assert (await add(guess, T0)).status == "candidate"
    assert (await add(link, T0)).status == "active"
    async with session_scope(migrated_engine) as s:
        (board,) = await s.scalars(select(AtsBoard))
        board.status, board.last_polled_at = "missing", T0
    assert (await add(link, T0 + timedelta(days=1))).status == "missing"
    assert (await add(guess, T0 + timedelta(days=60))).status == "missing"
    assert (await add(link, T0 + timedelta(days=60))).status == "active"


@pytest.mark.db
async def test_due_boards_take_turns_and_put_yield_first(migrated_engine: AsyncEngine) -> None:
    leads = [BoardLead("greenhouse", f"g{i}", "directory", guessed=True) for i in range(3)]
    leads += [BoardLead("lever", "l1", "offer_link"), BoardLead("lever", "later", "offer_link")]
    async with session_scope(migrated_engine) as s:
        await add_boards(s, leads, now=T0)
        for board in await s.scalars(select(AtsBoard)):
            if board.slug == "g2":
                board.eligible_count = 4
            if board.slug == "later":
                board.next_poll_at = T0 + timedelta(days=3)
    async with session_scope(migrated_engine) as s:
        due = await due_boards(s, now=T0, limit=3)
    assert [b.slug for b in due] == ["g2", "l1", "g0"]


@pytest.mark.db
async def test_discovered_boards_are_filtered_scheduled_and_closed(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient
) -> None:
    roles = RoleFilter(RoleConfig(include=["platform engineer*"]))
    boards: list[tuple[AtsName, BoardSeed]] = [
        ("lever", BoardSeed(slug="globex", company="Globex")),
        ("ashby", BoardSeed(slug="nope")),
    ]
    async with session_scope(migrated_engine) as s:
        await add_boards(
            s, [BoardLead(a, b.slug, "directory", guessed=True) for a, b in boards], now=T0
        )
    postings: list[Any] = load_fixture("ats/lever_postings.json")

    async def poll(day: int, listed: list[Any]) -> Any:
        with respx.mock(assert_all_called=False) as router:
            router.get(url__regex=r"/robots\.txt$").respond(404)
            router.get(url__startswith="https://api.lever.co/v0/postings/globex").respond(
                json=listed
            )
            router.get(url__startswith="https://api.ashbyhq.com/").respond(404)
            return await poll_ats(
                migrated_engine,
                make_fetcher(client),
                [],
                discovered=boards,
                roles=roles,
                clock=lambda: T0 + timedelta(days=day),
            )

    report = await poll(0, postings)
    globex, nope = report.boards
    assert (globex.found, globex.off_role, globex.eligible) == (1, 1, 1)
    assert nope.missing and nope.error is None and report.failed == []
    rows = await _boards(migrated_engine)
    assert rows["ashby", "nope"].status == "missing"
    board = rows["lever", "globex"]
    assert (board.status, board.eligible_count, board.empty_polls) == ("active", 1, 0)
    assert board.next_poll_at == T0 + timedelta(hours=20)

    # The posting disappears: closed on the second poll without it, reopened if it comes back.
    assert [(await poll(day, postings[1:])).boards[0].closed for day in (1, 2)] == [0, 1]
    async with session_scope(migrated_engine) as s:
        (offer,) = await s.scalars(select(OfferRow))
        assert (offer.status, offer.closed_at) == ("closed", T0 + timedelta(days=2))
        assert offer.source_key == "lever:globex"
    assert (await _boards(migrated_engine))["lever", "globex"].empty_polls == 2
    await poll(3, postings)
    async with session_scope(migrated_engine) as s:
        (offer,) = await s.scalars(select(OfferRow))
        assert (offer.status, offer.missing_runs, offer.closed_at) == ("open", 0, None)


@pytest.mark.db
async def test_a_feed_does_not_reopen_an_offer_its_board_dropped(
    migrated_engine: AsyncEngine,
) -> None:
    on_board = make_offer(eligibility=ELIGIBLE, date_posted=T0)
    on_feed = make_offer(
        canonical_url="https://jobicy.com/jobs/1",
        source_type="feed",
        extraction_method="feed",
        feed="jobicy",
        eligibility=ELIGIBLE,
        date_posted=T0,
    )

    async def status_after(offer: Any, key: str | None) -> str:
        async with session_scope(migrated_engine) as s:
            await upsert_offers(s, [offer], now=T0 + timedelta(days=9), source_key=key)
            (row,) = await s.scalars(select(OfferRow))
            return row.status

    assert await status_after(on_board, "lever:acme") == "open"
    async with session_scope(migrated_engine) as s:
        (row,) = await s.scalars(select(OfferRow))
        row.status, row.closed_at = "closed", T0 + timedelta(days=5)
    assert await status_after(on_feed, None) == "closed"
    reposted = on_feed.model_copy(update={"date_posted": T0 + timedelta(days=6)})
    assert await status_after(reposted, None) == "open"
