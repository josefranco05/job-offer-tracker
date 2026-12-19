"""The ``make`` and ``render`` workflows (tailor/CLAUDE.md §6, §7). The CLI stays thin.

make:   posting → analysis (cached) → selection → writing → validation → review → coverage
        → out/<date>_<company>_<title>/draft.yaml + coverage.md → tailored_cvs row → render
render: draft.yaml → validation → Typst (page fitting) → ATS check → cv.pdf + the file to send
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncEngine

from candidate.profile import ProfileIndex
from common.text import slug
from db.engine import session_scope
from llm.base import Budget, CallRecord, LLMError, LLMProvider
from llm.openai_compat import provider_from_settings
from schemas.analysis import Language, OfferAnalysis
from tailor import store
from tailor.analyze import PROMPT_VERSION, analysis_key, analyze
from tailor.config import TailorSettings
from tailor.coverage import Coverage, build_coverage, coverage_markdown
from tailor.draft import Draft, draft_hash, load_draft, save_draft
from tailor.offer import Posting
from tailor.render.ats_check import AtsReport, Expected, check_pdf
from tailor.render.typst import Rendered, build_document, render
from tailor.review import review
from tailor.select import select_facts
from tailor.validate import Finding, Report, Vocabulary, build_vocabulary, validate_draft
from tailor.write import write_content, write_cover_note, writer_input

log = logging.getLogger(__name__)

LLM_CONCURRENCY = 2


@dataclass
class Providers:
    llm: LLMProvider
    write: LLMProvider  # the same provider unless TAILOR_WRITE_MODEL is set
    calls: list[CallRecord] = field(default_factory=list)

    async def aclose(self) -> None:
        await self.llm.aclose()
        if self.write is not self.llm:
            await self.write.aclose()


def open_providers(settings: TailorSettings, engine: AsyncEngine) -> Providers | None:
    """Providers that log every call in ``llm_calls`` and share one budget.

    ``None`` when no LLM is set up.
    """
    calls: list[CallRecord] = []

    async def on_call(call: CallRecord) -> None:
        calls.append(call)
        async with session_scope(engine) as session:
            await store.record_llm_call(session, call)

    budget = Budget(settings.max_llm_calls)
    llm = provider_from_settings(settings.llm, on_call, budget, max_concurrency=LLM_CONCURRENCY)
    if llm is None:
        return None
    write = llm
    if settings.write_model:
        write_settings = settings.llm.model_copy(update={"model": settings.write_model})
        write = (
            provider_from_settings(write_settings, on_call, budget, max_concurrency=LLM_CONCURRENCY)
            or llm
        )
    return Providers(llm, write, calls)


# --- make -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class MakeOptions:
    language: Language | None = None  # default: the posting's language
    pages: Literal[1, 2] = 2
    cover_note: bool = False
    review: bool = True
    render: bool = True


@dataclass
class MakeResult:
    out_dir: Path
    draft: Draft
    report: Report
    coverage: Coverage
    analysis_cached: bool
    attempts: int
    dropped: list[str]
    added: list[str]
    review_flags: list[Finding]
    rendered: RenderOutcome | None = None


async def get_analysis(
    engine: AsyncEngine, posting: Posting, llm: LLMProvider, model: str
) -> tuple[OfferAnalysis, bool]:
    """The cached analysis of this exact posting, or a new one (then cached)."""
    key = analysis_key(posting)
    async with session_scope(engine) as session:
        cached = await store.load_analysis(session, key)
    if cached is not None:
        return cached, True
    analysis = await analyze(posting, llm)
    async with session_scope(engine) as session:
        await store.save_analysis(
            session,
            key=key,
            offer_id=posting.offer_id,
            prompt_version=PROMPT_VERSION,
            model=model,
            analysis=analysis,
        )
    return analysis, False


async def make_cv(
    posting: Posting,
    *,
    engine: AsyncEngine,
    providers: Providers,
    index: ProfileIndex,
    profile_hash: str,
    output_dir: Path,
    model: str,
    today: date,
    options: MakeOptions,
) -> MakeResult:
    analysis, cached = await get_analysis(engine, posting, providers.llm, model)
    language = options.language or analysis.language
    selection = select_facts(analysis, index, pages=options.pages)
    vocab = build_vocabulary(index)
    data = writer_input(analysis, selection, index, language=language, pages=options.pages)
    written = await write_content(providers.write, data, index, vocab, offer_id=posting.offer_id)

    draft = Draft(
        **written.content.model_dump(),
        offer_id=posting.offer_id,
        language=language,
        company=posting.company,
        title=posting.title,
        pages=options.pages,
        keywords=analysis.keywords,
    )
    dropped = list(written.dropped)
    if options.cover_note:
        draft.cover_note, cover_dropped = await write_cover_note(
            providers.write, data, index, vocab, offer_id=posting.offer_id
        )
        dropped += cover_dropped
    flags = await safe_review(draft, index, providers.llm) if options.review else []

    report = validate_draft(draft, index, vocab)
    report.findings += flags
    coverage = build_coverage(analysis, selection.requirement_skills, draft, index)
    out_dir = _new_dir(output_dir, today, posting)
    save_draft(draft, out_dir / "draft.yaml")
    notes = [f"dropped after validation: {p}" for p in dropped]
    notes += [f"added from the profile: {a}" for a in written.added]
    notes += [f"`{f.path}` may say more than its sources: {f.message}" for f in flags]
    (out_dir / "coverage.md").write_text(
        coverage_markdown(coverage, company=posting.company, title=posting.title, extra=notes),
        encoding="utf-8",
    )
    if draft.cover_note:
        (out_dir / "cover_note.md").write_text(
            "\n\n".join(p.text for p in draft.cover_note) + "\n", encoding="utf-8"
        )
    async with session_scope(engine) as session:
        await store.create_cv(
            session,
            offer_id=posting.offer_id,
            company=posting.company,
            title=posting.title,
            language=language,
            out_dir=_abspath(out_dir),
            profile_hash=profile_hash,
            analysis=analysis.model_dump(mode="json"),
            draft=draft.model_dump(mode="json"),
            coverage=coverage.model_dump(mode="json"),
            cost_usd=store.total_cost(providers.calls),
        )
    result = MakeResult(
        out_dir, draft, report, coverage, cached, written.attempts, dropped, written.added, flags
    )
    if options.render and report.ok:
        result.rendered = await render_and_record(out_dir / "draft.yaml", index, engine)
    return result


async def safe_review(draft: Draft, index: ProfileIndex, llm: LLMProvider) -> list[Finding]:
    try:
        return await review(draft, index, llm)
    except LLMError as exc:  # a warning-only step: its failure must not lose the draft
        log.warning("tailor_check skipped", extra={"reason": type(exc).__name__})
        return [Finding("warning", "review", "review_skipped", "LLM review didn't run")]


def _new_dir(output_dir: Path, today: date, posting: Posting) -> Path:
    base = f"{today.isoformat()}_{slug(posting.company)}_{slug(posting.title)}"
    candidate, n = output_dir / base, 2
    while candidate.exists():
        candidate, n = output_dir / f"{base}-{n}", n + 1
    candidate.mkdir(parents=True)
    return candidate


# --- render ---------------------------------------------------------------------------------


@dataclass
class RenderOutcome:
    report: Report  # validation of the draft as it is on disk
    rendered: Rendered | None = None
    ats: AtsReport | None = None
    pdf_path: Path | None = None
    send_path: Path | None = None

    @property
    def ok(self) -> bool:
        return self.report.ok and self.ats is not None and self.ats.ok


def send_name(person_name: str, company: str) -> str:
    """``<Name>_<Surname>_CV_<Company>.pdf``.

    DECISION: with three or more names, the surname is the second to last: Spanish naming puts the
    first surname there ("Valentina Ríos Moreno" → Valentina_Rios).
    """
    parts = person_name.split()
    surname = parts[-2] if len(parts) >= 3 else parts[-1]  # noqa: PLR2004
    first, last, employer = (slug(p, sep="_").title() for p in (parts[0], surname, company))
    return f"{first}_{last}_CV_{employer}.pdf"


def render_draft(
    draft_path: Path, index: ProfileIndex, vocab: Vocabulary | None = None
) -> RenderOutcome:
    """Validate, render with page fitting, read back. Writes the PDFs only when all of it passes."""
    draft = load_draft(draft_path)
    outcome = RenderOutcome(validate_draft(draft, index, vocab))
    if not outcome.report.ok:
        return outcome
    rendered = render(draft, index)
    expected = Expected.from_document(
        build_document(rendered.draft, index), draft.keywords, draft.pages
    )
    outcome.rendered, outcome.ats = rendered, check_pdf(rendered.pdf, expected)
    if outcome.ats.ok:
        folder = draft_path.parent
        outcome.pdf_path = folder / "cv.pdf"
        outcome.send_path = folder / send_name(index.profile.person.name, draft.company)
        for path in (outcome.pdf_path, outcome.send_path):
            path.write_bytes(rendered.pdf)
    return outcome


async def render_and_record(
    draft_path: Path, index: ProfileIndex, engine: AsyncEngine | None
) -> RenderOutcome:
    outcome = render_draft(draft_path, index)
    if engine is not None and outcome.ok and outcome.pdf_path is not None:
        await record_render(engine, draft_path, outcome.pdf_path)
    return outcome


async def record_render(engine: AsyncEngine, draft_path: Path, pdf_path: Path) -> bool:
    """Update the draft's row, if it has one (a hand-made draft doesn't). Returns whether it did."""
    draft = load_draft(draft_path)
    out_dir, pdf = _abspath(draft_path.parent), _abspath(pdf_path)
    async with session_scope(engine) as session:
        row = await store.cv_by_dir(session, out_dir)
        if row is None:
            return False
        await store.update_cv(
            session,
            row,
            draft=draft.model_dump(mode="json"),
            pdf_path=pdf,
            rendered_draft_hash=draft_hash(draft),
            status="draft",  # an edited and re-rendered CV needs approving again
            approved_at=None,
        )
    return True


def _abspath(path: Path) -> str:
    """The key ``tailored_cvs`` uses for a folder or file."""
    return str(path.resolve())
