"""Job-feed adapters and ``config/feeds.yaml``, against trimmed real-shaped responses."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx
from fakes import FIXTURES, load_fixture, make_fetcher
from pydantic import ValidationError

from finder.feeds import make_feed
from finder.feeds.config import FEED_NAMES, FeedName, FeedsConfig, load_feeds
from finder.models.offer import Offer, Salary
from finder.sources.base import SourceError

NOW = datetime(2026, 12, 17, tzinfo=UTC)
ROOT = Path(__file__).resolve().parent.parent
CONFIG = FeedsConfig.model_validate(
    {
        "himalayas": {"queries": ["python"]},
        "getonbrd": {"categories": ["programming"]},
        "weworkremotely": {"categories": ["remote-programming-jobs"]},
        "jobicy": {"searches": [{"industry": "engineering", "geo": "latam"}]},
    }
)


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as r:
        r.get(url__regex=r"^https://[^/]+/robots\.txt$").respond(404)
        yield r


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as c:
        yield c


async def fetch(
    name: FeedName, client: httpx.AsyncClient, config: FeedsConfig = CONFIG
) -> list[Offer]:
    return await make_feed(name, make_fetcher(client), config, clock=lambda: NOW).fetch_offers()


def _check_common(offers: list[Offer], feed: str) -> None:
    for offer in offers:
        assert (offer.source_type, offer.extraction_method, offer.feed) == ("feed", "feed", feed)
        assert offer.ats is None and offer.company_domain is None
        assert offer.first_seen == NOW


async def test_himalayas(router: respx.MockRouter, client: httpx.AsyncClient) -> None:
    route = router.get(url__startswith="https://himalayas.app/jobs/api/search").respond(
        json=load_fixture("feeds/himalayas.json")
    )
    offers = await fetch("himalayas", client)
    assert route.call_count == 2  # with and without worldwide jobs
    assert all("page=" not in str(c.request.url) for c in route.calls)  # robots.txt disallows it
    _check_common(offers, "himalayas")
    first, worldwide = offers[:2]
    assert (first.title, first.company) == ("Senior Python Engineer", "Acme")
    assert first.location_raw == "Argentina | Colombia"
    assert first.salary == Salary(min=90000, max=120000, currency="USD", period="year")
    assert first.remote_type == "remote" and "- Python" in first.description_text
    assert first.date_posted == datetime.fromtimestamp(1765900000, UTC)
    assert worldwide.location_raw == "Worldwide" and worldwide.salary is None


async def test_getonbrd(router: respx.MockRouter, client: httpx.AsyncClient) -> None:
    router.get(url__startswith="https://www.getonbrd.com/api/v0/categories/programming").respond(
        json=load_fixture("feeds/getonbrd.json")
    )
    offers = await fetch("getonbrd", client)
    _check_common(offers, "getonbrd")
    anywhere, local, hybrid = offers
    assert (anywhere.location_raw, anywhere.remote_type) == ("Anywhere in the world", "remote")
    assert anywhere.salary == Salary(min=4000, max=5000, currency="USD", period="month")
    assert "Somos Acme & asociados." in anywhere.description_text
    assert "Funciones" in anywhere.description_text
    assert (local.location_raw, local.remote_type) == ("Chile | Colombia", "remote")
    assert (hybrid.location_raw, hybrid.remote_type) == ("Santiago | Chile", "hybrid")


async def test_weworkremotely(router: respx.MockRouter, client: httpx.AsyncClient) -> None:
    xml = (FIXTURES / "feeds/weworkremotely.xml").read_bytes()
    router.get("https://weworkremotely.com/categories/remote-programming-jobs.rss").respond(
        content=xml
    )
    offers = await fetch("weworkremotely", client)
    _check_common(offers, "weworkremotely")
    assert [(o.company, o.title, o.location_raw) for o in offers] == [
        ("Acme", "Senior Python Developer", "Anywhere in the World"),
        # The "headquarters" of an imported posting is its real location.
        ("Globex", "Backend Engineer: Payments", "Remote, Canada"),
        ("Initech", "SRE", "USA Only"),
    ]
    assert offers[0].date_posted == datetime(2026, 12, 11, 10, tzinfo=UTC)


async def test_jobicy(router: respx.MockRouter, client: httpx.AsyncClient) -> None:
    route = router.get(url__startswith="https://jobicy.com/api/jobs").respond(
        json=load_fixture("feeds/jobicy.json")
    )
    offers = await fetch("jobicy", client)
    assert dict(route.calls[0].request.url.params)["geo"] == "latam"
    _check_common(offers, "jobicy")
    assert [o.location_raw for o in offers] == ["LATAM | Canada | USA", "Anywhere"]
    assert offers[0].salary == Salary(min=140000, max=180000, currency="USD", period="year")
    assert offers[1].employment_type == "contractor"


async def test_remoteok(router: respx.MockRouter, client: httpx.AsyncClient) -> None:
    router.get("https://remoteok.com/api").respond(json=load_fixture("feeds/remoteok.json"))
    offers = await fetch("remoteok", client)
    _check_common(offers, "remoteok")
    assert [(o.title, o.location_raw) for o in offers] == [
        ("Backend Engineer", "Latin America"),
        ("SRE", None),
    ]
    assert offers[0].salary is None  # 0 means unknown
    assert offers[1].salary == Salary(min=100000, max=150000, currency="USD", period="year")


async def test_hackernews(router: respx.MockRouter, client: httpx.AsyncClient) -> None:
    router.get(url__regex=r"hn\.algolia\.com.*tags=story").respond(
        json=load_fixture("feeds/hn_stories.json")
    )
    comments = router.get(url__regex=r"hn\.algolia\.com.*story_800").respond(
        json=load_fixture("feeds/hn_comments.json")
    )
    offers = await fetch("hackernews", client)
    assert comments.called  # the newest "Who is hiring?", not "Who wants to be hired?"
    _check_common(offers, "hackernews")
    remote, onsite = offers  # replies and small talk are skipped
    assert (remote.company, remote.title) == ("Acme (YC S21)", "Senior Backend Engineer")
    assert (remote.location_raw, remote.remote_type) == ("REMOTE (LATAM)", "remote")
    assert remote.source_url == "https://news.ycombinator.com/item?id=801"
    assert remote.apply_url == "https://jobs.ashbyhq.com/acme"
    assert "someone" not in remote.model_dump_json()  # comment authors aren't stored
    assert onsite.remote_type == "onsite"


async def test_one_failing_query_keeps_the_others(
    router: respx.MockRouter, client: httpx.AsyncClient
) -> None:
    config = FeedsConfig.model_validate({"jobicy": {"searches": [{"geo": "a"}, {"geo": "b"}]}})
    router.get(url__regex="geo=a").respond(500)
    router.get(url__regex="geo=b").respond(json=load_fixture("feeds/jobicy.json"))
    assert len(await fetch("jobicy", client, config)) == 2


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (httpx.Response(500), "http_error"),
        (httpx.Response(200, text="<html>"), "invalid_json"),
        (httpx.Response(200, json={"error": "x"}), "unexpected_payload"),
        (httpx.Response(200, json={"jobs": "none"}), "unexpected_payload"),
    ],
)
async def test_nothing_loads(
    router: respx.MockRouter, client: httpx.AsyncClient, response: httpx.Response, reason: str
) -> None:
    router.get(url__startswith="https://jobicy.com/api/jobs").mock(return_value=response)
    with pytest.raises(SourceError) as exc:
        await fetch("jobicy", client)
    assert exc.value.reason == reason


async def test_invalid_rss(router: respx.MockRouter, client: httpx.AsyncClient) -> None:
    router.get(url__startswith="https://weworkremotely.com/").respond(text="<html>")
    with pytest.raises(SourceError) as exc:
        await fetch("weworkremotely", client)
    assert exc.value.reason == "invalid_xml"


def test_feeds_config(tmp_path: Path) -> None:
    assert load_feeds(tmp_path / "missing.yaml").enabled() == list(FEED_NAMES)
    path = tmp_path / "feeds.yaml"
    path.write_text("jobicy: {enabled: false}\n", encoding="utf-8")
    assert "jobicy" not in load_feeds(path).enabled()
    path.write_text("remotive: {enabled: true}\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_feeds(path)


def test_shipped_config_is_valid() -> None:
    assert load_feeds(ROOT / "config/feeds.yaml").enabled() == list(FEED_NAMES)
