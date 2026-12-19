"""What a posting asks for: verbatim filtering, cache key, LLM call (tailor/CLAUDE.md §6.1)."""

from __future__ import annotations

from fakes import ScriptedLLM, fixture_analysis

from offers.analysis import analysis_key, analysis_prompt, analyze, keep_verbatim
from offers.posting import Posting
from schemas.analysis import OfferAnalysis


def test_keep_verbatim_drops_invented_requirements_and_keywords(posting: Posting) -> None:
    analysis = keep_verbatim(fixture_analysis(), posting)
    assert [r.id for r in analysis.requirements] == ["r1", "r2", "r3", "r4", "r5", "r6"]
    assert "Haskell" not in analysis.keywords
    assert "Kafka" in analysis.keywords


def test_quotes_survive_bullets_case_and_punctuation(posting: Posting) -> None:
    analysis = fixture_analysis()
    analysis.requirements[0].text = "- 5+ YEARS   building backend services in Python."
    assert keep_verbatim(analysis, posting).requirements[0].id == "r1"


def test_analysis_key_depends_on_content_and_prompt_version(posting: Posting) -> None:
    same = Posting(None, "Other company", posting.title, posting.description)
    assert analysis_key(same) == analysis_key(posting)  # the company isn't part of the key
    edited = Posting(None, posting.company, posting.title, posting.description + " More.")
    assert analysis_key(edited) != analysis_key(posting)
    assert analysis_prompt(posting).purpose == "tailor_analyze"


async def test_analyze_calls_the_llm_once_and_filters(posting: Posting) -> None:
    llm = ScriptedLLM({OfferAnalysis: [fixture_analysis()]})
    analysis = await analyze(posting, llm)
    assert llm.purposes() == ["tailor_analyze"]
    assert len(analysis.requirements) == 6
    assert "Senior Python Engineer" in llm.prompts[0].user
