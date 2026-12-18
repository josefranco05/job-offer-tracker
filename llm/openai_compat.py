"""``LLMProvider`` for DeepSeek and other OpenAI-compatible APIs."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import openai
from pydantic import BaseModel, ValidationError

from llm.base import (
    Budget,
    CallRecord,
    CallRecorder,
    LLMDisabledError,
    LLMError,
    LLMInvalidOutputError,
    Mode,
    Prompt,
)
from llm.config import LLMSettings
from llm.schema import example_for, strict_schema

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 60.0
MAX_OUTPUT_TOKENS = 4096
MAX_ATTEMPTS = 2  # the first try plus one retry with the validation error
MAX_ERROR_CHARS = 1000
MAX_ECHO_CHARS = 2000
TOOL_NAME = "submit"
DEFAULT_MAX_CONCURRENCY = 10

# Bad key, no balance, forbidden, unknown model/endpoint: every later call would fail too.
_FATAL_STATUSES = frozenset({401, 402, 403, 404})


@dataclass(frozen=True)
class Prices:
    """USD per million tokens."""

    cache_hit: float
    cache_miss: float
    output: float


@dataclass
class _Usage:
    prompt: int = 0
    completion: int = 0
    hit: int | None = None
    miss: int | None = None

    def add(self, usage: Any) -> None:
        if usage is None:
            return
        prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
        self.prompt += prompt
        self.completion += int(getattr(usage, "completion_tokens", 0) or 0)
        hit = getattr(usage, "prompt_cache_hit_tokens", None)  # DeepSeek
        if hit is None:  # OpenAI
            details = getattr(usage, "prompt_tokens_details", None)
            hit = getattr(details, "cached_tokens", None)
        if hit is None:
            return
        miss = getattr(usage, "prompt_cache_miss_tokens", None)
        self.hit = (self.hit or 0) + int(hit)
        self.miss = (self.miss or 0) + int(miss if miss is not None else prompt - int(hit))

    def cost(self, prices: Prices) -> Decimal:
        hit = self.hit or 0
        total = (
            hit * prices.cache_hit
            + (self.prompt - hit) * prices.cache_miss
            + self.completion * prices.output
        )
        return Decimal(str(round(total / 1_000_000, 6)))


class OpenAICompatProvider:
    def __init__(
        self,
        client: openai.AsyncOpenAI,
        *,
        model: str,
        strict: bool,
        budget: Budget,
        prices: Prices,
        on_call: CallRecorder | None = None,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        extra_body: dict[str, Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._model = model
        self._mode: Mode = "strict" if strict else "json"
        self._budget = budget
        self._prices = prices
        self._on_call = on_call
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._extra_body = extra_body
        self._clock = clock
        self._disabled: str | None = None

    @property
    def calls_made(self) -> int:
        return self._budget.used

    async def aclose(self) -> None:
        await self._client.close()

    async def structured[T: BaseModel](self, prompt: Prompt, schema: type[T]) -> T:
        async with self._semaphore:
            return await self._structured(prompt, schema)

    async def _structured[T: BaseModel](self, prompt: Prompt, schema: type[T]) -> T:
        request = self._request(prompt, strict_schema(schema))
        messages: list[dict[str, str]] = request["messages"]
        usage = _Usage()
        started = self._clock()
        attempts = 0
        error: LLMError = LLMError("no answer")
        result: T | None = None
        while result is None and attempts < MAX_ATTEMPTS:
            try:
                self._reserve()
            except LLMDisabledError as exc:
                error = exc
                break
            attempts += 1
            try:
                response = await self._client.chat.completions.create(**request)
            except openai.OpenAIError as exc:
                error = self._api_error(exc)
                break
            usage.add(getattr(response, "usage", None))
            raw = _answer(response)
            try:
                result = schema.model_validate_json(raw)
            except ValidationError as exc:
                detail = str(exc)[:MAX_ERROR_CHARS]
                error = LLMInvalidOutputError(detail)
                log.warning(
                    "llm invalid output",
                    extra={
                        "reason": "validation_error",
                        "purpose": prompt.purpose,
                        "url": prompt.subject_url,
                        "attempt": attempts,
                    },
                )
                # Appended after the unchanged prefix, so the retry still hits the cache.
                retry = (
                    f"Your previous answer was invalid.\nAnswer: {raw[:MAX_ECHO_CHARS]}\n"
                    f"Error: {detail}\nAnswer again, fixing the error."
                )
                request["messages"] = [*messages, {"role": "user", "content": retry}]
        if attempts:
            latency = int((self._clock() - started) * 1000)
            await self._record(
                prompt, usage, attempts, None if result is not None else error, latency
            )
        if result is None:
            raise error
        return result

    def _reserve(self) -> None:
        if self._disabled:
            raise LLMDisabledError(self._disabled)
        if not self._budget.take():
            self._disable("budget_exhausted")
            raise LLMDisabledError("budget_exhausted")

    def _disable(self, reason: str) -> None:
        if self._disabled is None:
            self._disabled = reason
            log.warning(
                "llm disabled for this run",
                extra={"reason": reason, "calls_made": self._budget.used},
            )

    def _api_error(self, exc: openai.OpenAIError) -> LLMError:
        status = exc.status_code if isinstance(exc, openai.APIStatusError) else None
        reason = type(exc).__name__ + (f" (HTTP {status})" if status else "")
        log.warning("llm call failed", extra={"reason": reason, "error": str(exc)[:300]})
        if status in _FATAL_STATUSES:
            self._disable(reason)
            return LLMDisabledError(reason)
        return LLMError(reason)

    def _request(self, prompt: Prompt, schema: dict[str, Any]) -> dict[str, Any]:
        system = prompt.system
        request: dict[str, Any] = {
            "model": self._model,
            "temperature": 0,
            "max_tokens": MAX_OUTPUT_TOKENS,
        }
        if self._extra_body:
            request["extra_body"] = self._extra_body
        if self._mode == "strict":
            function = {
                "name": TOOL_NAME,
                "description": "Submit the answer.",
                "strict": True,
                "parameters": schema,
            }
            request["tools"] = [{"type": "function", "function": function}]
            request["tool_choice"] = {"type": "function", "function": {"name": TOOL_NAME}}
        else:
            request["response_format"] = {"type": "json_object"}
            system += (
                "\n\nAnswer with one json object and nothing else. It must match this JSON schema:"
                f"\n{json.dumps(schema)}\nExample of the shape:\n{json.dumps(example_for(schema))}"
            )
        request["messages"] = [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt.user},
        ]
        return request

    async def _record(
        self, prompt: Prompt, usage: _Usage, attempts: int, error: LLMError | None, latency: int
    ) -> None:
        record = CallRecord(
            purpose=prompt.purpose,
            model=self._model,
            mode=self._mode,
            subject_url=prompt.subject_url,
            offer_id=prompt.offer_id,
            prompt_tokens=usage.prompt,
            completion_tokens=usage.completion,
            cache_hit_tokens=usage.hit,
            cache_miss_tokens=usage.miss,
            cost_estimate_usd=usage.cost(self._prices),
            attempts=attempts,
            success=error is None,
            error=str(error) if error else None,
            latency_ms=latency,
        )
        log.info(
            "llm call",
            extra={
                "purpose": record.purpose,
                "url": record.subject_url,
                "prompt_tokens": record.prompt_tokens,
                "completion_tokens": record.completion_tokens,
                "cache_hit_tokens": record.cache_hit_tokens,
                "cache_miss_tokens": record.cache_miss_tokens,
                "cost_usd": record.cost_estimate_usd,
                "attempts": attempts,
                "success": record.success,
            },
        )
        if self._on_call is None:
            return
        try:
            await self._on_call(record)
        except Exception:
            # Bookkeeping must not throw away an answer that was already paid for.
            log.exception("llm call not recorded", extra={"url": prompt.subject_url})


def _answer(response: Any) -> str:
    """Tool-call arguments, or the message text (JSON mode, or a model that ignored the tool)."""
    if not response.choices:
        return ""
    message = response.choices[0].message
    for call in message.tool_calls or []:
        function = getattr(call, "function", None)
        if function is not None:
            return str(function.arguments or "")
    return str(message.content or "").strip()


def provider_from_settings(
    settings: LLMSettings,
    on_call: CallRecorder | None = None,
    budget: Budget | None = None,
    *,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
) -> OpenAICompatProvider | None:
    """The configured provider, or ``None`` when the API key or model name is missing.

    Pass one ``budget`` to several providers to cap them together.
    """
    key = settings.api_key.get_secret_value() if settings.api_key else ""
    if not key or not settings.model:
        return None
    host = urlsplit(settings.base_url).hostname or ""
    # DeepSeek thinks by default. These are short classification answers: reasoning tokens would
    # dominate the cost. The parameter is DeepSeek's own, so other providers don't get it.
    is_deepseek = host == "deepseek.com" or host.endswith(".deepseek.com")
    return OpenAICompatProvider(
        openai.AsyncOpenAI(base_url=settings.base_url, api_key=key, timeout=TIMEOUT_SECONDS),
        model=settings.model,
        strict=settings.strict,
        budget=budget or Budget(settings.max_calls_per_run),
        prices=Prices(
            cache_hit=settings.price_cache_hit,
            cache_miss=settings.price_cache_miss,
            output=settings.price_output,
        ),
        on_call=on_call,
        max_concurrency=max_concurrency,
        extra_body={"thinking": {"type": "disabled"}} if is_deepseek else None,
    )
