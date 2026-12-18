"""Building the one ``Fetcher`` a command uses, from the settings and the remembered host state."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from web.config import FetchSettings
from web.fetch.blocklist import Blocklist
from web.fetch.domains import load_domain_options, rate_overrides
from web.fetch.fetcher import Fetcher
from web.fetch.ratelimit import RateLimiter
from web.fetch.state import DomainState

REQUEST_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_CONNECTIONS = 10


@asynccontextmanager
async def open_fetcher(
    settings: FetchSettings,
    *,
    engine: AsyncEngine | None = None,
    max_connections: int = DEFAULT_MAX_CONNECTIONS,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[Fetcher]:
    """The one way out to the network. With an ``engine``, robots.txt files and blocked domains are
    remembered between runs, and between components."""
    options = load_domain_options(settings.domains_path)
    state = DomainState(engine) if engine is not None else None
    limits = httpx.Limits(max_connections=max_connections)
    # No cookies: public pages don't need them, and a malformed one would break later requests.
    no_cookies = CookieJar(DefaultCookiePolicy(allowed_domains=[]))
    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT_SECONDS, limits=limits, transport=transport, cookies=no_cookies
    ) as client:
        fetcher = Fetcher(
            client,
            user_agent=settings.effective_user_agent,
            rate_limiter=RateLimiter(
                settings.rate_limit_per_second, overrides=rate_overrides(options)
            ),
            blocklist=Blocklist.load(settings.blocklist_path),
            robots_store=state,
            blocked_hosts=await state.blocked_hosts() if state else (),
        )
        try:
            yield fetcher
        finally:
            if state is not None:
                await state.save_outcomes(
                    fetcher.outcomes, fetcher.blocked, block_after=settings.block_after_failed_runs
                )
