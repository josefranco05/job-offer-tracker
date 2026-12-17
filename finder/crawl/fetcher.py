"""Polite HTTP fetching (CLAUDE.md §3, §7.3).

Every request goes through: blocklist → robots.txt → per-domain rate limit → GET, with
exponential backoff + jitter on 429/503 and network errors, honoring ``Retry-After``. Redirects
are followed by hand so each hop is checked against the blocklist and robots.txt again.

A challenge or CAPTCHA marks the host ``blocked`` and nothing is requested from it again. The
outcome of every host is kept in ``outcomes``, so hosts that fail run after run can be blocked too
(``finder/crawl/state.py`` stores both).
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

import httpx

from finder.crawl.blocklist import Blocklist
from finder.crawl.blocks import detect_challenge
from finder.crawl.ratelimit import RateLimiter, Sleep
from finder.crawl.robots import RobotsCache, RobotsFetchRefusedError, RobotsPolicy, RobotsStore

log = logging.getLogger(__name__)

RETRY_STATUSES = frozenset({429, 503})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 5


class FetchError(Exception):
    """A URL could not be fetched. ``reason`` is a short machine-readable token."""

    def __init__(self, url: str, reason: str, status: int | None = None) -> None:
        super().__init__(f"{reason}: {url}" + (f" (HTTP {status})" if status else ""))
        self.url = url
        self.reason = reason
        self.status = status


class SkippedError(FetchError):
    """Fetching was skipped on purpose (blocklist, robots.txt). Not a failure of the host."""


class BlockedError(FetchError):
    """The host refuses crawlers (challenge, CAPTCHA, login wall). It's now marked blocked."""


@dataclass
class HostOutcome:
    """What one host did during a run."""

    answered: int = 0
    refused: int = 0  # 403, or 429/503 after every retry
    unreachable: int = 0  # network errors after every retry


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    """``Retry-After`` as seconds: either delta-seconds or an HTTP date."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except TypeError, ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - (now or datetime.now(UTC))).total_seconds())


class Fetcher:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        user_agent: str,
        rate_limiter: RateLimiter,
        blocklist: Blocklist,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        max_backoff: float = 60.0,
        sleep: Sleep = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
        robots_store: RobotsStore | None = None,
        blocked_hosts: Iterable[str] = (),
    ) -> None:
        self._client = client
        self._ua = user_agent
        self._limiter = rate_limiter
        self._blocklist = blocklist
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._max_backoff = max_backoff
        self._sleep = sleep
        self._jitter = jitter
        self.robots = RobotsCache(self._get_robots, user_agent=user_agent, store=robots_store)
        self.requests_made = 0
        self.blocked: dict[str, str] = dict.fromkeys(blocked_hosts, "blocked_before")
        self.outcomes: dict[str, HostOutcome] = {}

    def block(self, url: str, reason: str) -> BlockedError:
        """Stop using the host of ``url``. Returns the error to raise."""
        host = (urlsplit(url).hostname or "").lower()
        self.blocked[host] = reason
        log.warning("domain blocked", extra={"reason": reason, "host": host, "url": url})
        return BlockedError(url, reason)

    def is_blocklisted(self, url: str) -> bool:
        return self._blocklist.is_blocked(url)

    def _outcome(self, host: str) -> HostOutcome:
        return self.outcomes.setdefault(host.lower(), HostOutcome())

    async def check(self, url: str) -> RobotsPolicy:
        """Raise ``SkippedError`` unless ``url`` may be fetched."""
        host = (urlsplit(url).hostname or "").lower()
        reason = None
        if self._blocklist.is_blocked(host):
            reason = "blocklist"
        elif host in self.blocked:
            reason = "domain_blocked"
        else:
            policy = await self.robots.policy_for(url)
            if policy.allowed(self._ua, url):
                return policy
            reason = "robots_disallow"
        log.info("skip", extra={"reason": reason, "url": url})
        raise SkippedError(url, reason)

    async def take_turn(self, url: str) -> None:
        """Check that ``url`` may be requested and wait for its host's next slot. For requests made
        by someone else, i.e. the browser."""
        policy = await self.check(url)
        host = urlsplit(url).hostname or ""
        await self._limiter.acquire(host, crawl_delay=policy.crawl_delay(self._ua))
        self.requests_made += 1

    async def _get_robots(self, url: str) -> httpx.Response:
        """GET a robots.txt. Redirects (RFC 9309 allows five) are followed by hand so every hop
        is checked against the blocklist and rate-limited like any other request. Returns the
        last response, which is still a redirect when the hop limit runs out."""
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            host = urlsplit(current).hostname or ""
            if self._blocklist.is_blocked(host):
                log.info("skip", extra={"reason": "blocklist", "url": current})
                raise RobotsFetchRefusedError(f"redirect to blocklisted host {host}")
            await self._limiter.acquire(host)
            self.requests_made += 1
            resp = await self._client.get(current, headers={"User-Agent": self._ua})
            if resp.status_code not in REDIRECT_STATUSES or "location" not in resp.headers:
                return resp
            current = urljoin(current, resp.headers["location"])
        return resp

    async def get(self, url: str, *, headers: dict[str, str] | None = None) -> httpx.Response:
        """GET ``url`` politely. Returns the final non-redirect response (any status except the
        retried ones). Raises ``SkippedError`` or ``FetchError``."""
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            resp = await self._get_one(current, headers)
            if resp.status_code not in REDIRECT_STATUSES or "location" not in resp.headers:
                return resp
            current = urljoin(current, resp.headers["location"])
        raise FetchError(url, "too_many_redirects")

    async def _get_one(self, url: str, headers: dict[str, str] | None) -> httpx.Response:
        host = urlsplit(url).hostname or ""
        crawl_delay = (await self.check(url)).crawl_delay(self._ua)

        request_headers = {"User-Agent": self._ua, **(headers or {})}
        for attempt in range(self._max_retries + 1):
            await self._limiter.acquire(host, crawl_delay=crawl_delay)
            self.requests_made += 1
            retry_after: float | None = None
            try:
                resp = await self._client.get(url, headers=request_headers)
            except (httpx.TransportError, httpx.DecodingError) as exc:
                reason, status = f"network_error:{type(exc).__name__}", None
            else:
                if (challenge := detect_challenge(resp)) is not None:
                    raise self.block(url, challenge)
                if resp.status_code not in RETRY_STATUSES:
                    outcome = self._outcome(host)
                    if resp.status_code == httpx.codes.FORBIDDEN:
                        outcome.refused += 1
                    else:
                        outcome.answered += 1
                    return resp
                reason, status = "http_retryable", resp.status_code
                retry_after = parse_retry_after(resp.headers.get("retry-after"))
            if attempt == self._max_retries:
                break
            delay = self._backoff(attempt, retry_after)
            if delay is None:
                log.warning(
                    "give up",
                    extra={
                        "reason": "retry_after_too_long",
                        "url": url,
                        "retry_after": retry_after,
                    },
                )
                break
            log.info(
                "retry",
                extra={
                    "reason": reason,
                    "status": status,
                    "url": url,
                    "attempt": attempt + 1,
                    "delay_s": round(delay, 2),
                },
            )
            await self._sleep(delay)
        if status is None:
            self._outcome(host).unreachable += 1
        else:
            self._outcome(host).refused += 1
        raise FetchError(url, "retries_exhausted", status)

    def _backoff(self, attempt: int, retry_after: float | None) -> float | None:
        """Seconds to wait before the next attempt; ``None`` when the server asks for longer than
        ``max_backoff`` (give up for this run instead of stalling it)."""
        if retry_after is not None:
            return retry_after if retry_after <= self._max_backoff else None
        exp = self._backoff_base * (2.0**attempt)
        return min(self._max_backoff, exp + self._jitter() * exp)
