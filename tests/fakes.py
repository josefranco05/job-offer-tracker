"""Test doubles shared across test modules: a fake clock and a fetcher wired to it."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from finder.dedupe import offer_id
from finder.sources.base import UNCLASSIFIED
from llm.base import Prompt
from schemas.analysis import OfferAnalysis, Requirement
from schemas.offer import Offer
from web.fetch.blocklist import Blocklist
from web.fetch.fetcher import Fetcher
from web.fetch.ratelimit import RateLimiter

FIXTURES = Path(__file__).resolve().parent / "fixtures"
EXAMPLE = FIXTURES.parents[1] / "examples" / "master.example.yaml"  # a fictional profile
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


def make_offer(**overrides: Any) -> Offer:
    """A remote ATS offer, not yet classified."""
    canonical = overrides.pop("canonical_url", "https://jobs.lever.co/acme/1")
    seen = datetime(2026, 12, 1, 12, tzinfo=UTC)
    data: dict[str, Any] = {
        "id": offer_id(canonical),
        "source_url": canonical,
        "canonical_url": canonical,
        "source_type": "ats_api",
        "ats": "lever",
        "company": "Acme",
        "title": "Python Engineer",
        "title_normalized": "python engineer",
        "description_text": "Build things.",
        "location_raw": "Remote",
        "remote_type": "remote",
        "first_seen": seen,
        "last_seen": seen,
        "extraction_method": "ats",
        "eligibility": UNCLASSIFIED,
    }
    return Offer.model_validate(data | overrides)


class FakeLLM:
    """``LLMProvider`` that always gives the same answer (or raises the same error)."""

    def __init__(self, answer: BaseModel | Exception) -> None:
        self.answer = answer
        self.prompts: list[Prompt] = []
        self.closed = False

    @property
    def calls_made(self) -> int:
        return len(self.prompts)

    async def structured[T: BaseModel](self, prompt: Prompt, schema: type[T]) -> T:
        self.prompts.append(prompt)
        if isinstance(self.answer, Exception):
            raise self.answer
        return schema.model_validate(self.answer.model_dump())

    async def aclose(self) -> None:
        self.closed = True


class ScriptedLLM:
    """``LLMProvider`` that answers each schema from its own queue, in order.

    ``answers`` maps a schema to what the next calls for it return (or raise). A call for a schema
    with an empty queue fails the test.
    """

    def __init__(self, answers: dict[type[BaseModel], list[BaseModel | Exception]]) -> None:
        self.answers = {schema: list(queue) for schema, queue in answers.items()}
        self.prompts: list[Prompt] = []
        self.closed = False

    @property
    def calls_made(self) -> int:
        return len(self.prompts)

    def purposes(self) -> list[str]:
        return [p.purpose for p in self.prompts]

    async def structured[T: BaseModel](self, prompt: Prompt, schema: type[T]) -> T:
        self.prompts.append(prompt)
        queue = self.answers.get(schema)
        if not queue:
            raise AssertionError(f"unexpected LLM call for {schema.__name__}")
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return schema.model_validate(answer.model_dump())

    async def aclose(self) -> None:
        self.closed = True


def load_page(name: str) -> str:
    return (FIXTURES / "pages" / name).read_text(encoding="utf-8")


def fixture_analysis() -> OfferAnalysis:
    """What a good analysis of ``posting_backend.txt`` looks like, plus one invented requirement."""
    return OfferAnalysis(
        title="Senior Python Engineer",
        seniority="senior",
        language="en",
        domain="fintech",
        requirements=[
            Requirement(
                id="r1",
                text="5+ years building backend services in Python",
                kind="must",
                skills=["Python"],
            ),
            Requirement(
                id="r2",
                text="Strong experience with Postgres and data modeling",
                kind="must",
                skills=["Postgres"],
            ),
            Requirement(
                id="r3",
                text="Experience running services on Kubernetes in AWS",
                kind="must",
                skills=["Kubernetes", "AWS"],
            ),
            Requirement(id="r4", text="Experience with Rust", kind="must", skills=["Rust"]),
            Requirement(
                id="r5",
                text="Familiarity with Kafka or other event streaming",
                kind="nice",
                skills=["Kafka"],
            ),
            Requirement(id="r6", text="Excellent written English", kind="must", skills=[]),
            # Not in the posting: the analysis step must drop it.
            Requirement(id="r7", text="Ten years of Haskell", kind="must", skills=["Haskell"]),
        ],
        keywords=["Python", "Postgres", "Kubernetes", "AWS", "Kafka", "Rust", "Haskell"],
    )
