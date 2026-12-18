"""Per-domain rate limiting (finder/CLAUDE.md §3): default 1 req/s, ``Crawl-delay`` honored.

The clock and sleep are injectable so tests can use a fake clock.
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]


class RateLimiter:
    def __init__(
        self,
        default_rate: float,
        *,
        overrides: Mapping[str, float] | None = None,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        if default_rate <= 0:
            raise ValueError("rate must be positive")
        self._default_rate = default_rate
        self._overrides = {k.lower(): v for k, v in (overrides or {}).items()}
        self._clock = clock
        self._sleep = sleep
        self._next: dict[str, float] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def interval(self, host: str, crawl_delay: float | None = None) -> float:
        rate = self._default_rate
        labels = host.lower().split(".")
        for i in range(len(labels)):  # an override for acme.com also covers www.acme.com
            if (override := self._overrides.get(".".join(labels[i:]))) is not None:
                rate = override
                break
        return max(1.0 / rate, crawl_delay or 0.0)

    async def acquire(self, host: str, *, crawl_delay: float | None = None) -> None:
        """Wait until a request to ``host`` is allowed, then reserve the slot."""
        host = host.lower()
        async with self._locks[host]:
            now = self._clock()
            start = max(now, self._next.get(host, now))
            if start > now:
                await self._sleep(start - now)
            self._next[host] = start + self.interval(host, crawl_delay)
