"""Analysis, selection, writing with retry, coverage and review (tailor/CLAUDE.md §6.1-§6.5)."""

from __future__ import annotations

import json

import pytest
from fakes import ScriptedLLM
from tailor_support import fixture_analysis, line, valid_content

from llm.base import LLMError
from schemas.analysis import OfferAnalysis
from tailor.analyze import analysis_key, analysis_prompt, analyze, keep_verbatim
from tailor.coverage import build_coverage, coverage_markdown
from tailor.draft import CVContent, Draft
from tailor.make import safe_review
from tailor.offer import Posting
from tailor.profile import ProfileIndex
from tailor.review import Flag, ReviewAnswer, review_input
from tailor.select import match_requirements, select_facts
from tailor.validate import Vocabulary
from tailor.write import CoverNote, write_content, write_cover_note, writer_input, writer_prompt

# --- analysis -------------------------------------------------------------------------------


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


# --- selection ------------------------------------------------------------------------------


def test_requirements_map_through_aliases_only(posting: Posting, index: ProfileIndex) -> None:
    mapped = match_requirements(keep_verbatim(fixture_analysis(), posting), index)
    assert mapped["r1"] == {"python"}
    assert mapped["r2"] == {"postgresql"}  # "Postgres" is an alias
    assert mapped["r3"] == {"kubernetes", "aws"}
    assert mapped["r4"] == set()  # Rust: not in the profile, stays a gap
    assert mapped["r5"] == {"kafka"}


def test_selection_ranks_must_matches_first_and_keeps_recent_roles(
    posting: Posting, index: ProfileIndex
) -> None:
    analysis = keep_verbatim(fixture_analysis(), posting)
    selection = select_facts(analysis, index, pages=1)
    assert len(selection.facts) <= 24 + 6
    top = selection.facts[0]
    assert top.must >= 2  # k8s on AWS, or the PostgreSQL ledger in Python
    for role in ("exp-norte", "exp-cafetal", "exp-andes"):
        assert sum(1 for f in selection.facts if f.ref.owner_id == role) >= 2
    assert selection.roles[:3] == ["exp-norte", "exp-cafetal", "exp-andes"]
    assert {"python", "postgresql", "kubernetes", "aws", "kafka"} <= selection.skill_ids


def test_writer_input_has_no_contact_details(posting: Posting, index: ProfileIndex) -> None:
    analysis = keep_verbatim(fixture_analysis(), posting)
    data = writer_input(analysis, select_facts(analysis, index), index, language="en", pages=2)
    dumped = json.dumps(data, ensure_ascii=False)
    person = index.profile.person
    for secret in (person.email, person.phone or "", person.name, *(lk.url for lk in person.links)):
        assert secret not in dumped


# --- writing --------------------------------------------------------------------------------


@pytest.fixture
def data(posting: Posting, index: ProfileIndex) -> dict[str, object]:
    analysis = keep_verbatim(fixture_analysis(), posting)
    return writer_input(analysis, select_facts(analysis, index), index, language="en", pages=2)


def _bad(index: ProfileIndex) -> CVContent:
    content = valid_content(index)
    content.roles[1].bullets[1] = line(
        "Added Redis caching to the tracking API, lowering median latency by 90%.", "cafetal-redis"
    )
    return content


async def test_valid_answer_needs_one_call(
    data: dict[str, object], index: ProfileIndex, vocab: Vocabulary
) -> None:
    llm = ScriptedLLM({CVContent: [valid_content(index)]})
    result = await write_content(llm, data, index, vocab, offer_id="o1")
    assert result.attempts == 1 and result.report.ok and not result.dropped
    assert llm.purposes() == ["tailor_write"]
    assert llm.prompts[0].offer_id == "o1"


async def test_errors_get_one_retry_with_the_list(
    data: dict[str, object], index: ProfileIndex, vocab: Vocabulary
) -> None:
    llm = ScriptedLLM({CVContent: [_bad(index), valid_content(index)]})
    result = await write_content(llm, data, index, vocab, offer_id=None)
    assert result.attempts == 2 and result.report.ok and not result.dropped
    retry = llm.prompts[1]
    assert retry.system == llm.prompts[0].system  # same prefix: the cache still hits
    assert retry.user.startswith(llm.prompts[0].user)
    assert "roles[1].bullets[1]: number 90% is not in the cited facts' metrics" in retry.user


async def test_still_wrong_after_retry_is_dropped(
    data: dict[str, object], index: ProfileIndex, vocab: Vocabulary
) -> None:
    llm = ScriptedLLM({CVContent: [_bad(index), _bad(index)]})
    result = await write_content(llm, data, index, vocab, offer_id=None)
    assert result.attempts == 2
    assert result.dropped == ["roles[1].bullets[1]"]
    assert result.report.ok
    assert all("90%" not in b.text for r in result.content.roles for b in r.bullets)


async def test_ids_outside_the_input_are_errors(
    posting: Posting, index: ProfileIndex, vocab: Vocabulary
) -> None:
    analysis = keep_verbatim(fixture_analysis(), posting)
    data = writer_input(analysis, select_facts(analysis, index), index, language="en", pages=2)
    data["facts"] = [f for f in data["facts"] if f["id"] != "cafetal-redis"]
    content = valid_content(index)
    llm = ScriptedLLM({CVContent: [content, content]})
    result = await write_content(llm, data, index, vocab, offer_id=None)
    assert "not_given" in llm.prompts[1].user or "was not in the input" in llm.prompts[1].user
    assert all("cafetal-redis" not in b.sources for r in result.content.roles for b in r.bullets)


async def test_missing_recent_role_is_filled_from_the_profile(
    data: dict[str, object], index: ProfileIndex, vocab: Vocabulary
) -> None:
    content = valid_content(index)
    content.roles = [r for r in content.roles if r.experience_id != "exp-andes"]
    content.education = []
    result = await write_content(
        ScriptedLLM({CVContent: [content]}), data, index, vocab, offer_id=None
    )
    assert [r.experience_id for r in result.content.roles][:3] == [
        "exp-norte",
        "exp-cafetal",
        "exp-andes",
    ]
    andes = result.content.roles[2]
    assert all(b.text == index.facts[b.sources[0]].fact.text for b in andes.bullets)
    assert result.content.education == ["edu-systems"]
    assert any("exp-andes" in a for a in result.added)


async def test_cover_note_keeps_only_valid_paragraphs(
    data: dict[str, object], index: ProfileIndex, vocab: Vocabulary
) -> None:
    note = CoverNote(
        paragraphs=[
            line("I led the redesign of a payments ledger on PostgreSQL.", "norte-ledger"),
            line("I led a team of 30 engineers at Google.", "norte-mentoring"),
        ]
    )
    llm = ScriptedLLM({CoverNote: [note]})
    kept, dropped = await write_cover_note(llm, data, index, vocab, offer_id=None)
    assert [p.sources for p in kept] == [["norte-ledger"]]
    assert dropped == ["cover_note[1]"]
    assert llm.purposes() == ["tailor_write"]


def test_writer_prompt_is_stable(data: dict[str, object]) -> None:
    first = writer_prompt(data, offer_id=None)
    assert first == writer_prompt(data, offer_id=None)
    assert first.purpose == "tailor_write"


# --- coverage -------------------------------------------------------------------------------


def test_coverage_statuses_with_must_gaps_first(posting: Posting, index: ProfileIndex) -> None:
    analysis = keep_verbatim(fixture_analysis(), posting)
    content = valid_content(index)
    content.roles[2].bullets = []  # no Airflow/BigQuery bullets
    coverage = build_coverage(analysis, match_requirements(analysis, index), content, index)
    by_id = {i.requirement_id: i for i in coverage.items}
    assert by_id["r1"].status == "covered" and by_id["r1"].covered_by
    assert by_id["r2"].status == "covered"
    assert by_id["r3"].status == "covered"
    assert by_id["r4"].status == "gap" and by_id["r4"].note == "not in the profile"
    assert by_id["r6"].status == "partial"  # names no skill
    assert coverage.items[0].requirement_id == "r4"  # must + gap comes first
    assert [i.kind for i in coverage.items][-1] == "nice"


def test_coverage_markdown(posting: Posting, index: ProfileIndex) -> None:
    analysis = keep_verbatim(fixture_analysis(), posting)
    coverage = build_coverage(
        analysis, match_requirements(analysis, index), valid_content(index), index
    )
    text = coverage_markdown(coverage, company="Acme", title="Engineer", extra=["dropped x"])
    assert text.startswith("# Coverage: Engineer at Acme")
    assert "- [ ] **must / gap**: Experience with Rust" in text
    assert "## Notes" in text and "- dropped x" in text


# --- review (tailor_check) ------------------------------------------------------------------


async def test_review_flags_are_warnings_for_known_paths(draft: Draft, index: ProfileIndex) -> None:
    answer = ReviewAnswer(
        flags=[
            Flag(path="roles[0].bullets[0]", reason="Says 'redesign', source says the same."),
            Flag(path="roles[99].bullets[0]", reason="Hallucinated path."),
        ]
    )
    llm = ScriptedLLM({ReviewAnswer: [answer]})
    findings = await safe_review(draft, index, llm)
    assert [(f.level, f.path, f.code) for f in findings] == [
        ("warning", "roles[0].bullets[0]", "may_overstate")
    ]
    assert llm.purposes() == ["tailor_check"]
    person = index.profile.person
    assert person.email not in llm.prompts[0].user and person.name not in llm.prompts[0].user


async def test_review_failure_is_only_a_warning(draft: Draft, index: ProfileIndex) -> None:
    findings = await safe_review(draft, index, ScriptedLLM({ReviewAnswer: [LLMError("down")]}))
    assert [f.code for f in findings] == ["review_skipped"]


def test_review_input_pairs_lines_with_source_texts(draft: Draft, index: ProfileIndex) -> None:
    items = review_input(draft, index)
    first_bullet = next(i for i in items if i["path"] == "roles[0].bullets[0]")
    assert first_bullet["sources"] == [index.facts["norte-ledger"].fact.text]
