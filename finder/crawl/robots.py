"""robots.txt handling (CLAUDE.md §3, fixed rule 1), cached per host with a TTL.

Milestone 2 keeps the cache in memory for the duration of a run; milestone 4 persists it in the
``domains`` table.

Failure semantics follow RFC 9309: a 4xx robots.txt (or more than five redirects) means "no
restrictions"; a 5xx or an unreachable host means "disallow everything" until the next attempt.
Concurrent lookups for the same origin share one fetch.
"""

from __future__ import annotations

import asyncio
import logging
import time
import urllib.robotparser
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

log = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 24 * 3600
# Re-check sooner after a failure so a transient 5xx doesn't block a host for a whole day.
FAILURE_TTL_SECONDS = 600

RobotsGet = Callable[[str], Awaitable[httpx.Response]]


class RobotsFetchRefusedError(Exception):
    """The robots.txt fetch was refused on our side (e.g. it redirects into the blocklist)."""


@dataclass(frozen=True)
class RobotsPolicy:
    parser: urllib.robotparser.RobotFileParser | None  # None → see allow_all
    allow_all: bool
    expires_at: float

    def allowed(self, user_agent: str, url: str) -> bool:
        if self.parser is None:
            return self.allow_all
        return self.parser.can_fetch(user_agent, url)

    def crawl_delay(self, user_agent: str) -> float | None:
        if self.parser is None:
            return None
        delay = self.parser.crawl_delay(user_agent)
        return float(delay) if delay is not None else None


def parse_robots(text: str, *, expires_at: float) -> RobotsPolicy:
    parser = urllib.robotparser.RobotFileParser()
    parser.parse(text.splitlines())
    parser.modified()  # can_fetch() refuses everything until last_checked is set
    return RobotsPolicy(parser=parser, allow_all=False, expires_at=expires_at)


class RobotsCache:
    def __init__(
        self,
        get: RobotsGet,
        *,
        ttl: float = DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._get = get
        self._ttl = ttl
        self._clock = clock
        self._policies: dict[str, RobotsPolicy] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _fresh(self, origin: str) -> RobotsPolicy | None:
        cached = self._policies.get(origin)
        return cached if cached is not None and cached.expires_at > self._clock() else None

    async def policy_for(self, url: str) -> RobotsPolicy:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}".lower()
        if (cached := self._fresh(origin)) is not None:
            return cached
        async with self._locks.setdefault(origin, asyncio.Lock()):
            # Another task may have fetched it while this one waited for the lock.
            if (cached := self._fresh(origin)) is not None:
                return cached
            policy = await self._fetch(origin, self._clock())
            self._policies[origin] = policy
            return policy

    async def _fetch(self, origin: str, now: float) -> RobotsPolicy:
        robots_url = f"{origin}/robots.txt"
        try:
            resp = await self._get(robots_url)
        except httpx.HTTPError as exc:
            log.warning("robots unreachable", extra={"url": robots_url, "reason": repr(exc)})
            return RobotsPolicy(None, allow_all=False, expires_at=now + FAILURE_TTL_SECONDS)
        except RobotsFetchRefusedError as exc:
            # DECISION: a robots.txt we may not fetch (redirect into the blocklist) is treated as
            # disallowing everything for the full TTL: it's configuration, not a transient error.
            log.warning("robots fetch refused", extra={"url": robots_url, "reason": str(exc)})
            return RobotsPolicy(None, allow_all=False, expires_at=now + self._ttl)
        if resp.status_code >= 500:  # noqa: PLR2004
            log.warning(
                "robots server error", extra={"url": robots_url, "status": resp.status_code}
            )
            return RobotsPolicy(None, allow_all=False, expires_at=now + FAILURE_TTL_SECONDS)
        if resp.status_code >= 300:  # noqa: PLR2004  # 4xx, or still redirecting after 5 hops
            return RobotsPolicy(None, allow_all=True, expires_at=now + self._ttl)
        return parse_robots(resp.text, expires_at=now + self._ttl)
