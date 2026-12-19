"""JavaScript-rendered pages through Playwright (finder/CLAUDE.md §7.3).

The browser obeys the same rules as every other request: blocklist, robots.txt, rate limit, and a
challenge blocks the host. It's a plain headless Chromium sending our own User-Agent: no stealth
plugins, no fingerprint changes.

Playwright's sync API runs on one thread of its own, so the browser never blocks the event loop. It
started there because the old psycopg driver needed a selector event loop on Windows, which can't
start subprocesses; with asyncpg, Playwright's async API would work on the main loop too.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Self
from urllib.parse import urlsplit

import httpx

from web.fetch.blocks import detect_challenge, detect_login_wall
from web.fetch.fetcher import Fetcher, FetchError, SkippedError

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Playwright, Request, Response, Route

log = logging.getLogger(__name__)

NAVIGATION_TIMEOUT_MS = 30_000
SETTLE_TIMEOUT_MS = 8_000
GATE_TIMEOUT_SECONDS = 60
# Not needed to read a page.
_SKIPPED_RESOURCES = frozenset({"image", "media", "font", "stylesheet"})
# Analytics, ads and chat widgets: no job listing depends on them.
_TRACKERS = re.compile(
    r"^(?:[\w-]+\.)*(?:google-analytics|googletagmanager|googlesyndication|googleadservices|"
    r"doubleclick|facebook|licdn|linkedin|twitter|ads-twitter|tiktok|hotjar|clarity|segment|"
    r"mixpanel|amplitude|fullstory|heapanalytics|intercom|intercomcdn|hs-scripts|hs-analytics|"
    r"hsforms|hubspot|drift|driftt|marketo|6sc|adroll|bing|cookielaw|onetrust|cookiebot|sentry|"
    r"sentry-cdn|newrelic|nr-data|datadoghq-browser-agent|posthog|plausible|youtube|vimeo)"
    r"\.(?:com|net|io|org|co|ms|ai)$"
)


class BrowserRenderer:
    """``Renderer`` backed by headless Chromium, started on first use. Use as ``async with``."""

    def __init__(self, fetcher: Fetcher, *, user_agent: str) -> None:
        self._fetcher = fetcher
        self._ua = user_agent
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="browser")
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._unavailable = False

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await asyncio.get_running_loop().run_in_executor(self._thread, self._close)
        self._thread.shutdown()

    async def render(self, url: str) -> str:
        if self._unavailable:
            raise SkippedError(url, "browser_unavailable")
        await self._fetcher.take_turn(url)
        loop = asyncio.get_running_loop()
        status, headers, final_url, html = await loop.run_in_executor(
            self._thread, self._load, url, loop
        )
        resp = httpx.Response(
            status,
            headers={"content-type": "text/html; charset=utf-8", **headers},
            text=html,
            request=httpx.Request("GET", final_url),
        )
        reason = detect_challenge(resp) or detect_login_wall(url, resp)
        if reason is not None:
            raise self._fetcher.block(url, reason)
        if resp.status_code >= httpx.codes.BAD_REQUEST:
            raise FetchError(url, "http_error", status)
        # Redirects inside the browser are only known afterwards; a page we may not read is dropped.
        await self._fetcher.check(final_url)
        return html

    # --- On the browser thread ------------------------------------------------------------

    def _load(
        self, url: str, loop: asyncio.AbstractEventLoop
    ) -> tuple[int, dict[str, str], str, str]:
        from playwright.sync_api import Error  # noqa: PLC0415  # slow import, rarely needed

        browser = self._start(url)
        context = browser.new_context(user_agent=self._ua, service_workers="block")
        try:
            page = context.new_page()
            page.route("**/*", lambda route: self._gate(route, loop))
            try:
                response: Response | None = page.goto(
                    url, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS
                )
            except Error as exc:
                raise FetchError(url, "render_failed") from exc
            if response is None:
                raise FetchError(url, "render_failed")
            # Chat widgets and trackers may never go quiet; then read what's there.
            with contextlib.suppress(Error):
                page.wait_for_load_state("networkidle", timeout=SETTLE_TIMEOUT_MS)
            mitigated = response.headers.get("cf-mitigated")
            headers = {"cf-mitigated": mitigated} if mitigated else {}
            return response.status, headers, page.url, page.content()
        except Error as exc:
            raise FetchError(url, "render_failed") from exc
        finally:
            context.close()

    def _gate(self, route: Route, loop: asyncio.AbstractEventLoop) -> None:
        """Let a page's own requests through only if we could make them ourselves.

        DECISION: loading a page counts as one request for the rate limit, as it does for a person
        opening it; its scripts and data aren't spaced out. robots.txt and the blocklist do apply to
        each of them, and images, styles and fonts aren't loaded at all.
        """
        request: Request = route.request
        tracker = _TRACKERS.match(urlsplit(request.url).hostname or "")
        if request.resource_type in _SKIPPED_RESOURCES or tracker:
            route.abort()
            return
        if not request.url.startswith(("http://", "https://")):
            route.continue_()
            return
        check = asyncio.run_coroutine_threadsafe(self._fetcher.check(request.url), loop)
        try:
            check.result(timeout=GATE_TIMEOUT_SECONDS)
        except FetchError, TimeoutError:
            route.abort()
        else:
            route.continue_()

    def _start(self, url: str) -> Browser:
        from playwright.sync_api import Error, sync_playwright  # noqa: PLC0415

        if self._browser is not None:
            return self._browser
        try:
            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(headless=True)
        except Error as exc:
            self._unavailable = True
            log.warning(
                "browser unavailable",
                extra={
                    "reason": "run `uv run playwright install chromium`",
                    "error": str(exc).splitlines()[0],
                },
            )
            raise SkippedError(url, "browser_unavailable") from exc
        return self._browser

    def _close(self) -> None:
        if self._browser is not None:
            self._browser.close()
        if self._playwright is not None:
            self._playwright.stop()
