"""robots.txt rules (RFC 9309) and the persistent cache."""

from __future__ import annotations

import httpx
import pytest
from fakes import UA, FakeClock

from finder.crawl.robots import RobotsCache, RobotsRules, StoredRobots

# Shaped like himalayas.app's.
HIMALAYAS = """
User-Agent: *
Allow: /
Disallow: /jobs?*&q=
Disallow: /jobs*&page=
Disallow: /jobs/*?page=
Sitemap: https://himalayas.app/sitemap.xml
"""


@pytest.mark.parametrize(
    ("robots", "path", "expected"),
    [
        ("", "/x", True),
        ("User-agent: *\nDisallow:", "/x", True),
        ("User-agent: *\nDisallow: /", "/x", False),
        ("User-agent: *\nDisallow: /", "/robots.txt", True),
        ("User-agent: *\nDisallow: /api/*", "/api/remote-jobs", False),
        # Longest match wins whatever the order; Allow wins ties.
        ("User-agent: *\nAllow: /\nDisallow: /private", "/private/1", False),
        ("User-agent: *\nDisallow: /jobs\nAllow: /jobs/open", "/jobs/open/1", True),
        ("User-agent: *\nDisallow: /a\nAllow: /a", "/a", True),
        ("User-agent: *\nDisallow: /*.pdf$", "/jd.pdf", False),
        ("User-agent: *\nDisallow: /*.pdf$", "/jd.pdf?x=1", True),
        ("User-agent: *\nDisallow: /%7Ejoe", "/~joe/x", False),
        (HIMALAYAS, "/jobs/api/search?country=CO&q=python", True),
        (HIMALAYAS, "/jobs/api/search?country=CO&page=2", False),
        (HIMALAYAS, "/jobs/python?page=2", False),
        # Other agents' groups don't apply; groups for one agent are merged.
        ("User-agent: GPTBot\nDisallow: /", "/x", True),
        ("User-agent: *\nAllow: /\n\nUser-agent: X\nDisallow: /\n\nUser-agent: *\nDisallow: /x",
         "/x", False),
        ("User-agent: A\nUser-agent: *\nDisallow: /x", "/x", False),
        ("User-agent: Mozilla\nDisallow: /x\n\nUser-agent: *\nAllow: /", "/x", False),
        ("Disallow: /x  # before any group", "/x", True),
    ],
)  # fmt: skip
def test_allowed(robots: str, path: str, expected: bool) -> None:
    assert RobotsRules(robots).allowed(UA, f"https://example.com{path}") is expected


def test_crawl_delay_and_sitemaps() -> None:
    rules = RobotsRules(f"{HIMALAYAS}\nUser-agent: *\nCrawl-delay: 2.5\nCrawl-delay: soon")
    assert rules.crawl_delay(UA) == 2.5
    assert rules.sitemaps == ["https://himalayas.app/sitemap.xml"]


class MemoryStore:
    def __init__(self) -> None:
        self.rows: dict[str, StoredRobots] = {}

    async def load_robots(self, host: str) -> StoredRobots | None:
        return self.rows.get(host)

    async def save_robots(self, host: str, robots: StoredRobots, crawl_delay: float | None) -> None:
        self.rows[host] = robots


async def test_stored_robots_are_reused_until_they_expire() -> None:
    fetched: list[str] = []

    async def get(url: str) -> httpx.Response:
        fetched.append(url)
        return httpx.Response(200, text="User-agent: *\nDisallow: /x")

    store = MemoryStore()
    for _ in range(2):  # two runs, each with its own in-memory cache
        policy = await RobotsCache(get, store=store, clock=FakeClock()).policy_for("https://a.com/")
        assert not policy.allowed(UA, "https://a.com/x")
    assert fetched == ["https://a.com/robots.txt"]

    store.rows["a.com"] = StoredRobots(200, "", ttl=0)
    await RobotsCache(get, store=store, clock=FakeClock()).policy_for("https://a.com/")
    assert len(fetched) == 2


async def test_failed_robots_are_not_stored_and_http_origins_are_separate() -> None:
    store = MemoryStore()

    async def down(url: str) -> httpx.Response:
        return httpx.Response(503)

    policy = await RobotsCache(down, store=store, clock=FakeClock()).policy_for("https://a.com/")
    assert not policy.allowed(UA, "https://a.com/")

    async def missing(url: str) -> httpx.Response:
        return httpx.Response(404)

    await RobotsCache(missing, store=store, clock=FakeClock()).policy_for("http://a.com/")
    assert store.rows == {}
