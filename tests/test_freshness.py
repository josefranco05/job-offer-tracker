"""Closing offers that are gone, `stats`, `explain` and the whole `finder run`."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fakes import load_fixture, load_page, make_fetcher, make_offer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from typer.testing import CliRunner

from cli.finder import app
from db.engine import create_engine, session_scope
from db.llm_calls import record_llm_call
from db.models import CrawlRun, Domain, OfferRow
from finder.freshness import refresh
from finder.stats import collect_stats, explain_offer
from finder.store import upsert_offers
from llm.base import CallRecord
from schemas.offer import Eligibility, Offer

pytestmark = pytest.mark.db

T0 = datetime(2026, 12, 17, 12, tzinfo=UTC)
ELIGIBLE = Eligibility(
    verdict="eligible", confidence=0.9, regions=["LATAM"], method="rules", evidence="Remote, LATAM"
)
UNKNOWN = Eligibility(verdict="unknown", confidence=0, regions=[], method="rules")


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as c:
        yield c


def _feed_offer(name: str, feed: str = "jobicy", **overrides: Any) -> Offer:
    fields: dict[str, Any] = {
        "canonical_url": f"https://{feed}.com/{name}",
        "source_type": "feed",
        "extraction_method": "feed",
        "ats": None,
        "feed": feed,
        "title": f"Python Engineer {name}",
        "title_normalized": f"python engineer {name}",
        "eligibility": ELIGIBLE,
    }
    return make_offer(**(fields | overrides))


async def _open_names(engine: AsyncEngine) -> set[str]:
    async with session_scope(engine) as s:
        rows = await s.scalars(select(OfferRow).where(OfferRow.status == "open"))
        return {row.canonical_url.rsplit("/", 1)[-1] for row in rows}


async def test_refresh(migrated_engine: AsyncEngine, client: httpx.AsyncClient) -> None:
    ages = {
        timedelta(days=46): [_feed_offer("ancient", eligibility=UNKNOWN)],
        timedelta(days=5): [
            _feed_offer("alive"),
            _feed_offer("gone"),
            _feed_offer("broken"),
            _feed_offer("nobody-cares", eligibility=UNKNOWN),
            _feed_offer("comment", feed="hackernews"),
        ],
        timedelta(hours=3): [_feed_offer("fresh")],
    }
    async with session_scope(migrated_engine) as s:
        for age, offers in ages.items():
            seen = {"first_seen": T0 - age, "last_seen": T0 - age}
            await upsert_offers(s, [o.model_copy(update=seen) for o in offers], now=T0 - age)
    with respx.mock(assert_all_called=False) as router:
        router.get("https://jobicy.com/robots.txt").respond(404)
        alive = router.get("https://jobicy.com/alive").respond(200)
        gone = router.get("https://jobicy.com/gone").respond(410)
        router.get("https://jobicy.com/fresh").respond(200)
        broken = router.get("https://jobicy.com/broken").respond(503)

        async def run(now: datetime) -> int:
            report = await refresh(
                migrated_engine, make_fetcher(client, max_retries=0), clock=lambda: now
            )
            return sum(b.closed for b in report.boards)

        assert await run(T0) == 2
        everything = {"alive", "broken", "nobody-cares", "comment", "fresh"}
        assert await _open_names(migrated_engine) == everything
        # The next day only the page that didn't answer is asked again.
        assert await run(T0 + timedelta(days=1)) == 0
        assert (alive.call_count, gone.call_count, broken.call_count) == (1, 1, 2)
        assert await run(T0 + timedelta(days=3, hours=1)) == 0
        assert alive.call_count == 2


async def test_stats_and_explain(migrated_engine: AsyncEngine) -> None:
    offers = [
        _feed_offer("a", company="Acme"),
        _feed_offer("b", company="Acme"),
        _feed_offer("c", company="Globex", eligibility=UNKNOWN),
        _feed_offer("d", title="Account Executive"),
        make_offer(eligibility=UNKNOWN),
    ]
    call = CallRecord(
        purpose="eligibility",
        model="m",
        mode="strict",
        subject_url=None,
        offer_id=offers[0].id,
        prompt_tokens=1000,
        completion_tokens=50,
        cache_hit_tokens=800,
        cache_miss_tokens=200,
        cost_estimate_usd=Decimal("0.002"),
        attempts=1,
        success=True,
        error=None,
        latency_ms=10,
    )
    async with session_scope(migrated_engine) as s:
        await upsert_offers(s, offers, now=T0)
        s.add(Domain(domain="b.com", status="blocked", block_reason="captcha", blocked_at=T0))
        s.add(Domain(domain="c.com", source="directory"))
        s.add(CrawlRun(kind="crawl", params={}))
        await record_llm_call(s, call, run_id=None)
    async with session_scope(migrated_engine) as s:
        stats = await collect_stats(s, is_target=lambda title: "Python" in title)
        found = await explain_offer(s, f" {offers[0].id.upper()} ")
        assert await explain_offer(s, "nope") is None
    jobicy, lever = stats.sources
    assert (jobicy.source, jobicy.open, jobicy.eligible, jobicy.unknown) == (
        "feed: jobicy",
        3,
        2,
        1,
    )
    assert jobicy.rate == pytest.approx(2 / 3) and jobicy.last_eligible == offers[0].first_seen
    assert (lever.source, lever.eligible, lever.last_eligible) == ("ats: lever", 0, None)
    assert stats.companies == [("Acme", 2)]
    assert stats.blocked == [("b.com", "captcha", T0)]
    assert stats.sites == [("not crawled yet", 1)]
    (usage,) = stats.llm
    assert (usage.purpose, usage.calls, usage.failed) == ("eligibility", 1, 0)
    assert (usage.cache_hit_tokens, usage.cost_usd) == (800, Decimal("0.002"))
    assert found is not None
    assert found.offer.eligibility.evidence == "Remote, LATAM"
    assert len(found.llm_calls) == 1


# --- CLI ----------------------------------------------------------------------------------


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, migrated_database_url: str) -> Path:
    files = {
        "seeds.yaml": "ats: {lever: [globex]}\ndomains: [acme.com]\n",
        "feeds.yaml": "jobicy: {searches: [{geo: latam}]}\n",
        "blocklist.txt": "linkedin.com\n",
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    monkeypatch.setenv("FINDER_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("FINDER_RATE_LIMIT_PER_SECOND", "1000")
    monkeypatch.setenv("FINDER_BROWSER", "false")
    return tmp_path


@pytest.fixture
def network() -> Iterator[respx.MockRouter]:
    home = "https://acme.com"
    with respx.mock(assert_all_called=False) as r:
        r.get("https://jobicy.com/api/v2/remote-jobs").respond(json={})
        r.get(url__regex=r"/robots\.txt$").respond(404)
        r.get(url__startswith="https://jobicy.com/api/jobs").respond(
            json=load_fixture("feeds/jobicy.json")
        )
        r.get("https://api.lever.co/v0/postings/globex").respond(
            json=load_fixture("ats/lever_postings.json")
        )
        r.get(f"{home}/careers").respond(html=load_page("listing.html"))
        r.get(f"{home}/careers/senior-python-engineer").respond(
            html=load_page("posting_jsonld.html")
        )
        r.route().respond(404)
        yield r


def _invoke(*args: str) -> tuple[int, str]:
    result = CliRunner().invoke(app, list(args))
    return result.exit_code, result.output


def test_run_show_explain_stats(config_dir: Path, network: respx.MockRouter) -> None:
    code, output = _invoke("run")
    # The company directory is unreachable here; the other stages go on regardless.
    assert code == 0, output
    for stage in ("feeds: ", "discovery: ", "crawl: 1 sites", "ats: ", "freshness: 0 closed"):
        assert stage in output

    code, output = _invoke("show", "--any-role", "--format", "json")
    offers = {o["title"]: o for o in json.loads(output)}
    assert {o["source_type"] for o in offers.values()} == {"feed", "ats_api", "crawl"}

    crawled = offers["Senior Python Engineer"]
    code, output = _invoke("explain", crawled["id"])
    assert code == 0
    assert "eligible" in output and "Colombia" in output and "jsonld" in output
    assert _invoke("explain", "nope")[0] == 1

    code, output = _invoke("stats")
    assert code == 0
    for text in ("feed: jobicy", "ats: lever", "crawled sites", "Recent runs", "freshness"):
        assert text in output


def test_a_failing_stage_does_not_stop_the_rest(
    config_dir: Path, network: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: object, **__: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("finder.runs.crawl", broken)
    code, output = _invoke("run")
    assert code == 1
    assert "crawl: failed: RuntimeError: boom" in output and "freshness: 0 closed" in output


def test_crawl_command(config_dir: Path, network: respx.MockRouter) -> None:
    code, output = _invoke("crawl", "--max-pages", "30", "--max-depth", "2")
    assert code == 0, output
    assert "acme.com" in output
    code, output = _invoke("crawl")
    assert code == 1 and "No sites are due" in output  # crawled a moment ago
    assert _invoke("crawl", "--domain", "acme.com")[0] == 0  # asked for by name: due or not

    code, output = _invoke("crawl", "--domain", "www.linkedin.com")
    assert code == 1 and "blocklist" in output
    assert _invoke("crawl", "--domain", "not a domain")[0] == 2


def test_blocked_domain_is_not_crawled(config_dir: Path, migrated_database_url: str) -> None:
    async def block() -> None:
        engine = create_engine(migrated_database_url)
        async with session_scope(engine) as s:
            s.add(Domain(domain="acme.com", status="blocked", block_reason="captcha"))
        await engine.dispose()

    asyncio.run(block())
    with respx.mock:  # any request would fail the test
        code, output = _invoke("crawl", "--domain", "acme.com")
    assert code == 1 and "marked as blocked" in output
    assert "captcha" in _invoke("stats")[1]
