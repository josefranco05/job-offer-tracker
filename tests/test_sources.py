from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime

import httpx
import pytest
import respx
from fakes import FakeClock, load_fixture, make_fetcher

from finder.models.offer import Salary
from finder.sources.ashby import AshbyAdapter
from finder.sources.base import BoardContext, BoardNotFoundError, SourceError
from finder.sources.greenhouse import GreenhouseAdapter
from finder.sources.lever import LeverAdapter
from finder.sources.registry import fingerprint_url

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
GH = "https://boards-api.greenhouse.io/v1/boards"
LEVER = "https://api.lever.co/v0/postings"
ASHBY = "https://api.ashbyhq.com/posting-api/job-board"


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as c:
        yield c


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as r:
        r.get(url__regex=r"^https://[^/]+/robots\.txt$").respond(404)
        yield r


# --- Greenhouse -----------------------------------------------------------------------------


async def test_greenhouse_board(client: httpx.AsyncClient, router: respx.MockRouter) -> None:
    router.get(f"{GH}/acmelabs/jobs", params={"content": "true"}).respond(
        200, json=load_fixture("ats/greenhouse_jobs.json")
    )
    adapter = GreenhouseAdapter(make_fetcher(client, FakeClock()), clock=lambda: NOW)
    offers = await adapter.fetch_offers("acmelabs")

    assert len(offers) == 2  # the record without a title is skipped
    backend, data = offers
    assert backend.title == "Senior Backend Engineer (Python) - LATAM"
    assert (backend.title_normalized, backend.seniority) == ("backend engineer python", "senior")
    assert backend.company == "Acme Labs"
    assert backend.ats == "greenhouse" and backend.source_type == "ats_api"
    assert backend.extraction_method == "ats"
    assert backend.canonical_url == "https://job-boards.greenhouse.io/acmelabs/jobs/4001"
    assert backend.source_url.endswith("?gh_src=a1b2c3")
    assert backend.company_domain is None  # hosted on greenhouse.io
    assert backend.location_raw == "Remote - Latin America | Remote"
    assert backend.remote_type == "remote"
    assert backend.employment_type == "full-time"
    assert backend.date_posted == datetime(2026, 11, 18, 14, tzinfo=UTC)
    assert backend.description_html is not None and "<li>" in backend.description_html
    assert "- Design and build Python services" in backend.description_text
    assert "What you'll do" in backend.description_text
    assert backend.salary == Salary(min=6000, max=8000, currency="USD", period="month")
    assert backend.eligibility.verdict == "unknown"  # the classifier decides
    assert backend.first_seen == backend.last_seen == NOW

    # Embedded board on the company site: gh_jid kept, tracking dropped, domain inferred.
    assert data.canonical_url == "https://www.acmelabs.com/careers/open-roles?gh_jid=4002"
    assert data.company_domain == "acmelabs.com"
    assert data.remote_type == "unknown"
    assert data.salary is None


async def test_greenhouse_board_name_fallback(
    client: httpx.AsyncClient, router: respx.MockRouter
) -> None:
    payload = load_fixture("ats/greenhouse_jobs.json")
    for job in payload["jobs"]:
        job.pop("company_name", None)
    router.get(f"{GH}/acmelabs/jobs").respond(200, json=payload)
    board = router.get(f"{GH}/acmelabs").respond(200, json={"name": "Acme Labs Inc."})
    offers = await GreenhouseAdapter(make_fetcher(client)).fetch_offers("acmelabs")
    assert board.called
    assert {o.company for o in offers} == {"Acme Labs Inc."}


async def test_seeded_company_and_domain_win(
    client: httpx.AsyncClient, router: respx.MockRouter
) -> None:
    router.get(f"{GH}/acmelabs/jobs").respond(200, json=load_fixture("ats/greenhouse_jobs.json"))
    ctx = BoardContext(slug="acmelabs", company="ACME", company_domain="acme.dev")
    offers = await GreenhouseAdapter(make_fetcher(client)).fetch_offers("acmelabs", context=ctx)
    assert {(o.company, o.company_domain) for o in offers} == {("ACME", "acme.dev")}


# --- Lever ----------------------------------------------------------------------------------


async def test_lever_board(client: httpx.AsyncClient, router: respx.MockRouter) -> None:
    router.get(f"{LEVER}/globex", params={"mode": "json"}).respond(
        200, json=load_fixture("ats/lever_postings.json")
    )
    adapter = LeverAdapter(make_fetcher(client), clock=lambda: NOW)
    platform, sales = await adapter.fetch_offers("globex")

    assert platform.title == "Sr. Platform Engineer"
    assert (platform.title_normalized, platform.seniority) == ("platform engineer", "senior")
    assert platform.company == "Globex"  # from the slug: Lever feeds carry no company name
    assert platform.remote_type == "remote"
    assert platform.location_raw == "Remote - Americas | Bogotá, Colombia"
    assert platform.employment_type == "full-time"
    assert platform.salary == Salary(min=90000, max=120000, currency="USD", period="year")
    assert platform.apply_url is not None and platform.apply_url.endswith("/apply")
    assert platform.date_posted == datetime.fromtimestamp(1795000000, tz=UTC)
    for snippet in ("Requirements", "- 5+ years of Python", "Employer of Record"):
        assert snippet in platform.description_text

    assert sales.remote_type == "onsite"
    assert sales.employment_type == "contractor"
    assert "lever-source" not in sales.canonical_url


# --- Ashby ----------------------------------------------------------------------------------


async def test_ashby_board(client: httpx.AsyncClient, router: respx.MockRouter) -> None:
    router.get(f"{ASHBY}/initech", params={"includeCompensation": "true"}).respond(
        200, json=load_fixture("ats/ashby_job_board.json")
    )
    ctx = BoardContext(slug="initech", company="Initech", company_domain="initech.com")
    offers = await AshbyAdapter(make_fetcher(client)).fetch_offers("initech", context=ctx)

    assert [o.title for o in offers] == ["Senior Data Engineer", "Office Manager"]  # unlisted out
    data, office = offers
    assert data.remote_type == "remote"
    assert data.location_raw == "Colombia | Mexico"
    assert data.employment_type == "full-time"
    assert data.salary == Salary(min=70000, max=95000, currency="USD", period="year")
    assert data.description_text.startswith("Join Initech's data team.")
    assert data.company_domain == "initech.com"
    assert office.remote_type == "onsite"
    assert office.employment_type == "part-time"
    assert office.salary is None


# --- Errors ---------------------------------------------------------------------------------


async def test_unknown_board_is_board_not_found(
    client: httpx.AsyncClient, router: respx.MockRouter
) -> None:
    router.get(f"{LEVER}/nope").respond(404, json={"ok": False, "error": "Document not found"})
    with pytest.raises(BoardNotFoundError):
        await LeverAdapter(make_fetcher(client)).fetch_offers("nope")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>not json</html>"),
        httpx.Response(200, json={"unexpected": True}),
        httpx.Response(500),
    ],
)
async def test_bad_responses_raise_source_error(
    client: httpx.AsyncClient, router: respx.MockRouter, response: httpx.Response
) -> None:
    router.get(f"{ASHBY}/initech").mock(return_value=response)
    with pytest.raises(SourceError):
        await AshbyAdapter(make_fetcher(client)).fetch_offers("initech")


async def test_rate_limited_board_retries_then_succeeds(
    client: httpx.AsyncClient, router: respx.MockRouter
) -> None:
    router.get(f"{LEVER}/globex").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(200, json=load_fixture("ats/lever_postings.json")),
        ]
    )
    clock = FakeClock()
    offers = await LeverAdapter(make_fetcher(client, clock)).fetch_offers("globex")
    assert len(offers) == 2
    assert 2.0 in clock.sleeps


# --- Registry -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://boards.greenhouse.io/acme", ("greenhouse", "acme")),
        ("https://job-boards.greenhouse.io/acme/jobs/123", ("greenhouse", "acme")),
        ("https://boards.greenhouse.io/embed/job_board?for=acme", ("greenhouse", "acme")),
        ("https://boards-api.greenhouse.io/v1/boards/acme/jobs", ("greenhouse", "acme")),
        ("https://jobs.lever.co/globex/5a0e2c1e", ("lever", "globex")),
        ("jobs.lever.co/globex", ("lever", "globex")),
        ("https://jobs.ashbyhq.com/initech", ("ashby", "initech")),
        ("https://api.ashbyhq.com/posting-api/job-board/initech", ("ashby", "initech")),
        ("https://acme.com/careers", None),
        ("https://boards.greenhouse.io/embed/job_board", None),
    ],
)
def test_fingerprint_url(url: str, expected: tuple[str, str] | None) -> None:
    assert fingerprint_url(url) == expected
