"""The LLM stage and batch classification (CLAUDE.md §7.6). The provider is a fake."""

from __future__ import annotations

from typing import Any

import pytest
from fakes import FakeLLM, make_offer

from finder.eligibility.classifier import (
    SYSTEM_PROMPT,
    CompanyMemory,
    EligibilityAnswer,
    assess,
    build_prompt,
    check_answer,
    classify_offers,
    content_hash,
    decide,
)
from finder.llm.base import LLMDisabledError, LLMInvalidOutputError
from finder.models.offer import Eligibility, Verdict

TEXT = "We build data tools.\nOur engineers live  in Quito, Lima and Cali."
QUOTE = "Our engineers live in Quito, Lima and Cali."


def answer(**overrides: Any) -> EligibilityAnswer:
    data: dict[str, Any] = {
        "verdict": "eligible",
        "confidence": 0.8,
        "regions": ["latam"],
        "evidence": QUOTE,
    }
    return EligibilityAnswer.model_validate(data | overrides)


@pytest.mark.parametrize(
    ("overrides", "verdict"),
    [
        ({}, "eligible"),  # whitespace differences are fine
        ({"evidence": f'"{QUOTE}"'}, "eligible"),
        ({"evidence": "Location: Remote"}, "eligible"),
        ({"verdict": "ineligible", "regions": ["EC"]}, "ineligible"),
        ({"evidence": "We hire in Colombia."}, "unknown"),  # not in the posting
        ({"evidence": None}, "unknown"),
        ({"confidence": 0.4}, "unknown"),
        ({"verdict": "unknown", "evidence": None}, "unknown"),
    ],
)
def test_check_answer(overrides: dict[str, Any], verdict: Verdict) -> None:
    result = check_answer(answer(**overrides), make_offer(description_text=TEXT))
    assert result.verdict == verdict
    assert result.method == "llm"
    assert (result.regions == []) is (verdict == "unknown")


def test_regions_are_cleaned() -> None:
    result = check_answer(
        answer(regions=["latam", "South America", "co", "any place, really"]),
        make_offer(description_text=TEXT),
    )
    assert result.regions == ["CO", "LATAM", "SOUTH_AMERICA"]


def test_prompt_keeps_the_posting_out_of_the_static_part() -> None:
    offer = make_offer(description_text="START " + "x" * 50_000 + " END")
    prompt = build_prompt(offer)
    assert prompt.system == SYSTEM_PROMPT
    assert prompt.user.startswith("Title: Python Engineer")
    assert "START" in prompt.user and prompt.user.endswith("END")
    assert len(prompt.user) < 13_000


async def test_llm_is_only_asked_about_undecided_offers() -> None:
    llm = FakeLLM(answer())
    offers = [
        make_offer(canonical_url="https://x.test/1", location_raw="Remote - US"),
        make_offer(canonical_url="https://x.test/2", location_raw="Remote - Americas"),
        make_offer(canonical_url="https://x.test/3", description_text=TEXT),
        make_offer(canonical_url="https://x.test/4", remote_type="hybrid", location_raw="Bogotá"),
    ]
    classified, _ = await classify_offers(offers, llm=llm)
    assert [p.subject_url for p in llm.prompts] == ["https://x.test/3"]
    assert [(o.eligibility.verdict, o.eligibility.method) for o in classified] == [
        ("ineligible", "ats"),
        ("eligible", "ats"),
        ("eligible", "llm"),
        ("unknown", "ats"),
    ]


async def test_llm_resolves_a_contradiction() -> None:
    sentence = "You must be authorized to work in the US."
    llm = FakeLLM(answer(verdict="ineligible", regions=["US"], evidence=sentence))
    offer = make_offer(location_raw="Remote - LATAM", description_text=sentence)
    (result,), _ = await classify_offers([offer], llm=llm)
    assert (result.eligibility.verdict, result.eligibility.method) == ("ineligible", "llm")


@pytest.mark.parametrize(
    "error", [LLMDisabledError("budget_exhausted"), LLMInvalidOutputError("bad")]
)
async def test_llm_failure_leaves_the_offer_unknown(error: Exception) -> None:
    (result,), _ = await classify_offers([make_offer()], llm=FakeLLM(error))
    # Not "llm": the next poll should try again.
    assert (result.eligibility.verdict, result.eligibility.method) == ("unknown", "rules")


async def test_stored_llm_verdict_is_reused_until_the_posting_changes() -> None:
    offer = make_offer()
    stored = Eligibility(verdict="unknown", confidence=0.3, regions=[], method="llm")
    known = {content_hash(offer): stored}
    llm = FakeLLM(answer(verdict="unknown", evidence=None))
    (same,), _ = await classify_offers([offer], llm=llm, known=known)
    assert same.eligibility == stored and llm.prompts == []
    await classify_offers([make_offer(description_text="Edited.")], llm=llm, known=known)
    assert len(llm.prompts) == 1


async def test_memory_learned_in_the_batch_applies_to_the_batch() -> None:
    offers = [
        make_offer(canonical_url="https://x.test/1", location_raw="Remote"),
        make_offer(canonical_url="https://x.test/2", location_raw="Remote - Colombia"),
    ]
    classified, memory = await classify_offers(offers, memory=CompanyMemory())
    assert memory == CompanyMemory("confirmed_yes", "Remote - Colombia")
    assert [o.eligibility.verdict for o in classified] == ["eligible", "eligible"]


@pytest.mark.parametrize(
    ("location", "text", "verdict"),
    [
        # An explicit limit beats a bare "worldwide", which job sites fill in by default.
        ("Worldwide", "Candidates must be located in the United States.", "ineligible"),
        ("Worldwide", "Headquarters: Minneapolis, United States", "eligible"),
        # Colombia named: a real contradiction, left for the LLM.
        ("Worldwide", "We hire in Colombia. You must be based in the US.", "unknown"),
        # A region that names LATAM isn't a default either.
        ("LATAM", "Candidates must be located in the United States.", "unknown"),
    ],
)
def test_worldwide_location_against_explicit_limits(location: str, text: str, verdict: str) -> None:
    offer = make_offer(location_raw=location, description_text=text)
    assert decide(assess(offer), CompanyMemory()).eligibility.verdict == verdict


@pytest.mark.parametrize(
    ("title", "location", "verdict"),
    [
        ("DevOps Engineer - Remote, Latin America", "Rosario, Santa Fe, Argentina", "eligible"),
        ("DevOps Engineer - Remote, Latin America", "Argentina", "unknown"),
        ("DevOps Engineer", "Buenos Aires, Argentina", "ineligible"),
    ],
)
def test_role_advertised_city_by_city(title: str, location: str, verdict: str) -> None:
    offer = make_offer(title=title, location_raw=location)
    assert decide(assess(offer), CompanyMemory()).eligibility.verdict == verdict
