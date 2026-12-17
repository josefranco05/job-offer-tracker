"""Typer CLI (CLAUDE.md §8)."""

from __future__ import annotations

import json
import re
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any, NoReturn

import typer

from finder import aio
from finder.config import get_settings
from finder.crawl.blocklist import Blocklist
from finder.log import configure_logging
from finder.models.database import create_engine, session_scope
from finder.models.offer import Offer
from finder.seeds import AtsName, BoardSeed, SeedError, add_seed, load_seeds
from finder.sources.registry import fingerprint_url

app = typer.Typer(
    name="finder",
    help="Discover remote job offers open to Colombia-based candidates.",
    no_args_is_help=True,
)
seed_app = typer.Typer(help="Manage seeds (config/seeds.yaml).", no_args_is_help=True)
app.add_typer(seed_app, name="seed")

EXIT_FAILURE = 1
EXIT_NOT_IMPLEMENTED = 3  # distinct from typer/click usage errors (2)


class Ats(StrEnum):
    greenhouse = "greenhouse"
    lever = "lever"
    ashby = "ashby"


class OutputFormat(StrEnum):
    table = "table"
    json = "json"


def _not_implemented(command: str, milestone: int) -> NoReturn:
    typer.echo(
        f"`finder {command}` is not implemented yet (planned for milestone {milestone}).", err=True
    )
    raise typer.Exit(code=EXIT_NOT_IMPLEMENTED)


def _fail(message: str) -> NoReturn:
    typer.echo(message, err=True)
    raise typer.Exit(code=EXIT_FAILURE)


@app.callback()
def main() -> None:
    configure_logging(get_settings().log_level)


@app.command("poll-ats")
def poll_ats(
    slug: Annotated[str | None, typer.Option(help="Poll only this board slug.")] = None,
    ats: Annotated[Ats | None, typer.Option(help="ATS of --slug.")] = None,
) -> None:
    """Poll all ATS boards from seeds.yaml, or a single one."""
    if (slug is None) != (ats is None):
        raise typer.BadParameter("--slug and --ats must be given together.")
    settings = get_settings()
    try:
        seeds = load_seeds(settings.config_dir / "seeds.yaml")
    except (ValueError, OSError) as exc:
        _fail(f"Invalid seeds.yaml: {exc}")
    boards: list[tuple[AtsName, BoardSeed]]
    if slug is not None and ats is not None:
        ats_name: AtsName = ats.value
        try:
            board = seeds.find_board(ats_name, slug) or BoardSeed(slug=slug)
        except ValueError as exc:
            raise typer.BadParameter(str(exc), param_hint="--slug") from exc
        boards = [(ats_name, board)]
    else:
        boards = seeds.boards()
    if not boards:
        _fail("No ATS boards in seeds.yaml. Add one with `finder seed add greenhouse:<slug>`.")

    from finder.llm.openai_compat import provider_from_settings  # noqa: PLC0415
    from finder.pipeline import BoardResult, open_fetcher  # noqa: PLC0415  # keep startup light
    from finder.pipeline import poll_ats as run_poll  # noqa: PLC0415

    async def go() -> list[BoardResult]:
        engine = create_engine(settings.database_url)
        try:
            async with open_fetcher(settings) as fetcher:
                report = await run_poll(
                    engine,
                    fetcher,
                    boards,
                    max_concurrency=settings.max_concurrency,
                    params={"slug": slug, "ats": ats.value if ats else None},
                    llm_factory=lambda record: provider_from_settings(settings, record),
                )
        finally:
            await engine.dispose()
        return report.boards

    rows = _run_db(go())
    typer.echo(
        _table(
            ["board", "found", "new", "updated", "eligible", "unknown", "error"],
            [
                [
                    f"{b.ats}:{b.slug}",
                    str(b.found),
                    str(b.new),
                    str(b.updated),
                    str(b.eligible),
                    str(b.unknown),
                    b.error or "",
                ]
                for b in rows
            ],
        )
    )
    if any(b.error for b in rows):
        raise typer.Exit(code=EXIT_FAILURE)


@app.command()
def crawl(
    domain: Annotated[str | None, typer.Option(help="Crawl only this domain.")] = None,
    max_pages: Annotated[int | None, typer.Option(min=1, help="Pages per domain cap.")] = None,
    max_depth: Annotated[int | None, typer.Option(min=0, help="Link depth cap.")] = None,
) -> None:
    """Crawl seeded company career pages and job boards."""
    _not_implemented("crawl", 4)


@seed_app.command("add")
def seed_add(
    target: Annotated[
        str,
        typer.Argument(
            help="A domain, ats:slug (e.g. greenhouse:acme) or an ATS board URL "
            "(e.g. https://jobs.lever.co/acme)."
        ),
    ],
) -> None:
    """Add a domain or ATS board to seeds.yaml."""
    settings = get_settings()
    fingerprinted = fingerprint_url(target) if "/" in target or "." in target else None
    if fingerprinted is not None:
        target = f"{fingerprinted[0]}:{fingerprinted[1]}"
    elif Blocklist.load(settings.config_dir / "blocklist.txt").is_blocked(target):
        _fail(f"{target} is on config/blocklist.txt; not adding it.")
    try:
        label, added = add_seed(settings.config_dir / "seeds.yaml", target)
    except (SeedError, ValueError) as exc:
        raise typer.BadParameter(str(exc), param_hint="TARGET") from exc
    typer.echo(f"Added {label}." if added else f"{label} is already seeded.")


_SINCE = re.compile(r"^(\d+)([hdw])$")


def parse_since(value: str) -> timedelta:
    m = _SINCE.match(value.strip().lower())
    if not m:
        raise typer.BadParameter(
            "use a number plus h, d or w, e.g. 12h, 7d, 2w.", param_hint="--since"
        )
    amount, unit = int(m.group(1)), m.group(2)
    return {
        "h": timedelta(hours=amount),
        "d": timedelta(days=amount),
        "w": timedelta(weeks=amount),
    }[unit]


@app.command()
def show(
    eligible_only: Annotated[
        bool, typer.Option("--eligible-only/--all", help="Only eligible offers.")
    ] = True,
    since: Annotated[str | None, typer.Option(help="Age window, e.g. 7d, 12h.")] = None,
    output_format: Annotated[
        OutputFormat, typer.Option("--format", help="Output format.")
    ] = OutputFormat.table,
    limit: Annotated[int, typer.Option(min=1, help="Maximum offers to list.")] = 100,
) -> None:
    """List stored open offers (default: eligible only)."""
    cutoff = datetime.now(UTC) - parse_since(since) if since else None
    settings = get_settings()

    from finder.store import query_offers  # noqa: PLC0415

    async def go() -> list[Offer]:
        engine = create_engine(settings.database_url)
        try:
            async with session_scope(engine) as session:
                return await query_offers(
                    session, eligible_only=eligible_only, since=cutoff, limit=limit
                )
        finally:
            await engine.dispose()

    offers = _run_db(go())
    if output_format is OutputFormat.json:
        typer.echo(json.dumps([o.model_dump(mode="json") for o in offers], indent=2))
        return
    if not offers:
        hint = " (--all includes unknown and ineligible ones)" if eligible_only else ""
        typer.echo(f"No offers.{hint}")
        return
    typer.echo(
        _table(
            ["id", "company", "title", "remote", "location", "eligibility", "posted"],
            [
                [
                    o.id,
                    _clip(o.company, 20),
                    _clip(o.title, 45),
                    o.remote_type,
                    _clip(o.location_raw or "", 28),
                    o.eligibility.verdict,
                    o.date_posted.date().isoformat() if o.date_posted else "",
                ]
                for o in offers
            ],
        )
    )


@app.command()
def stats() -> None:
    """Yield per source, LLM usage/cost, blocked domains."""
    _not_implemented("stats", 6)


@app.command()
def explain(offer_id: Annotated[str, typer.Argument(help="Offer id.")]) -> None:
    """Show eligibility evidence and extraction method for one offer."""
    _not_implemented("explain", 6)


# --- helpers ------------------------------------------------------------------------------


def _run_db[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run a DB-using coroutine, turning connection failures into a readable error."""
    from sqlalchemy.exc import OperationalError  # noqa: PLC0415

    try:
        return aio.run(coro)
    except OperationalError as exc:
        _fail(f"Database unavailable ({exc.orig or exc}). Is Postgres running and migrated?")


def _clip(value: str, width: int) -> str:
    return value if len(value) <= width else value[: width - 1] + "…"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [
        max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(headers)
    ]
    lines = ["  ".join(h.ljust(w) for h, w in zip(headers, widths, strict=True))]
    lines.append("  ".join("-" * w for w in widths))
    lines += ["  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)) for r in rows]
    return "\n".join(line.rstrip() for line in lines)
