"""End to end against the test database: make → render → approve (tailor/CLAUDE.md §9, §10)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fakes import FIXTURES, ScriptedLLM, fixture_analysis, make_offer
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
from tailor_support import valid_content

from candidate.profile import ProfileIndex, build_index
from db.engine import create_engine, session_scope
from db.llm_calls import record_llm_call
from db.models import LlmCall, OfferAnalysisRow, TailoredCv
from finder.store import upsert_offers
from llm.base import CallRecord
from llm.config import LLMSettings
from offers.posting import PostingError, posting_from_db
from schemas.analysis import OfferAnalysis
from tailor import store
from tailor.config import TailorSettings
from tailor.draft import CVContent, draft_hash, load_draft, save_draft
from tailor.make import MakeOptions, Providers, make_cv, open_providers, record_render, render_draft
from tailor.render.ats_check import extract_text
from tailor.review import ReviewAnswer

pytestmark = pytest.mark.db
TODAY = date(2026, 12, 18)


async def _store_offer(engine: AsyncEngine) -> str:
    text = (FIXTURES / "posting_backend.txt").read_text(encoding="utf-8")
    title, _, description = text.partition("\n")
    offer = make_offer(company="Acme Pagos", title=title.strip(), description_text=description)
    async with session_scope(engine) as session:
        await upsert_offers(session, [offer], now=datetime(2026, 12, 18, tzinfo=UTC))
    return offer.id


def _providers(index: ProfileIndex, *, analysis: bool = True) -> Providers:
    answers: dict[type, list[object]] = {
        CVContent: [valid_content(index)] * 2,  # copied facts: one retry
        ReviewAnswer: [ReviewAnswer()],
    }
    if analysis:
        answers[OfferAnalysis] = [fixture_analysis()]
    llm = ScriptedLLM(answers)  # type: ignore[arg-type]
    return Providers(llm, llm)


async def test_end_to_end_offer_to_approved_pdf(
    migrated_engine: AsyncEngine, index: ProfileIndex, tmp_path: Path
) -> None:
    offer_id = await _store_offer(migrated_engine)
    async with session_scope(migrated_engine) as session:
        posting = await posting_from_db(session, offer_id)
    providers = _providers(index)
    result = await make_cv(
        posting,
        engine=migrated_engine,
        providers=providers,
        index=index,
        profile_hash="p" * 64,
        output_dir=tmp_path,
        model="fake-model",
        today=TODAY,
        options=MakeOptions(),
    )
    llm = providers.llm
    assert isinstance(llm, ScriptedLLM)
    assert llm.purposes() == ["analyze", "tailor_write", "tailor_write", "tailor_check"]

    assert result.out_dir == tmp_path / "2026-12-18_acme-pagos_senior-python-engineer"
    assert result.report.ok and not result.analysis_cached
    assert result.rendered is not None and result.rendered.ok, result.rendered
    assert (result.out_dir / "draft.yaml").is_file()
    assert (result.out_dir / "coverage.md").read_text(encoding="utf-8").startswith("# Coverage")
    send = result.out_dir / "Valentina_Rios_CV_Acme_Pagos.pdf"
    assert send.is_file() and (result.out_dir / "cv.pdf").read_bytes() == send.read_bytes()
    text, pages = extract_text(send.read_bytes())
    assert pages <= 2 and "Norte Pagos" in text
    assert result.rendered.ats is not None
    assert "Rust" in result.rendered.ats.keywords_missing  # a gap stays a gap

    draft = load_draft(result.out_dir / "draft.yaml")
    assert draft.offer_id == offer_id and draft.keywords
    async with session_scope(migrated_engine) as session:
        row = await store.cv_by_dir(session, str(result.out_dir.resolve()))
        assert row is not None and row.status == "draft" and row.offer_id == offer_id
        assert row.rendered_draft_hash == draft_hash(draft)
        assert row.pdf_path and row.coverage and row.analysis
        cached = await session.scalar(select(OfferAnalysisRow))
        assert cached is not None and cached.offer_id == offer_id

    # The same posting again: the analysis comes from the cache, the folder is new.
    again = await make_cv(
        posting,
        engine=migrated_engine,
        providers=_providers(index, analysis=False),
        index=index,
        profile_hash="p" * 64,
        output_dir=tmp_path,
        model="fake-model",
        today=TODAY,
        options=MakeOptions(review=False, render=False),
    )
    assert again.analysis_cached
    assert again.out_dir.name.endswith("-2") and again.rendered is None


async def test_non_management_offer_never_sees_the_management_role(
    migrated_engine: AsyncEngine, index: ProfileIndex, tmp_path: Path
) -> None:
    profile = index.profile.model_copy(deep=True)
    engineer = profile.experience[0]
    manager = engineer.model_copy(
        update={
            "id": "exp-manager",
            "title": "Engineering Manager",
            "titles_alt": [],
            "start": "2025-01",
            "folds_into": engineer.id,
            "facts": [engineer.facts[0].model_copy(update={"id": "manager-ledger"})],
        }
    )
    engineer.end = "2025-01"
    profile.experience.insert(0, manager)
    full = build_index(profile)
    async with session_scope(migrated_engine) as session:
        posting = await posting_from_db(session, await _store_offer(migrated_engine))

    async def make(*, management: bool | None, analysis: bool) -> tuple[str, str, bool]:
        providers = _providers(index, analysis=analysis)
        result = await make_cv(
            posting,
            engine=migrated_engine,
            providers=providers,
            index=full,
            profile_hash="p" * 64,
            output_dir=tmp_path,
            model="fake-model",
            today=TODAY,
            options=MakeOptions(review=False, management=management),
        )
        assert isinstance(providers.llm, ScriptedLLM)
        # `render` and `check` start from the whole profile again.
        outcome = render_draft(result.out_dir / "draft.yaml", full)
        assert outcome.ok and outcome.pdf_path is not None, outcome
        sent = providers.llm.prompts[-1].user
        return sent, extract_text(outcome.pdf_path.read_bytes())[0], result.draft.management

    sent, cv, management = await make(management=None, analysis=True)  # Senior Python Engineer
    assert not management
    assert "Engineering Manager" not in sent and "Engineering Manager" not in cv
    assert "Mar 2022 – Present" in cv
    sent, cv, management = await make(management=True, analysis=False)
    assert management
    assert "Engineering Manager" in sent and "Engineering Manager" in cv
    assert "Mar 2022 – Jan 2025" in cv


async def test_unknown_offer_id(migrated_engine: AsyncEngine) -> None:
    async with session_scope(migrated_engine) as session:
        with pytest.raises(PostingError, match="no offer"):
            await posting_from_db(session, "nope")


async def test_tailor_purposes_are_allowed_in_llm_calls(migrated_engine: AsyncEngine) -> None:
    def call(purpose: str) -> CallRecord:
        return CallRecord(
            purpose=purpose,
            model="m",
            mode="strict",
            subject_url=None,
            offer_id=None,
            prompt_tokens=10,
            completion_tokens=5,
            cache_hit_tokens=None,
            cache_miss_tokens=None,
            cost_estimate_usd=Decimal("0.0001"),
            attempts=1,
            success=True,
            error=None,
            latency_ms=12,
        )

    async with session_scope(migrated_engine) as session:
        for purpose in ("analyze", "tailor_write", "tailor_check"):
            await record_llm_call(session, call(purpose))
    async with session_scope(migrated_engine) as session:
        rows = (await session.scalars(select(LlmCall))).all()
        assert sorted(r.purpose for r in rows) == ["analyze", "tailor_check", "tailor_write"]
        assert all(r.crawl_run_id is None for r in rows)
    with pytest.raises(IntegrityError):
        async with session_scope(migrated_engine) as session:
            await record_llm_call(session, call("tailor_analyze"))


async def test_hand_made_draft_renders_without_a_row(
    migrated_engine: AsyncEngine, index: ProfileIndex, tmp_path: Path
) -> None:
    from tailor_support import make_draft  # noqa: PLC0415

    path = tmp_path / "base" / "draft.yaml"
    save_draft(make_draft(index), path)
    outcome = render_draft(path, index)
    assert outcome.ok and outcome.pdf_path is not None
    assert not await record_render(migrated_engine, path, outcome.pdf_path)
    async with session_scope(migrated_engine) as session:
        assert (await session.scalars(select(TailoredCv))).all() == []


async def test_providers_share_a_budget_and_use_the_write_model() -> None:
    engine = create_engine("postgresql+asyncpg://u:p@localhost:1/none")  # never connected
    try:
        assert open_providers(TailorSettings(llm=LLMSettings()), engine) is None
        settings = TailorSettings(
            llm=LLMSettings(api_key="sk-test", model="small"), write_model="big", max_llm_calls=3
        )
        providers = open_providers(settings, engine)
        assert providers is not None and providers.write is not providers.llm
        assert providers.llm._model == "small"  # type: ignore[attr-defined]
        assert providers.write._model == "big"  # type: ignore[attr-defined]
        assert providers.llm._budget is providers.write._budget  # type: ignore[attr-defined]
        assert providers.llm._semaphore._value == 2  # type: ignore[attr-defined]
        await providers.aclose()
        same = open_providers(TailorSettings(llm=LLMSettings(api_key="k", model="m")), engine)
        assert same is not None and same.write is same.llm
        await same.aclose()
    finally:
        await engine.dispose()
