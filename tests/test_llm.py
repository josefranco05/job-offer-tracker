"""Strict-schema converter and the OpenAI-compatible provider. The client is faked: no network."""

from __future__ import annotations

import ast
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast

import openai
import pytest
from pydantic import BaseModel, Field

from finder.eligibility.classifier import EligibilityAnswer
from llm.base import (
    Budget,
    CallRecord,
    LLMDisabledError,
    LLMError,
    LLMInvalidOutputError,
    Prompt,
)
from llm.config import LLMSettings
from llm.openai_compat import OpenAICompatProvider, Prices, provider_from_settings
from llm.schema import example_for, strict_schema

# --- Schema converter -----------------------------------------------------------------------


class Pay(BaseModel):
    amount: float = Field(ge=0)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")


class Posting(BaseModel):
    title: str = Field(min_length=1, description="Job title")
    kind: Literal["remote", "onsite"]
    source: Literal["web"] = "web"
    tags: list[str] = Field(default_factory=list, max_length=5)
    pay: Pay | None = None
    posted: datetime | None = None


def test_strict_schema() -> None:
    assert strict_schema(Posting) == {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Job title"},
            "kind": {"type": "string", "enum": ["remote", "onsite"]},
            "source": {"type": "string", "enum": ["web"]},
            "tags": {"type": "array", "items": {"type": "string"}},
            "pay": {
                "anyOf": [
                    {
                        "type": "object",
                        "properties": {
                            "amount": {"type": "number", "minimum": 0},
                            "currency": {
                                "anyOf": [
                                    {"type": "string", "pattern": "^[A-Z]{3}$"},
                                    {"type": "null"},
                                ]
                            },
                        },
                        "required": ["amount", "currency"],
                        "additionalProperties": False,
                    },
                    {"type": "null"},
                ]
            },
            "posted": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        },
        "required": ["title", "kind", "source", "tags", "pay", "posted"],
        "additionalProperties": False,
    }


class Tree(BaseModel):
    children: list[Tree] = []


class FreeForm(BaseModel):
    data: dict[str, str]


@pytest.mark.parametrize("model", [Tree, FreeForm])
def test_strict_schema_rejects_what_it_cannot_express(model: type[BaseModel]) -> None:
    with pytest.raises(ValueError, match="strict"):
        strict_schema(model)


def test_example_validates_against_the_model() -> None:
    EligibilityAnswer.model_validate(example_for(strict_schema(EligibilityAnswer)))


# --- Provider -------------------------------------------------------------------------------

PROMPT = Prompt(system="Static rules.", user="The posting.", purpose="eligibility", offer_id="o1")
GOOD = json.dumps({"verdict": "unknown", "confidence": 0.2, "regions": [], "evidence": None})
BAD = json.dumps({"verdict": "maybe", "confidence": 7})


def reply(body: str, *, tool: bool = True, **usage: Any) -> SimpleNamespace:
    call = SimpleNamespace(function=SimpleNamespace(name="submit", arguments=body))
    message = SimpleNamespace(
        tool_calls=[call] if tool else None, content=None if tool else f"  {body}\n"
    )
    counts: dict[str, Any] = usage or {
        "prompt_tokens": 1000,
        "completion_tokens": 50,
        "prompt_cache_hit_tokens": 800,
        "prompt_cache_miss_tokens": 200,
    }
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)], usage=SimpleNamespace(**counts)
    )


def status_error(status: int) -> openai.APIStatusError:
    # The SDK builds these from its own HTTP stack; only status_code matters here.
    error = openai.APIStatusError.__new__(openai.APIStatusError)
    Exception.__init__(error, f"HTTP {status}")
    error.status_code = status
    return error


class FakeClient:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        self.closed = False
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self) -> None:
        self.closed = True


def make_provider(
    client: FakeClient, *, strict: bool = True, max_calls: int = 10
) -> tuple[OpenAICompatProvider, list[CallRecord]]:
    records: list[CallRecord] = []

    async def record(call: CallRecord) -> None:
        records.append(call)

    provider = OpenAICompatProvider(
        cast("openai.AsyncOpenAI", client),
        model="test-model",
        strict=strict,
        budget=Budget(max_calls),
        prices=Prices(cache_hit=0.01, cache_miss=0.1, output=1.0),
        on_call=record,
    )
    return provider, records


async def test_strict_mode_request_and_call_record() -> None:
    client = FakeClient(reply(GOOD))
    provider, records = make_provider(client)
    answer = await provider.structured(PROMPT, EligibilityAnswer)
    assert answer.verdict == "unknown"

    request = client.requests[0]
    function = request["tools"][0]["function"]
    assert function["strict"] is True
    assert function["parameters"] == strict_schema(EligibilityAnswer)
    assert request["tool_choice"]["function"]["name"] == function["name"]
    assert "response_format" not in request
    # Static part first and untouched, variable part last: that's what makes the cache hit.
    assert request["messages"] == [
        {"role": "system", "content": "Static rules."},
        {"role": "user", "content": "The posting."},
    ]

    (call,) = records
    assert (call.purpose, call.mode, call.attempts, call.success) == (
        "eligibility",
        "strict",
        1,
        True,
    )
    assert (call.prompt_tokens, call.cache_hit_tokens, call.cache_miss_tokens) == (1000, 800, 200)
    # 800 * 0.01 + 200 * 0.1 + 50 * 1.0 = 78 per million
    assert call.cost_estimate_usd == Decimal("0.000078")


async def test_json_mode_prompt_has_the_word_json_and_an_example() -> None:
    client = FakeClient(reply(GOOD, tool=False))
    provider, records = make_provider(client, strict=False)
    await provider.structured(PROMPT, EligibilityAnswer)
    request = client.requests[0]
    assert request["response_format"] == {"type": "json_object"}
    assert "tools" not in request
    system = request["messages"][0]["content"]
    assert system.startswith("Static rules.")
    assert "json" in system and '"verdict": "eligible"' in system
    assert records[0].mode == "json"


async def test_openai_style_cache_usage() -> None:
    details = SimpleNamespace(cached_tokens=300)
    usage: dict[str, Any] = {
        "prompt_tokens": 1000,
        "completion_tokens": 0,
        "prompt_tokens_details": details,
    }
    provider, records = make_provider(FakeClient(reply(GOOD, **usage)))
    await provider.structured(PROMPT, EligibilityAnswer)
    assert (records[0].cache_hit_tokens, records[0].cache_miss_tokens) == (300, 700)


async def test_invalid_answer_is_retried_once_with_the_error() -> None:
    client = FakeClient(reply(BAD), reply(GOOD))
    provider, records = make_provider(client)
    assert (await provider.structured(PROMPT, EligibilityAnswer)).verdict == "unknown"
    first, second = (r["messages"] for r in client.requests)
    assert second[:2] == first[:2]  # same prefix
    assert BAD in second[2]["content"] and "verdict" in second[2]["content"]
    assert (records[0].attempts, records[0].success, records[0].prompt_tokens) == (2, True, 2000)


@pytest.mark.parametrize("bad", [reply(BAD), reply("   ", tool=False), SimpleNamespace(choices=[])])
async def test_gives_up_after_the_second_invalid_answer(bad: Any) -> None:
    client = FakeClient(bad, bad)
    provider, records = make_provider(client)
    with pytest.raises(LLMInvalidOutputError):
        await provider.structured(PROMPT, EligibilityAnswer)
    assert len(client.requests) == 2
    assert not records[0].success and records[0].error


async def test_budget_cutoff_counts_retries() -> None:
    client = FakeClient(reply(BAD), reply(GOOD), reply(GOOD))
    provider, records = make_provider(client, max_calls=3)
    await provider.structured(PROMPT, EligibilityAnswer)  # 2 requests
    await provider.structured(PROMPT, EligibilityAnswer)  # 1 request
    with pytest.raises(LLMDisabledError):
        await provider.structured(PROMPT, EligibilityAnswer)
    assert provider.calls_made == len(client.requests) == 3
    assert len(records) == 2  # nothing was sent the third time, so nothing is logged


async def test_rejected_credentials_stop_further_calls() -> None:
    client = FakeClient(status_error(401))
    provider, records = make_provider(client)
    for _ in range(2):
        with pytest.raises(LLMDisabledError):
            await provider.structured(PROMPT, EligibilityAnswer)
    assert len(client.requests) == 1
    assert len(records) == 1 and not records[0].success


async def test_transient_error_fails_only_that_call() -> None:
    client = FakeClient(status_error(500), reply(GOOD))
    provider, _ = make_provider(client)
    with pytest.raises(LLMError):
        await provider.structured(PROMPT, EligibilityAnswer)
    await provider.structured(PROMPT, EligibilityAnswer)


async def test_failing_recorder_does_not_lose_the_answer() -> None:
    async def broken(call: CallRecord) -> None:
        raise RuntimeError("database down")

    provider = OpenAICompatProvider(
        cast("openai.AsyncOpenAI", FakeClient(reply(GOOD))),
        model="m",
        strict=True,
        budget=Budget(1),
        prices=Prices(0, 0, 0),
        on_call=broken,
    )
    assert (await provider.structured(PROMPT, EligibilityAnswer)).verdict == "unknown"


async def test_provider_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    assert provider_from_settings(LLMSettings()) is None  # nothing configured
    monkeypatch.setenv("FINDER_LLM_API_KEY", "sk-test")
    assert provider_from_settings(LLMSettings()) is None  # model missing
    monkeypatch.setenv("FINDER_LLM_MODEL", "some-model")

    deepseek = provider_from_settings(LLMSettings(), max_concurrency=3)
    monkeypatch.setenv("FINDER_LLM_BASE_URL", "https://llm.example/v1")
    other = provider_from_settings(LLMSettings())
    assert deepseek is not None and other is not None
    assert deepseek._extra_body == {"thinking": {"type": "disabled"}}
    assert other._extra_body is None  # not a standard parameter
    assert deepseek._semaphore._value == 3
    await deepseek.aclose()
    await other.aclose()


def test_llm_layer_does_not_import_components() -> None:
    """``llm`` is used by every component, so it must not depend on any of them."""
    components = {"finder", "tailor", "scorer"}
    offenders: list[str] = []
    for path in (Path(__file__).resolve().parent.parent / "llm").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            match node:
                case ast.Import(names=aliases):
                    modules = [a.name for a in aliases]
                case ast.ImportFrom(module=str(module)):
                    modules = [module]
                case _:
                    continue
            offenders += [f"{path.name}: {m}" for m in modules if m.split(".")[0] in components]
    assert offenders == []
