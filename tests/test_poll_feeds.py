"""``poll_feeds`` end to end against Postgres: role filter, classification, dedupe, credit."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx
from fakes import load_fixture, make_fetcher, make_offer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from typer.testing import CliRunner

from cli.finder import app
from db.engine import session_scope
from db.models import Company, CrawlRun, OfferRow
from finder.feeds.config import FeedsConfig
from finder.pipeline import poll_feeds
from finder.store import upsert_offers
from offers.queries import query_offers
from offers.roles import RoleConfig, RoleFilter
from schemas.offer import Eligibility

pytestmark = pytest.mark.db

T0 = datetime(2026, 12, 17, 12, tzinfo=UTC)
CONFIG = FeedsConfig.model_validate({"jobicy": {"searches": [{"geo": "latam"}]}})
ROLES = RoleFilter(RoleConfig(include=["platform engineer*", "back end"]))


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as c:
        yield c


def _route(router: respx.MockRouter) -> None:
    router.get(url__regex=r"^https://[^/]+/robots\.txt$").respond(404)
    router.get(url__startswith="https://jobicy.com/api/jobs").respond(
        json=load_fixture("feeds/jobicy.json")
    )
    router.get("https://remoteok.com/api").respond(503, headers={"Retry-After": "9999"})


async def test_poll_feeds(migrated_engine: AsyncEngine, client: httpx.AsyncClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        _route(router)
        report = await poll_feeds(
            migrated_engine,
            make_fetcher(client),
            ["jobicy", "remoteok"],
            CONFIG,
            roles=ROLES,
            clock=lambda: T0,
        )
    jobicy, remoteok = report.boards
    assert (jobicy.found, jobicy.new, jobicy.eligible, jobicy.off_role) == (1, 1, 1, 1)
    assert remoteok.error is not None  # one failing feed doesn't stop the other
    async with session_scope(migrated_engine) as s:
        (row,) = (await s.scalars(select(OfferRow))).all()  # "Data Engineer" isn't a target role
        assert (row.source_type, row.extraction_method, row.feed) == ("feed", "feed", "jobicy")
        assert row.source_url.startswith("https://jobicy.com/")  # link back to the feed
        assert row.eligibility_verdict == "eligible"
        # The company may be a recruiter, so nothing is remembered about it.
        assert (await s.scalars(select(Company))).all() == []
        run = await s.get(CrawlRun, report.run_id)
        assert run is not None and (run.kind, run.status) == ("poll_feeds", "completed")


async def test_title_filter_applies_before_the_limit(migrated_engine: AsyncEngine) -> None:
    eligible = Eligibility(verdict="eligible", confidence=0.9, regions=["CO"], method="ats")
    offers = [
        make_offer(
            canonical_url=f"https://x.com/{i}",
            title=title,
            title_normalized=title.lower(),
            date_posted=datetime(2026, 12, 10 - i, tzinfo=UTC),
            eligibility=eligible,
        )
        for i, title in enumerate(["Account Executive", "Platform Engineer", "Backend Engineer"])
    ]
    async with session_scope(migrated_engine) as s:
        await upsert_offers(s, offers, now=T0)
        found = await query_offers(s, title_filter=ROLES.matches, limit=1)
        everything = await query_offers(s)
    assert [o.title for o in found] == ["Platform Engineer"]
    assert len(everything) == 3


def test_cli(migrated_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINDER_DATABASE_URL", migrated_database_url)
    monkeypatch.setenv("FINDER_RATE_LIMIT_PER_SECOND", "1000")
    monkeypatch.setenv("FINDER_CONFIG_DIR", str(tmp_path))
    (tmp_path / "feeds.yaml").write_text("jobicy: {searches: [{geo: latam}]}", encoding="utf-8")
    runner = CliRunner()
    with respx.mock(assert_all_called=False) as router:
        _route(router)
        result = runner.invoke(app, ["poll-feeds", "--feed", "jobicy"])
    assert result.exit_code == 0, result.output
    assert "feed:jobicy" in result.output

    (tmp_path / "roles.yaml").write_text("include: [data engineer]", encoding="utf-8")
    shown = runner.invoke(app, ["show"]).output
    assert "Data Engineer" in shown and "Platform Engineer" not in shown
    assert "https://jobicy.com/jobs/2-data-engineer" in shown
    assert "Platform Engineer" in runner.invoke(app, ["show", "--any-role"]).output

    (tmp_path / "feeds.yaml").write_text("nope: {}", encoding="utf-8")
    broken = runner.invoke(app, ["poll-feeds"])
    assert broken.exit_code == 1 and "Invalid feeds.yaml" in broken.output
