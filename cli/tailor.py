"""The ``tailor`` command (tailor/CLAUDE.md §8). The work is in ``tailor.make`` and friends."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, NoReturn, cast

import typer
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from db import aio
from db.engine import create_engine, session_scope
from llm.base import LLMError, LLMProvider
from tailor import store
from tailor.config import TailorSettings, get_settings
from tailor.draft import DraftError, draft_hash, load_draft
from tailor.offer import Posting, PostingError, posting_from_db, posting_from_file
from tailor.profile import (
    ProfileError,
    ProfileIndex,
    build_index,
    check_profile,
    load_profile,
    profile_hash,
    profile_stats,
)
from tailor.validate import Finding, Report

app = typer.Typer(
    name="tailor",
    help="Build a truthful, ATS-friendly CV for one offer from your master profile.",
    no_args_is_help=True,
)
profile_app = typer.Typer(help="Check and inspect the master profile.", no_args_is_help=True)
app.add_typer(profile_app, name="profile")

EXIT_FAILURE = 1


class Lang(StrEnum):
    en = "en"
    es = "es"


class Status(StrEnum):
    draft = "draft"
    approved = "approved"


def _fail(message: str) -> NoReturn:
    typer.echo(message, err=True)
    raise typer.Exit(code=EXIT_FAILURE)


@app.callback()
def main() -> None:
    logging.basicConfig(
        level=get_settings().log_level.upper(), format="%(levelname)s %(name)s %(message)s"
    )


def _index(settings: TailorSettings, path: Path | None = None) -> ProfileIndex:
    try:
        return build_index(load_profile(path or settings.profile_path))
    except ProfileError as exc:
        _fail("Profile problems:\n" + "\n".join(f"  {p}" for p in exc.problems))


def _print_findings(findings: list[Finding]) -> None:
    for f in sorted(findings, key=lambda f: f.level != "error"):
        typer.echo(f"  {f.level:<7} {f.path}: {f.message}")


def _db[T](settings: TailorSettings, work: Callable[[AsyncEngine], Awaitable[T]]) -> T:
    """Run ``work`` with an engine; turn connection and schema errors into a readable message."""

    async def go() -> T:
        engine = create_engine(settings.database.url)
        try:
            return await work(engine)
        finally:
            await engine.dispose()

    try:
        return aio.run(go())
    except DBAPIError as exc:
        _fail(
            "Database error. Is it running (`docker compose up -d`) and migrated "
            f"(`uv run alembic upgrade head`)? {type(exc.orig).__name__}"
        )


# --- profile --------------------------------------------------------------------------------


@profile_app.command("validate")
def profile_validate(
    path: Annotated[
        Path | None, typer.Option(help="Profile file (default TAILOR_PROFILE_PATH).")
    ] = None,
) -> None:
    """Check IDs, skill references, dates and metrics. Exits 1 on errors."""
    settings = get_settings()
    target = path or settings.profile_path
    try:
        profile = load_profile(target)
    except ProfileError as exc:
        _fail("Profile problems:\n" + "\n".join(f"  {p}" for p in exc.problems))
    issues = check_profile(profile, date.today())
    for issue in issues:
        typer.echo(f"  {issue.level:<7} {issue.where}: {issue.message}")
    errors = sum(1 for i in issues if i.level == "error")
    typer.echo(f"{target}: {errors} errors, {len(issues) - errors} warnings.")
    if errors:
        raise typer.Exit(code=EXIT_FAILURE)


@profile_app.command("stats")
def profile_stats_cmd(
    path: Annotated[
        Path | None, typer.Option(help="Profile file (default TAILOR_PROFILE_PATH).")
    ] = None,
) -> None:
    """Counts of roles, facts, skills and aliases."""
    index = _index(get_settings(), path)
    s = profile_stats(index.profile)
    typer.echo(
        f"{s.roles} roles, {s.facts} facts, {s.projects} projects, {s.skills} skills "
        f"({s.aliases} aliases), {s.summaries} summaries, {s.education} education, "
        f"{s.certifications} certification{'' if s.certifications == 1 else 's'}"
    )
    typer.echo("Facts per role: " + ", ".join(f"{k} {v}" for k, v in s.facts_per_role.items()))
    typer.echo(
        "Skills per category: " + ", ".join(f"{k} {v}" for k, v in s.skills_per_category.items())
    )
    typer.echo("Facts per scope: " + ", ".join(f"{k} {v}" for k, v in s.facts_per_scope.items()))


# --- make / check / render ------------------------------------------------------------------


@app.command()
def make(  # noqa: PLR0917  (Typer maps each parameter to an option)
    offer_id: Annotated[str | None, typer.Argument(help="Offer ID from the offers table.")] = None,
    file: Annotated[
        Path | None, typer.Option("--file", help="Pasted posting text instead.")
    ] = None,
    url: Annotated[
        str | None, typer.Option("--url", help="The posting's web page instead.")
    ] = None,
    company: Annotated[
        str | None, typer.Option(help="Company: required with --file, overrides the page's.")
    ] = None,
    title: Annotated[
        str | None,
        typer.Option(help="Job title (default: the page's, or the file's first line)."),
    ] = None,
    lang: Annotated[Lang | None, typer.Option(help="CV language (default: the posting's).")] = None,
    pages: Annotated[int, typer.Option(min=1, max=2, help="Page limit.")] = 2,
    cover_note: Annotated[bool, typer.Option(help="Also write a short cover note.")] = False,
    review: Annotated[bool, typer.Option(help="LLM check for overstated lines (warnings).")] = True,
    render: Annotated[bool, typer.Option(help="Render the PDF when the draft is valid.")] = True,
) -> None:
    """Make a draft CV for one offer: analyze, select, write, validate, coverage, render."""
    from tailor.make import MakeOptions, make_cv, open_providers  # noqa: PLC0415

    if sum(source is not None for source in (offer_id, file, url)) != 1:
        raise typer.BadParameter("give one of: an offer ID, --file or --url.")
    if file is not None and not company:
        raise typer.BadParameter("--file needs --company.")
    settings = get_settings()
    index = _index(settings)
    options = MakeOptions(
        language=lang.value if lang else None,
        pages=cast(Literal[1, 2], pages),
        cover_note=cover_note,
        review=review,
        render=render,
    )

    async def read(engine: AsyncEngine, llm: LLMProvider) -> Posting:
        if file is not None:
            return posting_from_file(file, company=company or "", title=title)
        if url is not None:
            from tailor.offer_url import posting_from_url  # noqa: PLC0415

            return await posting_from_url(
                url,
                engine=engine,
                fetch_settings=settings.fetch,
                llm=llm,
                company=company,
                title=title,
            )
        async with session_scope(engine) as session:
            return await posting_from_db(session, offer_id or "")

    async def work(engine: AsyncEngine) -> Any:
        providers = open_providers(settings, engine)
        if providers is None:
            _fail("No LLM configured: set FINDER_LLM_API_KEY and FINDER_LLM_MODEL in .env.")
        try:
            posting = await read(engine, providers.llm)
            return await make_cv(
                posting,
                engine=engine,
                providers=providers,
                index=index,
                profile_hash=profile_hash(settings.profile_path),
                output_dir=settings.output_dir,
                model=settings.llm.model or "",
                today=date.today(),
                options=options,
            ), providers
        finally:
            await providers.aclose()

    try:
        result, providers = _db(settings, work)
    except PostingError as exc:
        _fail(str(exc))
    except LLMError as exc:
        _fail(f"LLM call failed: {exc}")
    typer.echo(f"Draft: {result.out_dir / 'draft.yaml'}")
    typer.echo(
        f"Analysis {'from cache' if result.analysis_cached else 'new'}; writer attempts "
        f"{result.attempts}; {len(providers.calls)} LLM calls, "
        f"~${store.total_cost(providers.calls):.4f}."
    )
    cov = result.coverage
    typer.echo(
        f"Coverage: {cov.count('covered')} covered, {cov.count('partial')} partial, "
        f"{cov.count('gap')} gaps ({cov.count('gap', 'must')} on musts). See coverage.md."
    )
    for item in result.dropped:
        typer.echo(f"  dropped {item}")
    for item in result.added:
        typer.echo(f"  added   {item}")
    _print_findings(result.report.findings)
    if result.rendered is not None:
        _print_render(result.rendered)
    elif not result.report.ok:
        typer.echo("Fix the errors in draft.yaml, then run `tailor render` on it.")
    else:
        typer.echo("Edit draft.yaml if needed, then run `tailor render` on it.")


@app.command()
def check(
    draft: Annotated[Path, typer.Argument(help="draft.yaml")],
    llm: Annotated[bool, typer.Option(help="Also run the LLM review (warnings only).")] = False,
) -> None:
    """Re-validate a draft after editing it. Exits 1 on errors."""
    settings = get_settings()
    index = _index(settings)
    loaded = _load(draft)
    from tailor.validate import validate_draft  # noqa: PLC0415

    report = validate_draft(loaded, index)
    if llm:
        report.findings += _review(settings, loaded, index)
    _print_findings(report.findings)
    typer.echo(f"{len(report.errors)} errors, {len(report.warnings)} warnings.")
    if not report.ok:
        raise typer.Exit(code=EXIT_FAILURE)


def _review(settings: TailorSettings, draft: Any, index: ProfileIndex) -> list[Finding]:
    from tailor.make import open_providers, safe_review  # noqa: PLC0415

    async def work(engine: AsyncEngine) -> list[Finding]:
        providers = open_providers(settings, engine)
        if providers is None:
            _fail("No LLM configured: set FINDER_LLM_API_KEY and FINDER_LLM_MODEL in .env.")
        try:
            return await safe_review(draft, index, providers.llm)
        finally:
            await providers.aclose()

    return _db(settings, work)


def _load(path: Path) -> Any:
    try:
        return load_draft(path)
    except DraftError as exc:
        _fail("Draft problems:\n" + "\n".join(f"  {p}" for p in exc.problems))


@app.command("render")
def render_cmd(draft: Annotated[Path, typer.Argument(help="draft.yaml")]) -> None:
    """Validate, render the PDF and run the ATS check. Exits 1 if any of them fails."""
    from tailor.make import record_render, render_draft  # noqa: PLC0415

    settings = get_settings()
    index = _index(settings)
    _load(draft)
    outcome = render_draft(draft, index)
    _print_render(outcome)
    if not outcome.ok:
        raise typer.Exit(code=EXIT_FAILURE)
    assert outcome.pdf_path is not None
    pdf_path = outcome.pdf_path
    try:
        if not _db(settings, lambda engine: record_render(engine, draft, pdf_path)):
            typer.echo("(Not in the database: a hand-made draft. `approve` needs one from `make`.)")
    except typer.Exit:
        typer.echo("(Rendered, but the database wasn't updated.)", err=True)


def _print_render(outcome: Any) -> None:
    report: Report = outcome.report
    if not report.ok:
        _print_findings(report.findings)
        typer.echo("Not rendered: fix the errors above.")
        return
    rendered, ats = outcome.rendered, outcome.ats
    if rendered.dropped:
        typer.echo(
            f"To fit {rendered.draft.pages} page(s), left out: {', '.join(rendered.dropped)}"
        )
    typer.echo(f"{ats.pages} page(s). Keywords found: {', '.join(ats.keywords_found) or '-'}")
    if ats.keywords_missing:
        typer.echo(f"Keywords missing: {', '.join(ats.keywords_missing)}")
    if not ats.ok:
        for problem in ats.problems:
            typer.echo(f"  ATS check failed: {problem}")
        typer.echo("No PDF written.")
        return
    typer.echo(f"PDF: {outcome.pdf_path}\nTo send: {outcome.send_path}")


# --- workflow -------------------------------------------------------------------------------


@app.command()
def approve(draft: Annotated[Path, typer.Argument(help="draft.yaml")]) -> None:
    """Mark a rendered CV as approved. Only you decide this; nothing is sent anywhere."""
    settings = get_settings()
    index = _index(settings)
    loaded = _load(draft)
    from tailor.validate import validate_draft  # noqa: PLC0415

    if not validate_draft(loaded, index).ok:
        _fail("The draft has errors: run `tailor check` on it.")
    current = draft_hash(loaded)

    async def work(engine: AsyncEngine) -> str:
        async with session_scope(engine) as session:
            row = await store.cv_by_dir(session, str(draft.parent.resolve()))
            if row is None:
                return "This draft isn't in the database (only drafts from `tailor make` are)."
            pdf = row.pdf_path
            if row.rendered_draft_hash != current or not pdf or not await _exists(pdf):
                return "The draft changed since its PDF was rendered: run `tailor render` first."
            await store.approve_cv(session, row, now=datetime.now(UTC))
            return ""

    problem = _db(settings, work)
    if problem:
        _fail(problem)
    typer.echo(f"Approved: {draft.parent}")


async def _exists(path: str) -> bool:
    return await asyncio.to_thread(os.path.isfile, path)


@app.command("list")
def list_cmd(
    status: Annotated[Status | None, typer.Option(help="Only CVs with this status.")] = None,
) -> None:
    """CVs made so far, newest first."""
    settings = get_settings()

    async def work(engine: AsyncEngine) -> list[tuple[str, ...]]:
        async with session_scope(engine) as session:
            rows = await store.list_cvs(session, status.value if status else None)
            return [
                (
                    str(r.id),
                    r.status,
                    r.created_at.date().isoformat(),
                    r.company,
                    r.title,
                    r.offer_id or "-",
                    r.out_dir,
                )
                for r in rows
            ]

    rows = _db(settings, work)
    if not rows:
        typer.echo("No CVs yet.")
        return
    for row in rows:
        typer.echo("  ".join(row))


@app.command("open")
def open_cmd(
    offer_id: Annotated[str, typer.Argument(help="Offer ID.")],
    launch: Annotated[bool, typer.Option(help="Open it with the system viewer.")] = True,
) -> None:
    """Show (and open) the latest CV made for an offer."""
    settings = get_settings()

    async def work(engine: AsyncEngine) -> tuple[str, str | None] | None:
        async with session_scope(engine) as session:
            row = await store.latest_for_offer(session, offer_id)
            return None if row is None else (row.out_dir, row.pdf_path)

    found = _db(settings, work)
    if found is None:
        _fail(f"No CV for offer {offer_id!r}. Make one with `tailor make {offer_id}`.")
    out_dir, pdf_path = found
    target = pdf_path if pdf_path and Path(pdf_path).is_file() else out_dir
    typer.echo(target)
    if launch:
        typer.launch(target)
