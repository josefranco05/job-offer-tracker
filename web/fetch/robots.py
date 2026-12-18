"""robots.txt handling (finder/CLAUDE.md §3, fixed rule 1), cached per host with a TTL.

Rules are matched as RFC 9309 says: groups for the same agent are merged, the longest matching path
wins, ``Allow`` wins ties, and ``*`` / ``$`` are honored. (``urllib.robotparser`` takes the first
match and reads ``*`` literally, so it lets disallowed URLs through.)

Failure semantics follow the RFC too: a 4xx robots.txt (or more than five redirects) means "no
restrictions"; a 5xx or an unreachable host means "disallow everything" until the next attempt.
Concurrent lookups for the same origin share one fetch. With a ``RobotsStore`` the cache survives
between runs (the ``domains`` table).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import quote, unquote, urlsplit

import httpx

log = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 24 * 3600
# Re-check sooner after a failure so a transient 5xx doesn't block a host for a whole day.
FAILURE_TTL_SECONDS = 600
MAX_ROBOTS_CHARS = 500 * 1024  # RFC 9309 §2.5

RobotsGet = Callable[[str], Awaitable[httpx.Response]]


class RobotsFetchRefusedError(Exception):
    """The robots.txt fetch was refused on our side (e.g. it redirects into the blocklist)."""


# --- Parsing ------------------------------------------------------------------------------


@dataclass
class _Group:
    rules: list[tuple[bool, str]] = field(default_factory=list)  # (allow, path pattern)
    crawl_delay: float | None = None


def _encode(path: str) -> str:
    """One spelling per path, so "/%7Ejoe" and "/~joe" compare equal."""
    return quote(unquote(path), safe="/*$?=&;:@!,+~()'%#[]")


def _rule_regex(pattern: str) -> re.Pattern[str]:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    parts = [re.escape(p) for p in re.split(r"\*+", body)]
    return re.compile(".*".join(parts) + ("$" if anchored else ""), re.DOTALL)


class RobotsRules:
    """A parsed robots.txt."""

    def __init__(self, text: str) -> None:
        self._groups: dict[str, _Group] = {}
        self.sitemaps: list[str] = []
        self._parse(text.removeprefix("﻿")[:MAX_ROBOTS_CHARS])

    def _parse(self, text: str) -> None:
        current: list[_Group] = []
        in_agents = False
        for line in text.splitlines():
            key, separator, value = line.split("#", 1)[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if not separator:
                continue
            if key == "sitemap":
                self.sitemaps.append(value)
            elif key == "user-agent":
                if not in_agents:
                    current = []
                in_agents = True
                current.append(self._groups.setdefault(value.lower(), _Group()))
            elif key in ("allow", "disallow"):
                in_agents = False
                if value:  # an empty Disallow restricts nothing
                    for group in current:
                        group.rules.append((key == "allow", _encode(value)))
            elif key == "crawl-delay":
                in_agents = False
                if re.fullmatch(r"\d+(?:\.\d+)?", value):
                    for group in current:
                        group.crawl_delay = float(value)

    def _group(self, user_agent: str) -> _Group | None:
        token = user_agent.split("/", 1)[0].strip().lower()
        named = [a for a in self._groups if a != "*" and a and a in token]
        return self._groups.get(max(named, key=len) if named else "*")

    def allowed(self, user_agent: str, url: str) -> bool:
        group = self._group(user_agent)
        if group is None:
            return True
        parts = urlsplit(url)
        path = _encode((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        if path == "/robots.txt":
            return True
        # Longest pattern wins; on equal length True > False, i.e. Allow wins.
        matches = [(len(p), allow) for allow, p in group.rules if _rule_regex(p).match(path)]
        return max(matches)[1] if matches else True

    def crawl_delay(self, user_agent: str) -> float | None:
        group = self._group(user_agent)
        return group.crawl_delay if group else None


# --- Policies -----------------------------------------------------------------------------


@dataclass(frozen=True)
class RobotsPolicy:
    rules: RobotsRules | None  # None → see allow_all
    allow_all: bool
    expires_at: float

    def allowed(self, user_agent: str, url: str) -> bool:
        return self.allow_all if self.rules is None else self.rules.allowed(user_agent, url)

    def crawl_delay(self, user_agent: str) -> float | None:
        return None if self.rules is None else self.rules.crawl_delay(user_agent)

    @property
    def sitemaps(self) -> list[str]:
        return [] if self.rules is None else self.rules.sitemaps


def parse_robots(text: str, *, expires_at: float) -> RobotsPolicy:
    return RobotsPolicy(rules=RobotsRules(text), allow_all=False, expires_at=expires_at)


@dataclass(frozen=True)
class StoredRobots:
    """A robots.txt response worth keeping between runs. ``text`` is None for a 4xx."""

    status: int
    text: str | None
    ttl: float  # seconds left


class RobotsStore(Protocol):
    async def load_robots(self, host: str) -> StoredRobots | None: ...

    async def save_robots(
        self, host: str, robots: StoredRobots, crawl_delay: float | None
    ) -> None: ...


class RobotsCache:
    def __init__(
        self,
        get: RobotsGet,
        *,
        user_agent: str = "*",
        ttl: float = DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        store: RobotsStore | None = None,
    ) -> None:
        self._get = get
        self._ua = user_agent
        self._ttl = ttl
        self._clock = clock
        self._store = store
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
            policy = await self._load(origin) or await self._fetch(origin)
            self._policies[origin] = policy
            return policy

    def _store_for(self, origin: str) -> RobotsStore | None:
        """Stored rows are per host, so only the usual origin (https, default port) is kept."""
        parts = urlsplit(origin)
        return self._store if parts.scheme == "https" and parts.port is None else None

    async def _load(self, origin: str) -> RobotsPolicy | None:
        store = self._store_for(origin)
        stored = await store.load_robots(urlsplit(origin).netloc) if store else None
        if stored is None or stored.ttl <= 0:
            return None
        expires_at = self._clock() + stored.ttl
        if stored.text is None:
            return RobotsPolicy(None, allow_all=True, expires_at=expires_at)
        return parse_robots(stored.text, expires_at=expires_at)

    async def _fetch(self, origin: str) -> RobotsPolicy:
        now = self._clock()
        robots_url = f"{origin}/robots.txt"
        try:
            resp = await self._get(robots_url)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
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
            policy = RobotsPolicy(None, allow_all=True, expires_at=now + self._ttl)
            text = None
        else:
            text = resp.text.replace("\x00", "")  # Postgres text can't hold NUL
            policy = parse_robots(text, expires_at=now + self._ttl)
        if (store := self._store_for(origin)) is not None:
            await store.save_robots(
                urlsplit(origin).netloc,
                StoredRobots(resp.status_code, text, self._ttl),
                policy.crawl_delay(self._ua),
            )
        return policy
