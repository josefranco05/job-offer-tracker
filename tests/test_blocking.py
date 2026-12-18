"""Challenges, login walls and what is remembered about each host (CLAUDE.md §3)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from fakes import FakeClock, load_page, make_fetcher
from sqlalchemy.ext.asyncio import AsyncEngine

from db.engine import session_scope
from db.models import Domain
from finder.crawl.blocks import detect_challenge, detect_login_wall, is_login_url
from finder.crawl.domains import DomainOptions, load_domain_options, rate_overrides
from finder.crawl.fetcher import BlockedError, HostOutcome, SkippedError
from finder.crawl.ratelimit import RateLimiter
from finder.crawl.robots import StoredRobots
from finder.crawl.state import DomainState

T0 = datetime(2026, 12, 17, 12, tzinfo=UTC)
ARTICLE = "<p>We build software for people who send invoices.</p>" * 100


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as c:
        yield c


def _response(
    status: int, html: str, url: str = "https://a.com/", **headers: str
) -> httpx.Response:
    return httpx.Response(status, html=html, headers=headers, request=httpx.Request("GET", url))


@pytest.mark.parametrize(
    ("status", "html", "expected"),
    [
        (403, load_page("cloudflare.html"), "challenge"),
        (200, load_page("cloudflare.html"), "challenge"),
        (403, "<title>Denied</title><div class='g-recaptcha'></div>", "captcha"),
        (403, '<script src="/cdn-cgi/challenge-platform/x.js"></script>', "challenge"),
        (429, '<script src="/_Incapsula_Resource?x"></script>', "challenge"),
        # Normal pages of protected sites, or with a CAPTCHA on a form.
        (200, f"{ARTICLE}<script src='/cdn-cgi/challenge-platform/x.js'></script>", None),
        (200, f"{ARTICLE}<div class='g-recaptcha'></div>", None),
        (404, "<title>Not found</title>", None),
        (403, "<title>Forbidden</title>", None),
    ],
)  # fmt: skip
def test_detect_challenge(status: int, html: str, expected: str | None) -> None:
    assert detect_challenge(_response(status, html)) == expected


def test_detect_challenge_header_and_other_types() -> None:
    assert detect_challenge(_response(403, "", **{"cf-mitigated": "challenge"})) == (
        "challenge:cloudflare"
    )
    api = httpx.Response(403, json={"error": "Just a moment"})
    assert detect_challenge(api) is None


def test_login_walls() -> None:
    assert detect_login_wall("https://a.com/jobs", _response(200, "", "https://a.com/login?n=1"))
    assert detect_login_wall("https://a.com/jobs", _response(200, "", "https://sso.a.com/"))
    assert detect_login_wall("https://a.com/jobs", _response(401, ""))
    assert detect_login_wall("https://a.com/jobs", _response(200, "", "https://a.com/jobs")) is None
    assert not is_login_url("https://a.com/careers/login-engineer")
    assert not is_login_url("https://a.com/blog/logins")


@respx.mock
async def test_challenged_host_is_never_asked_again(client: httpx.AsyncClient) -> None:
    respx.get("https://a.com/robots.txt").respond(404)
    page = respx.get("https://a.com/jobs").respond(403, html=load_page("cloudflare.html"))
    fetcher = make_fetcher(client)
    with pytest.raises(BlockedError):
        await fetcher.get("https://a.com/jobs")
    with pytest.raises(SkippedError, match="domain_blocked"):
        await fetcher.get("https://a.com/jobs")
    assert page.call_count == 1  # no retry, no second try
    assert fetcher.blocked == {"a.com": "challenge"}


@respx.mock
async def test_outcomes(client: httpx.AsyncClient) -> None:
    for host in "abc":
        respx.get(f"https://{host}.com/robots.txt").respond(404)
    respx.get("https://a.com/").respond(200)
    respx.get("https://b.com/").respond(403)
    respx.get("https://c.com/").mock(side_effect=httpx.ConnectError("down"))
    fetcher = make_fetcher(client, max_retries=0)
    await fetcher.get("https://a.com/")
    await fetcher.get("https://b.com/")
    with pytest.raises(Exception, match="retries_exhausted"):
        await fetcher.get("https://c.com/")
    assert fetcher.outcomes == {
        "a.com": HostOutcome(answered=1),
        "b.com": HostOutcome(refused=1),
        "c.com": HostOutcome(unreachable=1),
    }


# --- Remembered between runs --------------------------------------------------------------


@pytest.mark.db
async def test_robots_are_stored(migrated_engine: AsyncEngine) -> None:
    now = T0
    state = DomainState(migrated_engine, clock=lambda: now)
    assert await state.load_robots("a.com") is None
    await state.save_robots("a.com", StoredRobots(200, "User-agent: *", 3600), 2.0)
    await state.save_robots("a.com", StoredRobots(404, None, 3600), None)
    now = T0 + timedelta(minutes=20)
    assert await state.load_robots("a.com") == StoredRobots(404, None, 2400)


async def _domain(engine: AsyncEngine, host: str) -> Domain:
    async with session_scope(engine) as s:
        row = await s.get(Domain, host)
    assert row is not None
    return row


@pytest.mark.db
async def test_blocked_after_three_failed_runs_in_a_row(migrated_engine: AsyncEngine) -> None:
    state = DomainState(migrated_engine, clock=lambda: T0)
    refused, fine = {"a.com": HostOutcome(refused=2)}, {"a.com": HostOutcome(answered=1)}
    for outcomes in (refused, refused, fine, refused, refused):
        await state.save_outcomes(outcomes, {}, block_after=3)
    assert await state.blocked_hosts() == []  # never three in a row
    await state.save_outcomes(refused, {}, block_after=3)
    assert await state.blocked_hosts() == ["a.com"]
    row = await _domain(migrated_engine, "a.com")
    assert (row.block_reason, row.blocked_at) == ("failed_3_runs", T0)


@pytest.mark.db
async def test_challenge_blocks_at_once(migrated_engine: AsyncEngine) -> None:
    state = DomainState(migrated_engine, clock=lambda: T0)
    outcomes = {"a.com": HostOutcome(answered=5)}
    await state.save_outcomes(outcomes, {"a.com": "captcha"}, block_after=3)
    # A later run knows it as blocked already; the reason is kept.
    await state.save_outcomes({}, {"a.com": "blocked_before"}, block_after=3)
    assert (await _domain(migrated_engine, "a.com")).block_reason == "captcha"


@pytest.mark.db
async def test_being_offline_blocks_nobody(migrated_engine: AsyncEngine) -> None:
    state = DomainState(migrated_engine, clock=lambda: T0)
    down = HostOutcome(unreachable=1)
    for _ in range(3):
        await state.save_outcomes({"a.com": down, "b.com": down}, {}, block_after=3)
    assert await state.blocked_hosts() == []
    for _ in range(3):  # now only a.com is down
        await state.save_outcomes(
            {"a.com": down, "b.com": HostOutcome(answered=1)}, {}, block_after=3
        )
    assert await state.blocked_hosts() == ["a.com"]


# --- domains.yaml -------------------------------------------------------------------------


def test_domain_options(tmp_path: Path) -> None:
    path = tmp_path / "domains.yaml"
    assert load_domain_options(path) == {}
    path.write_text("{}", encoding="utf-8")
    assert load_domain_options(path) == {}
    path.write_text(
        "Acme.com: {rate_limit_per_second: 0.5, max_pages: 9}\nb.com:\n", encoding="utf-8"
    )
    options = load_domain_options(path)
    assert options == {
        "acme.com": DomainOptions(rate_limit_per_second=0.5, max_pages=9),
        "b.com": DomainOptions(),
    }
    assert rate_overrides(options) == {"acme.com": 0.5}
    for wrong in ("a.com: {rate: 1}", "a.com: {rate_limit_per_second: 0}", "[a.com]"):
        path.write_text(wrong, encoding="utf-8")
        with pytest.raises(ValueError):
            load_domain_options(path)


def test_rate_override_covers_subdomains() -> None:
    clock = FakeClock()
    limiter = RateLimiter(
        1.0, overrides={"acme.com": 0.5, "api.acme.com": 4}, clock=clock, sleep=clock.sleep
    )
    assert limiter.interval("www.acme.com") == 2
    assert limiter.interval("api.acme.com") == 0.25
    assert limiter.interval("notacme.com") == 1
    assert limiter.interval("acme.com", crawl_delay=10) == 10
