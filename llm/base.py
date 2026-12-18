"""LLM provider interface, shared by every component.

Any component that needs an LLM goes through ``LLMProvider``; don't add another client.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

from pydantic import BaseModel

# DECISION: purposes are open strings, so each component names its own (finder: ``extract``,
# ``classify``, ``eligibility``). The ``llm_calls.purpose`` check constraint is what limits them: a
# component that adds a purpose adds it there too, in a migration.
Purpose = str
Mode = Literal["strict", "json"]


@dataclass(frozen=True)
class Prompt:
    """``system`` must be identical across calls of one purpose: the provider caches prefixes.

    Everything specific to one posting goes in ``user``.
    """

    system: str
    user: str
    purpose: Purpose
    subject_url: str | None = None
    offer_id: str | None = None


@dataclass(frozen=True)
class CallRecord:
    """One ``structured`` call (all its attempts), as logged in ``llm_calls``."""

    purpose: Purpose
    model: str
    mode: Mode
    subject_url: str | None
    offer_id: str | None
    prompt_tokens: int
    completion_tokens: int
    cache_hit_tokens: int | None
    cache_miss_tokens: int | None
    cost_estimate_usd: Decimal
    attempts: int
    success: bool
    error: str | None
    latency_ms: int


CallRecorder = Callable[[CallRecord], Awaitable[None]]


class LLMError(Exception):
    """The call failed; the caller should leave the item ``unknown`` / skip it."""


class LLMInvalidOutputError(LLMError):
    """The answer still didn't validate after one retry."""


class LLMDisabledError(LLMError):
    """No more calls in this run: budget spent, or the provider rejected our credentials."""


class LLMProvider(Protocol):
    @property
    def calls_made(self) -> int:
        """Requests sent so far, retries included."""
        ...

    async def structured[T: BaseModel](self, prompt: Prompt, schema: type[T]) -> T:
        """Ask for an answer shaped like ``schema``. Raises ``LLMError``."""
        ...

    async def aclose(self) -> None: ...


class Budget:
    """Caps requests per run (``FINDER_LLM_MAX_CALLS_PER_RUN``).

    Pass one budget to several providers to cap them together.
    """

    def __init__(self, max_calls: int) -> None:
        self.max_calls = max_calls
        self.used = 0

    def take(self) -> bool:
        if self.used >= self.max_calls:
            return False
        self.used += 1
        return True
