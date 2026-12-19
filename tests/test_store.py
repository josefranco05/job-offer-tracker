"""Store and pipeline against a real Postgres (marked ``db``; skipped when it isn't running)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
import respx
from fakes import FakeClock, FakeLLM, load_fixture, make_fetcher
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from db.convert import row_to_offer
from db.engine import session_scope
from db.models import Company, CrawlRun, LlmCall, OfferRow
from finder.dedupe import offer_id
from finder.eligibility.classifier import EligibilityAnswer
from finder.pipeline import poll_ats
from finder.seeds import BoardSeed
from finder.store import ensure_company, upsert_offers
from llm.base import CallRecord, CallRecorder
from offers.queries import query_offers
from schemas.offer import Eligibility, Offer

pytestmark = pytest.mark.db

T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
UNKNOWN = Eligibility(verdict="unknown", confidence=0.0, regions=[], method="ats")


def make(**overrides: Any) -> Offer:
    canonical = overrides.pop("canonical_url", "https://jobs.lever.co/acme/1")
    data: dict[str, Any] = {
        "id": offer_id(canonical),
        "source_url": canonical,
        "canonical_url": canonical,
        "source_type": "ats_api",
        "ats": "lever",
        "company": "Acme",
        "company_domain": "acme.com",
        "title": "Senior Python Engineer",
        "title_normalized": "python engineer",
        "description_text": "Build things.",
        "location_raw": "Remote - LATAM",
        "remote_type": "remote",
        "salary": {"min": 5000, "max": 7000.5, "currency": "USD", "period": "month"},
        "first_seen": T0,
        "last_seen": T0,
        "extraction_method": "ats",
        "eligibility": UNKNOWN,
    }
    data.update(overrides)
    return Offer.model_validate(data)


async def _count(engine: AsyncEngine) -> int:
    async with session_scope(engine) as s:
        return int(await s.scalar(select(func.count()).select_from(OfferRow)) or 0)


async def test_upsert_round_trip_and_refresh(migrated_engine: AsyncEngine) -> None:
    offer = make()
    async with session_scope(migrated_engine) as s:
        res = await upsert_offers(s, [offer], now=T0)
    assert (res.new, res.updated) == (1, 0)
    async with session_scope(migrated_engine) as s:
        row = await s.get(OfferRow, offer.id)
        assert row is not None
        assert row_to_offer(row) == offer

    later = T0 + timedelta(days=1)
    edited = make(title="Senior Python Engineer (Backend)", first_seen=later, last_seen=later)
    async with session_scope(migrated_engine) as s:
        row = await s.get(OfferRow, offer.id)
        assert row is not None
        row.status, row.missing_runs, row.closed_at = "closed", 2, T0
    async with session_scope(migrated_engine) as s:
        res = await upsert_offers(s, [edited], now=later)
    assert (res.new, res.updated, res.merged) == (0, 1, 0)
    async with session_scope(migrated_engine) as s:
        row = await s.get(OfferRow, offer.id)
        assert row is not None
        assert row.title == "Senior Python Engineer (Backend)"  # refreshed
        assert row.first_seen == T0 and row.last_seen == later
        assert (row.status, row.missing_runs, row.closed_at) == ("open", 0, None)


async def test_same_job_under_new_url_merges_by_fingerprint(migrated_engine: AsyncEngine) -> None:
    async with session_scope(migrated_engine) as s:
        await upsert_offers(s, [make(canonical_url="https://jobs.lever.co/acme/1")], now=T0)
    moved = make(canonical_url="https://acme.com/careers/python", employment_type="full-time")
    async with session_scope(migrated_engine) as s:
        res = await upsert_offers(s, [moved], now=T0)
    assert (res.new, res.updated, res.merged) == (0, 1, 1)
    assert await _count(migrated_engine) == 1
    async with session_scope(migrated_engine) as s:
        row = await s.scalar(select(OfferRow))
        assert row is not None
        assert row.canonical_url == "https://jobs.lever.co/acme/1"  # identity is stable
        assert row.employment_type == "full-time"


async def test_query_offers_filters(migrated_engine: AsyncEngine) -> None:
    eligible = Eligibility(verdict="eligible", confidence=0.9, regions=["LATAM"], method="rules")
    old_posting = make(
        canonical_url="https://jobs.lever.co/acme/old",
        title_normalized="old",
        date_posted=T0 - timedelta(days=60),
        eligibility=eligible,
    )
    fresh = make(
        canonical_url="https://jobs.lever.co/acme/new", title_normalized="new", eligibility=eligible
    )
    unknown = make(canonical_url="https://jobs.lever.co/acme/unk", title_normalized="unk")
    async with session_scope(migrated_engine) as s:
        await upsert_offers(s, [old_posting, fresh, unknown], now=T0)

    async with session_scope(migrated_engine) as s:
        default = await query_offers(s)
        everything = await query_offers(s, eligible_only=False)
        recent = await query_offers(s, since=T0 - timedelta(days=7))
    assert {o.title_normalized for o in default} == {"old", "new"}
    assert len(everything) == 3
    # The first poll saw the old posting today, but its posting date is 60 days ago.
    assert [o.title_normalized for o in recent] == ["new"]


async def test_ensure_company_is_idempotent(migrated_engine: AsyncEngine) -> None:
    async with session_scope(migrated_engine) as s:
        a = await ensure_company(s, name="Acme Labs", domain=None, ats="lever", slug="acme")
        b = await ensure_company(s, name="Acme Labs", domain="acme.com", ats="lever", slug="acme")
        assert a.id == b.id and b.domain == "acme.com"
        c = await ensure_company(s, name="Acme", domain="acme.com", ats="ashby", slug="acme-a")
        assert c.id == a.id  # matched by domain
        assert (await s.scalar(select(func.count()).select_from(Company))) == 1


# --- pipeline -------------------------------------------------------------------------------


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as c:
        yield c


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as r:
        r.get(url__regex=r"^https://[^/]+/robots\.txt$").respond(404)
        r.get("https://boards-api.greenhouse.io/v1/boards/acmelabs/jobs").respond(
            200, json=load_fixture("ats/greenhouse_jobs.json")
        )
        r.get("https://api.lever.co/v0/postings/globex").respond(
            200, json=load_fixture("ats/lever_postings.json")
        )
        r.get("https://api.ashbyhq.com/posting-api/job-board/missing").respond(404)
        yield r


async def test_poll_ats_end_to_end(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, router: respx.MockRouter
) -> None:
    boards: list[Any] = [
        ("greenhouse", BoardSeed(slug="acmelabs")),
        ("lever", BoardSeed(slug="globex", company="Globex Corp", domain="globex.com")),
        ("ashby", BoardSeed(slug="missing")),
    ]
    fetcher = make_fetcher(client, FakeClock())
    report = await poll_ats(migrated_engine, fetcher, boards, clock=lambda: T0)

    results = {b.slug: b for b in report.boards}
    assert (results["acmelabs"].found, results["acmelabs"].new) == (2, 2)
    assert (results["globex"].found, results["globex"].new) == (2, 2)
    assert results["missing"].error is not None and "board_not_found" in results["missing"].error
    assert await _count(migrated_engine) == 4

    async with session_scope(migrated_engine) as s:
        run = await s.get(CrawlRun, report.run_id)
        assert run is not None
        assert (run.kind, run.status, run.offers_found, run.offers_new) == (
            "poll_ats",
            "completed",
            4,
            4,
        )
        assert run.error is not None and "ashby:missing" in run.error
        companies = {c.ats_slug: c for c in (await s.scalars(select(Company))).all()}
        assert companies["globex"].name == "Globex Corp"
        assert companies["globex"].domain == "globex.com"
        assert companies["acmelabs"].name == "Acme Labs"
        lever_rows = (await s.scalars(select(OfferRow).where(OfferRow.ats == "lever"))).all()
        assert {r.company for r in lever_rows} == {"Globex Corp"}
        assert all(r.company_id == companies["globex"].id for r in lever_rows)
        assert all(r.last_seen_run_id == report.run_id for r in lever_rows)

    # Second run: nothing new, everything refreshed.
    later = T0 + timedelta(hours=6)
    report2 = await poll_ats(migrated_engine, fetcher, boards[:2], clock=lambda: later)
    assert sum(b.new for b in report2.boards) == 0
    assert sum(b.updated for b in report2.boards) == 4
    assert await _count(migrated_engine) == 4
    async with session_scope(migrated_engine) as s:
        rows = (await s.scalars(select(OfferRow))).all()
        assert {r.first_seen for r in rows} == {T0}
        assert {r.last_seen for r in rows} == {later}


async def test_poll_ats_all_boards_failing_marks_run_failed(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, router: respx.MockRouter
) -> None:
    report = await poll_ats(
        migrated_engine, make_fetcher(client), [("ashby", BoardSeed(slug="missing"))]
    )
    async with session_scope(migrated_engine) as s:
        run = await s.get(CrawlRun, report.run_id)
        assert run is not None and run.status == "failed"


async def test_poll_ats_classifies_and_remembers_companies(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, router: respx.MockRouter
) -> None:
    boards: list[Any] = [
        ("greenhouse", BoardSeed(slug="acmelabs")),
        ("lever", BoardSeed(slug="globex")),
    ]
    report = await poll_ats(migrated_engine, make_fetcher(client), boards, clock=lambda: T0)
    assert [(b.eligible, b.unknown) for b in report.boards] == [(1, 0), (1, 0)]
    async with session_scope(migrated_engine) as s:
        verdicts = {
            r.title: (r.eligibility_verdict, r.eligibility_regions)
            for r in (await s.scalars(select(OfferRow))).all()
        }
        assert verdicts == {
            "Senior Backend Engineer (Python) - LATAM": ("eligible", ["LATAM"]),
            "Staff Data Engineer": ("ineligible", ["US"]),
            "Sr. Platform Engineer": ("eligible", ["AMERICAS", "CO"]),
            "Account Executive": ("ineligible", ["US"]),
        }
        companies = (await s.scalars(select(Company))).all()
        assert {c.colombia_eligibility for c in companies} == {"confirmed_yes"}
        assert all(c.colombia_eligibility_updated_at == T0 for c in companies)
        run = await s.get(CrawlRun, report.run_id)
        assert run is not None and run.offers_eligible == 2


async def test_poll_ats_logs_llm_calls_and_does_not_pay_twice(
    migrated_engine: AsyncEngine, client: httpx.AsyncClient, router: respx.MockRouter
) -> None:
    posting = load_fixture("ats/lever_postings.json")[0]
    posting["categories"] = {"location": "Remote"}
    posting["additional"] = "<p>Join our distributed team.</p>"
    router.get("https://api.lever.co/v0/postings/hooli").respond(200, json=[posting])
    llms: list[FakeLLM] = []

    class RecordingLLM(FakeLLM):
        def __init__(self, record: CallRecorder) -> None:
            super().__init__(
                EligibilityAnswer(verdict="unknown", confidence=0.3, regions=[], evidence=None)
            )
            self.record = record

        async def structured(self, prompt: Any, schema: Any) -> Any:
            await self.record(
                CallRecord(
                    purpose=prompt.purpose,
                    model="test-model",
                    mode="strict",
                    subject_url=prompt.subject_url,
                    offer_id=prompt.offer_id,
                    prompt_tokens=100,
                    completion_tokens=10,
                    cache_hit_tokens=90,
                    cache_miss_tokens=10,
                    cost_estimate_usd=Decimal("0.0001"),
                    attempts=1,
                    success=True,
                    error=None,
                    latency_ms=5,
                )
            )
            return await super().structured(prompt, schema)

    def factory(record: CallRecorder) -> FakeLLM:
        llms.append(RecordingLLM(record))
        return llms[-1]

    boards: list[Any] = [("lever", BoardSeed(slug="hooli"))]
    for _ in range(2):
        report = await poll_ats(
            migrated_engine, make_fetcher(client), boards, clock=lambda: T0, llm_factory=factory
        )
        assert report.failed == []
    assert [llm.calls_made for llm in llms] == [1, 0]  # unchanged posting: verdict reused
    assert all(llm.closed for llm in llms)
    async with session_scope(migrated_engine) as s:
        (call,) = (await s.scalars(select(LlmCall))).all()
        assert (call.purpose, call.cache_hit_tokens) == ("eligibility", 90)
        run = await s.get(CrawlRun, call.crawl_run_id)
        assert run is not None and run.llm_calls_count == 1
        offer = await s.scalar(select(OfferRow))
        assert offer is not None and offer.eligibility_method == "llm"
        assert offer.id == call.offer_id
