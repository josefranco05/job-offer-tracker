"""Test doubles shared across test modules: a fake clock and a fetcher wired to it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from finder.crawl.blocklist import Blocklist
from finder.crawl.fetcher import Fetcher
from finder.crawl.ratelimit import RateLimiter

FIXTURES = Path(__file__).resolve().parent / "fixtures"
UA = "Mozilla/5.0 (test) (+contact: owner@example.invalid)"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeClock:
    """Monotonic clock that only moves when something sleeps on it."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_fetcher(
    client: httpx.AsyncClient,
    clock: FakeClock | None = None,
    *,
    rate: float = 1.0,
    blocklist: list[str] | None = None,
    max_retries: int = 3,
    max_backoff: float = 60.0,
) -> Fetcher:
    clock = clock or FakeClock()
    return Fetcher(
        client,
        user_agent=UA,
        rate_limiter=RateLimiter(rate, clock=clock, sleep=clock.sleep),
        blocklist=Blocklist(blocklist or []),
        max_retries=max_retries,
        backoff_base=1.0,
        max_backoff=max_backoff,
        sleep=clock.sleep,
        jitter=lambda: 0.0,
    )
