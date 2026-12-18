"""Crawl primitives used by ATS polling: blocklist, robots.txt, rate limit, retries."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx
from fakes import FakeClock, make_fetcher

from finder.config import FinderSettings
from finder.crawl.blocklist import Blocklist
from finder.crawl.fetcher import FetchError, SkippedError, parse_retry_after
from finder.crawl.ratelimit import RateLimiter
from finder.pipeline import open_fetcher

ROBOTS_ALLOW = "User-agent: *\nAllow: /\n"


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as c:
        yield c


# --- blocklist ------------------------------------------------------------------------------


def test_blocklist_matches_domain_and_subdomains(tmp_path: Path) -> None:
    path = tmp_path / "blocklist.txt"
    path.write_text("# comment\nlinkedin.com\n  indeed.com  # trailing\n\n", encoding="utf-8")
    bl = Blocklist.load(path)
    assert bl.is_blocked("https://www.linkedin.com/jobs/view/1")
    assert bl.is_blocked("co.indeed.com")
    assert not bl.is_blocked("https://notlinkedin.com/")
    assert not bl.is_blocked("https://jobs.lever.co/acme")


def test_repo_blocklist_has_starter_entries() -> None:
    from finder.config import PROJECT_ROOT  # noqa: PLC0415

    bl = Blocklist.load(PROJECT_ROOT / "config" / "blocklist.txt")
    for domain in ("linkedin.com", "indeed.com", "glassdoor.com", "ziprecruiter.com"):
        assert bl.is_blocked(domain)


async def test_blocklisted_url_is_never_requested(client: httpx.AsyncClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        route = router.get(url__regex=r".*").respond(200)
        fetcher = make_fetcher(client, blocklist=["linkedin.com"])
        with pytest.raises(SkippedError) as exc:
            await fetcher.get("https://www.linkedin.com/jobs/1")
        assert exc.value.reason == "blocklist"
        assert not route.called


# --- rate limit -----------------------------------------------------------------------------


async def test_rate_limiter_spaces_requests_per_host() -> None:
    clock = FakeClock()
    limiter = RateLimiter(1.0, overrides={"slow.example": 0.25}, clock=clock, sleep=clock.sleep)
    for _ in range(3):
        await limiter.acquire("a.example")
    await limiter.acquire("b.example")  # other host: no wait
    assert clock.sleeps == [1.0, 1.0]
    await limiter.acquire("slow.example")
    await limiter.acquire("slow.example")
    assert clock.sleeps[-1] == 4.0  # per-domain override
    await limiter.acquire("c.example", crawl_delay=5)
    await limiter.acquire("c.example", crawl_delay=5)
    assert clock.sleeps[-1] == 5.0  # Crawl-delay above the default rate is honored


async def test_rate_limiter_no_wait_after_idle() -> None:
    clock = FakeClock()
    limiter = RateLimiter(1.0, clock=clock, sleep=clock.sleep)
    await limiter.acquire("a.example")
    clock.now += 10
    await limiter.acquire("a.example")
    assert clock.sleeps == []


# --- robots.txt -----------------------------------------------------------------------------


async def test_robots_disallow_is_respected(client: httpx.AsyncClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get("https://api.example/robots.txt").respond(
            200, text="User-agent: *\nDisallow: /private/\nCrawl-delay: 3\n"
        )
        ok = router.get("https://api.example/public/jobs").respond(200, json=[])
        private = router.get("https://api.example/private/jobs").respond(200, json=[])
        clock = FakeClock()
        fetcher = make_fetcher(client, clock)
        with pytest.raises(SkippedError) as exc:
            await fetcher.get("https://api.example/private/jobs")
        assert exc.value.reason == "robots_disallow"
        assert not private.called
        await fetcher.get("https://api.example/public/jobs")
        await fetcher.get("https://api.example/public/jobs")
        assert ok.call_count == 2
        assert router.routes[0].call_count == 1  # robots.txt cached
        assert clock.sleeps[-1] == 3.0  # Crawl-delay honored


@pytest.mark.parametrize(("status", "allowed"), [(404, True), (403, True), (500, False)])
async def test_robots_fetch_failures(client: httpx.AsyncClient, status: int, allowed: bool) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get("https://api.example/robots.txt").respond(status)
        target = router.get("https://api.example/jobs").respond(200, json=[])
        fetcher = make_fetcher(client)
        if allowed:
            await fetcher.get("https://api.example/jobs")
            assert target.called
        else:
            with pytest.raises(SkippedError):
                await fetcher.get("https://api.example/jobs")
            assert not target.called


async def test_robots_unreachable_disallows(client: httpx.AsyncClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get("https://api.example/robots.txt").mock(side_effect=httpx.ConnectError("down"))
        target = router.get("https://api.example/jobs").respond(200)
        with pytest.raises(SkippedError):
            await make_fetcher(client).get("https://api.example/jobs")
        assert not target.called


# --- retries --------------------------------------------------------------------------------


async def test_concurrent_requests_share_one_robots_fetch(client: httpx.AsyncClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        robots = router.get("https://api.example/robots.txt").respond(200, text=ROBOTS_ALLOW)
        router.get(url__regex=r"https://api\.example/jobs/\d").respond(200)
        fetcher = make_fetcher(client)
        await asyncio.gather(*(fetcher.get(f"https://api.example/jobs/{i}") for i in range(5)))
        assert robots.call_count == 1


async def test_robots_redirect_into_blocklist_is_not_followed(client: httpx.AsyncClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get("https://api.example/robots.txt").respond(
            301, headers={"Location": "https://www.linkedin.com/robots.txt"}
        )
        blocked = router.get("https://www.linkedin.com/robots.txt").respond(200, text=ROBOTS_ALLOW)
        jobs = router.get("https://api.example/jobs").respond(200)
        with pytest.raises(SkippedError) as exc:
            await make_fetcher(client, blocklist=["linkedin.com"]).get("https://api.example/jobs")
        assert exc.value.reason == "robots_disallow"
        assert not blocked.called
        assert not jobs.called


async def test_robots_redirects_are_followed_then_given_up(client: httpx.AsyncClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get("https://api.example/robots.txt").respond(
            301, headers={"Location": "https://cdn.example/robots.txt"}
        )
        router.get("https://cdn.example/robots.txt").respond(
            200, text="User-agent: *\nDisallow: /private\n"
        )
        router.get("https://api.example/jobs").respond(200)
        fetcher = make_fetcher(client)
        assert (await fetcher.get("https://api.example/jobs")).status_code == 200
        with pytest.raises(SkippedError):
            await fetcher.get("https://api.example/private/x")

    with respx.mock(assert_all_called=False) as router:  # endless loop → treated as unavailable
        router.get("https://loop.example/robots.txt").respond(
            302, headers={"Location": "https://loop.example/robots.txt"}
        )
        router.get("https://loop.example/jobs").respond(200)
        resp = await make_fetcher(client).get("https://loop.example/jobs")
        assert resp.status_code == 200


async def test_backoff_on_429_honors_retry_after(client: httpx.AsyncClient) -> None:
    with respx.mock() as router:
        router.get("https://api.example/robots.txt").respond(200, text=ROBOTS_ALLOW)
        router.get("https://api.example/jobs").mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "7"}),
                httpx.Response(503),
                httpx.Response(200, json={"ok": True}),
            ]
        )
        clock = FakeClock()
        resp = await make_fetcher(client, clock).get("https://api.example/jobs")
        assert resp.json() == {"ok": True}
        # 1s spacing after robots, Retry-After 7s, then exponential backoff (2s on attempt 2)
        assert 7.0 in clock.sleeps
        assert 2.0 in clock.sleeps


async def test_exponential_backoff_then_give_up(client: httpx.AsyncClient) -> None:
    with respx.mock() as router:
        router.get("https://api.example/robots.txt").respond(200, text=ROBOTS_ALLOW)
        jobs = router.get("https://api.example/jobs").respond(503)
        clock = FakeClock()
        fetcher = make_fetcher(client, clock, rate=1000.0, max_retries=3)
        with pytest.raises(FetchError) as exc:
            await fetcher.get("https://api.example/jobs")
        assert exc.value.reason == "retries_exhausted"
        assert exc.value.status == 503
        assert jobs.call_count == 4
        backoffs = [s for s in clock.sleeps if s >= 1]
        assert backoffs == [1.0, 2.0, 4.0]


async def test_retry_after_longer_than_cap_gives_up(client: httpx.AsyncClient) -> None:
    with respx.mock() as router:
        router.get("https://api.example/robots.txt").respond(200, text=ROBOTS_ALLOW)
        jobs = router.get("https://api.example/jobs").respond(429, headers={"Retry-After": "3600"})
        clock = FakeClock()
        with pytest.raises(FetchError):
            await make_fetcher(client, clock, max_backoff=60).get("https://api.example/jobs")
        assert jobs.call_count == 1
        assert max(clock.sleeps, default=0) < 60


async def test_network_errors_are_retried(client: httpx.AsyncClient) -> None:
    with respx.mock() as router:
        router.get("https://api.example/robots.txt").respond(200, text=ROBOTS_ALLOW)
        router.get("https://api.example/jobs").mock(
            side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200, json=[])]
        )
        resp = await make_fetcher(client).get("https://api.example/jobs")
        assert resp.status_code == 200


async def test_redirect_hops_are_rechecked(client: httpx.AsyncClient) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get("https://api.example/robots.txt").respond(200, text=ROBOTS_ALLOW)
        router.get("https://api.example/jobs").respond(
            302, headers={"Location": "https://www.linkedin.com/jobs"}
        )
        blocked = router.get("https://www.linkedin.com/jobs").respond(200)
        with pytest.raises(SkippedError):
            await make_fetcher(client, blocklist=["linkedin.com"]).get("https://api.example/jobs")
        assert not blocked.called


async def test_cookies_are_not_kept() -> None:
    seen: list[str | None] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("cookie"))
        cookie = "city=Bogot\u00e1".encode("latin-1")
        return httpx.Response(200, headers=[(b"set-cookie", cookie)])

    settings = FinderSettings(rate_limit_per_second=1000)
    async with open_fetcher(settings, transport=httpx.MockTransport(answer)) as fetcher:
        await fetcher.get("https://a.com/1")
        await fetcher.get("https://a.com/2")
    assert seen == [None] * 3  # robots.txt and both pages


def test_parse_retry_after() -> None:
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    assert parse_retry_after("120") == 120.0
    assert parse_retry_after("Tue, 01 Dec 2026 12:00:30 GMT", now=now) == 30.0
    assert parse_retry_after("garbage") is None
    assert parse_retry_after(None) is None
