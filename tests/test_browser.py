"""The browser obeys the same rules as httpx. Playwright is faked: no test starts Chromium."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import respx
from fakes import FakeClock, load_page, make_fetcher

from finder.crawl.browser import BrowserRenderer
from finder.crawl.fetcher import BlockedError, Fetcher, FetchError, SkippedError

URL = "https://acme.com/careers"


class FakeRoute:
    def __init__(self, url: str, resource_type: str = "xhr") -> None:
        self.request = self
        self.url = url
        self.resource_type = resource_type
        self.result = ""

    def abort(self) -> None:
        self.result = "aborted"

    def continue_(self) -> None:
        self.result = "continued"


class Renderer(BrowserRenderer):
    """Only the part that drives Chromium is replaced."""

    answer: tuple[int, dict[str, str], str, str] = (200, {}, URL, "<p>rendered</p>")
    loads = 0

    def _load(
        self, url: str, loop: asyncio.AbstractEventLoop
    ) -> tuple[int, dict[str, str], str, str]:
        self.loads += 1
        return self.answer


@pytest.fixture
async def fetcher() -> AsyncIterator[Fetcher]:
    with respx.mock(assert_all_called=False) as router:
        router.get("https://acme.com/robots.txt").respond(
            text="User-agent: *\nDisallow: /private\nCrawl-delay: 5"
        )
        router.get(url__regex=r"^https://[^/]+/robots\.txt$").respond(404)
        async with httpx.AsyncClient() as client:
            yield make_fetcher(client, FakeClock(), blocklist=["linkedin.com"])


async def test_render_waits_its_turn(fetcher: Fetcher) -> None:
    async with Renderer(fetcher, user_agent="UA") as renderer:
        assert await renderer.render(URL) == "<p>rendered</p>"
        assert await renderer.render(URL) == "<p>rendered</p>"
    assert fetcher._limiter._clock() >= 1005  # the site's Crawl-delay applies


@pytest.mark.parametrize("url", ["https://acme.com/private/jobs", "https://linkedin.com/jobs"])
async def test_forbidden_pages_never_reach_the_browser(fetcher: Fetcher, url: str) -> None:
    async with Renderer(fetcher, user_agent="UA") as renderer:
        with pytest.raises(SkippedError):
            await renderer.render(url)
        assert renderer.loads == 0


@pytest.mark.parametrize(
    "answer",
    [
        (403, {}, URL, load_page("cloudflare.html")),
        (403, {"cf-mitigated": "challenge"}, URL, ""),
        (200, {}, "https://acme.com/login", "<form>"),
    ],
)
async def test_challenges_and_logins_block(fetcher: Fetcher, answer: Any) -> None:
    async with Renderer(fetcher, user_agent="UA") as renderer:
        renderer.answer = answer
        with pytest.raises(BlockedError):
            await renderer.render(URL)
        with pytest.raises(SkippedError):  # and the host is left alone from then on
            await renderer.render(URL)
        assert renderer.loads == 1


async def test_errors_and_redirects(fetcher: Fetcher) -> None:
    async with Renderer(fetcher, user_agent="UA") as renderer:
        renderer.answer = (404, {}, URL, "gone")
        with pytest.raises(FetchError) as error:
            await renderer.render(URL)
        assert error.value.status == 404
        renderer.answer = (200, {}, "https://acme.com/private/x", "secret")
        with pytest.raises(SkippedError):
            await renderer.render(URL)


@pytest.mark.parametrize(
    ("url", "kind", "expected"),
    [
        ("https://acme.com/api/jobs", "xhr", "continued"),
        ("https://acme.com/private/api", "xhr", "aborted"),  # robots.txt
        ("https://www.linkedin.com/api", "xhr", "aborted"),  # blocklist
        ("https://acme.com/logo.png", "image", "aborted"),
        ("https://www.google-analytics.com/g.js", "script", "aborted"),
        ("data:text/javascript,1", "script", "continued"),
    ],
)
async def test_gate_on_a_pages_own_requests(
    fetcher: Fetcher, url: str, kind: str, expected: str
) -> None:
    route = FakeRoute(url, kind)
    async with BrowserRenderer(fetcher, user_agent="UA") as renderer:
        loop = asyncio.get_running_loop()
        gate: Any = renderer._gate
        await asyncio.to_thread(gate, route, loop)
    assert route.result == expected
