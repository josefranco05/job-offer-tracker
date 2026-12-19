"""The ``finder`` command (finder/CLAUDE.md §8). The work is in ``finder.runs`` and friends."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any, NoReturn

import typer

from common.log import configure_logging
from db.engine import create_engine, session_scope
from finder.config import get_settings
from finder.seeds import AtsName, BoardSeed, SeedError, add_seed, validate_domain
from finder.sources.registry import fingerprint_url
from offers.roles import RoleFilter
from schemas.offer import Offer
from web.fetch.blocklist import Blocklist

if TYPE_CHECKING:
    from finder.config import FinderSettings
    from finder.feeds.config import FeedName
    from finder.pipeline import BoardResult, DiscoveryReport
    from finder.runs import Config, Context
    from finder.stats import Explanation, Stats

app = typer.Typer(
    name="finder",
    help="Discover remote job offers open to Colombia-based candidates.",
    no_args_is_help=True,
)
seed_app = typer.Typer(help="Manage seeds (config/seeds.yaml).", no_args_is_help=True)
app.add_typer(seed_app, name="seed")

EXIT_FAILURE = 1


class Ats(StrEnum):
    greenhouse = "greenhouse"
    lever = "lever"
    ashby = "ashby"


class Feed(StrEnum):
    himalayas = "himalayas"
    getonbrd = "getonbrd"
    weworkremotely = "weworkremotely"
    jobicy = "jobicy"
    remoteok = "remoteok"
    hackernews = "hackernews"


class OutputFormat(StrEnum):
    table = "table"
    json = "json"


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
    """Poll the ATS boards from seeds.yaml plus the discovered ones that are due, or one board."""
    if (slug is None) != (ats is None):
        raise typer.BadParameter("--slug and --ats must be given together.")
    settings = get_settings()
    config = _load_config(settings)
    from finder.runs import due_ats_boards  # noqa: PLC0415  # keep startup light
    from finder.runs import poll_ats as run_poll  # noqa: PLC0415

    single: tuple[AtsName, BoardSeed] | None = None
    if slug is not None and ats is not None:
        ats_name: AtsName = ats.value
        try:
            single = (ats_name, config.seeds.find_board(ats_name, slug) or BoardSeed(slug=slug))
        except ValueError as exc:
            raise typer.BadParameter(str(exc), param_hint="--slug") from exc

    async def go(run: Context) -> list[BoardResult] | None:
        if single:
            return await run_poll(run, [single], [])
        discovered = await due_ats_boards(run)
        if not config.seeds.boards() and not discovered:
            return None
        return await run_poll(run, config.seeds.boards(), discovered)

    results = _run(settings, config, go)
    if results is None:
        _fail(
            "No ATS boards are due. Find some with `finder discover-boards`, or add one with "
            "`finder seed add greenhouse:<slug>`."
        )
    _print_poll(results)


@app.command("discover-boards")
def discover_boards(
    ats: Annotated[Ats | None, typer.Option(help="Only boards of this ATS.")] = None,
) -> None:
    """Find ATS boards and company sites nobody told us about. `poll-ats` then checks them."""
    settings = get_settings()
    from finder.runs import discover  # noqa: PLC0415

    report = _run(settings, _load_config(settings), lambda run: discover(run, ats=_ats(ats)))
    _print_discovery(report)
    if report.error:
        raise typer.Exit(code=EXIT_FAILURE)


def _ats(value: Ats | None) -> AtsName | None:
    return value.value if value else None


def _print_discovery(report: DiscoveryReport) -> None:
    rows = [[f"boards from {source}", str(n)] for source, n in sorted(report.boards.items())]
    rows.append(["company sites to crawl", str(report.sites)])
    typer.echo(_table(["new", "count"], rows))
    if report.error:
        typer.echo(f"Company directory not loaded: {report.error}", err=True)


@app.command("poll-feeds")
def poll_feeds(
    feed: Annotated[Feed | None, typer.Option(help="Poll only this feed.")] = None,
) -> None:
    """Poll the remote-job feeds in feeds.yaml. They cover many companies; no seeds needed."""
    settings = get_settings()
    config = _load_config(settings)
    names: list[FeedName] = [feed.value] if feed else config.feeds.enabled()
    if not names:
        _fail("Every feed is disabled in feeds.yaml.")
    from finder.runs import poll_feeds as run_poll  # noqa: PLC0415

    _print_poll(_run(settings, config, lambda run: run_poll(run, names)))


def _print_poll(results: list[BoardResult]) -> None:
    """Result table; exit code 1 if any source failed."""
    missing = sum(b.missing for b in results)
    quiet = [b for b in results if not b.missing and not b.error and not b.found]
    shown = [b for b in results if b.found or b.error] or quiet
    typer.echo(
        _table(
            [
                "source",
                "found",
                "new",
                "updated",
                "eligible",
                "unknown",
                "off-role",
                "closed",
                "error",
            ],
            [
                [
                    f"{b.ats}:{b.slug}",
                    *map(
                        str,
                        (b.found, b.new, b.updated, b.eligible, b.unknown, b.off_role, b.closed),
                    ),
                    b.error or "",
                ]
                for b in shown
            ],
        )
    )
    if shown is not quiet and quiet:
        typer.echo(f"{len(quiet)} more without target-role offers.")
    if missing:
        typer.echo(f"{missing} guessed boards don't exist.")
    if any(b.error for b in results):
        raise typer.Exit(code=EXIT_FAILURE)


@app.command()
def crawl(
    domain: Annotated[str | None, typer.Option(help="Crawl only this domain.")] = None,
    max_pages: Annotated[int | None, typer.Option(min=1, help="Pages per domain cap.")] = None,
    max_depth: Annotated[int | None, typer.Option(min=0, help="Link depth cap.")] = None,
) -> None:
    """Crawl company career pages: seeded domains and the ones found by `discover-boards`."""
    settings = get_settings()
    config = _load_config(settings)
    if domain is not None:
        try:
            domain = validate_domain(domain)
        except SeedError as exc:
            raise typer.BadParameter(str(exc), param_hint="--domain") from exc
        if config.blocklist.is_blocked(domain):
            _fail(f"{domain} is on config/blocklist.txt; not crawling it.")
    from finder import runs  # noqa: PLC0415

    async def go(run: Context) -> list[BoardResult] | None:
        sites = await runs.due_sites(run, domain=domain, max_pages=max_pages, max_depth=max_depth)
        return await runs.crawl(run, sites) if sites else None

    results = _run(settings, config, go)
    if results is None:
        _fail(
            f"{domain} is marked as blocked; see `finder stats`."
            if domain
            else "No sites are due. Find some with `finder discover-boards`, or add one with "
            "`finder seed add example.com`."
        )
    _print_crawl(results)


def _print_crawl(results: list[BoardResult]) -> None:
    typer.echo(
        _table(
            ["site", "pages", "found", "new", "eligible", "unknown", "closed", "note", "error"],
            [
                [
                    b.slug,
                    *map(str, (b.pages, b.found, b.new, b.eligible, b.unknown, b.closed)),
                    b.note or "",
                    b.error or "",
                ]
                for b in results
            ],
        )
    )
    if any(b.error for b in results):
        raise typer.Exit(code=EXIT_FAILURE)


@app.command("run")
def run_all() -> None:
    """Everything that is due: feeds, board discovery, crawl, ATS boards, closing old offers."""
    settings = get_settings()
    config = _load_config(settings)
    from finder import runs  # noqa: PLC0415

    def progress(stage: runs.StageResult) -> None:
        typer.echo(f"{stage.name}: {stage.summary}")

    stages = _run(settings, config, lambda run: runs.run_everything(run, progress))
    typer.echo("See the offers with `finder show`.")
    if any(stage.failed for stage in stages):
        raise typer.Exit(code=EXIT_FAILURE)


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
    elif Blocklist.load(settings.fetch.blocklist_path).is_blocked(target):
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
    any_role: Annotated[
        bool, typer.Option("--any-role", help="Include titles outside config/roles.yaml.")
    ] = False,
) -> None:
    """List stored open offers (default: eligible only, target roles only)."""
    cutoff = datetime.now(UTC) - parse_since(since) if since else None
    settings = get_settings()
    try:
        roles = RoleFilter.load(settings.config_dir / "roles.yaml")
    except (ValueError, OSError) as exc:
        _fail(f"Invalid roles.yaml: {exc}")

    from offers.queries import query_offers  # noqa: PLC0415

    async def go() -> list[Offer]:
        engine = create_engine(settings.database.url)
        try:
            async with session_scope(engine) as session:
                return await query_offers(
                    session,
                    eligible_only=eligible_only,
                    since=cutoff,
                    title_filter=None if any_role else roles.matches,
                    limit=limit,
                )
        finally:
            await engine.dispose()

    offers = _run_db(go())
    if output_format is OutputFormat.json:
        typer.echo(json.dumps([o.model_dump(mode="json") for o in offers], indent=2))
        return
    if not offers:
        hints = ["--all includes unknown and ineligible ones"] if eligible_only else []
        hints += [] if any_role else ["--any-role includes titles outside config/roles.yaml"]
        typer.echo("No offers." + (f" ({'; '.join(hints)})" if hints else ""))
        return
    typer.echo(
        _table(
            [
                "id",
                "company",
                "title",
                "remote",
                "location",
                "eligibility",
                "posted",
                "source",
                "url",
            ],
            [
                [
                    o.id,
                    _clip(o.company, 20),
                    _clip(o.title, 45),
                    o.remote_type,
                    _clip(o.location_raw or "", 28),
                    o.eligibility.verdict,
                    o.date_posted.date().isoformat() if o.date_posted else "",
                    o.feed or o.ats or "",
                    o.source_url,  # feeds ask for a link back to their page
                ]
                for o in offers
            ],
        )
    )


@app.command()
def stats() -> None:
    """Yield per source, LLM usage and cost, blocked domains, recent runs."""
    settings = get_settings()
    config = _load_config(settings)
    from finder.stats import collect_stats  # noqa: PLC0415

    async def go() -> Stats:
        engine = create_engine(settings.database.url)
        try:
            async with session_scope(engine) as session:
                return await collect_stats(session, is_target=config.roles.matches)
        finally:
            await engine.dispose()

    _print_stats(_run_db(go()))


def _print_stats(s: Stats) -> None:
    def section(title: str, headers: list[str], rows: list[list[str]]) -> None:
        typer.echo(f"\n{title}\n" + (_table(headers, rows) if rows else "none"))

    typer.echo("Counts are for titles in config/roles.yaml.")
    section(
        "Offers by source",
        ["source", "open", "eligible", "rate", "unknown", "closed", "last eligible"],
        [
            [
                y.source,
                str(y.open),
                str(y.eligible),
                f"{y.rate:.0%}",
                str(y.unknown),
                str(y.closed),
                _day(y.last_eligible),
            ]
            for y in s.sources
        ],
    )
    section(
        "Companies with most eligible offers",
        ["company", "eligible"],
        [[_clip(name, 40), str(n)] for name, n in s.companies],
    )
    section(
        "ATS boards",
        ["found through", "status", "boards", "eligible offers"],
        [[source, status, str(n), str(eligible)] for source, status, n, eligible in s.boards],
    )
    section("Company sites", ["state", "sites"], [[state, str(n)] for state, n in s.sites])
    section(
        "LLM usage",
        ["purpose", "calls", "failed", "prompt tokens", "cached", "output tokens", "est. cost"],
        [
            [
                u.purpose,
                str(u.calls),
                str(u.failed),
                str(u.prompt_tokens),
                f"{u.cache_hit_tokens / u.prompt_tokens:.0%}" if u.prompt_tokens else "",
                str(u.completion_tokens),
                f"${u.cost_usd:.4f}",
            ]
            for u in s.llm
        ],
    )
    section(
        "Blocked domains",
        ["domain", "reason", "since"],
        [[domain, reason, _day(at)] for domain, reason, at in s.blocked],
    )
    section(
        "Recent runs",
        ["id", "kind", "status", "started", "requests", "found", "new", "eligible", "closed"],
        [
            [
                str(r.id),
                r.kind,
                r.status,
                f"{r.started_at:%Y-%m-%d %H:%M}",
                *map(
                    str,
                    (
                        r.pages_fetched,
                        r.offers_found,
                        r.offers_new,
                        r.offers_eligible,
                        r.offers_closed,
                    ),
                ),
            ]
            for r in s.runs
        ],
    )


@app.command()
def explain(offer_id: Annotated[str, typer.Argument(help="Offer id, as shown by `show`.")]) -> None:
    """Show why an offer got its eligibility verdict and how it was extracted."""
    settings = get_settings()
    from finder.stats import explain_offer  # noqa: PLC0415

    async def go() -> Explanation | None:
        engine = create_engine(settings.database.url)
        try:
            async with session_scope(engine) as session:
                return await explain_offer(session, offer_id)
        finally:
            await engine.dispose()

    found = _run_db(go())
    if found is None:
        _fail(f"No offer with id {offer_id}.")
    _print_explanation(found)


def _print_explanation(found: Explanation) -> None:
    o, e = found.offer, found.offer.eligibility
    closed = f" on {_day(found.closed_at)}" if found.closed_at else ""
    missing = f", missing from its last {found.missing_runs} listing(s)" * bool(found.missing_runs)
    fields = [
        ("offer", f"{o.title} at {o.company}"),
        ("page", o.source_url),
        ("apply", o.apply_url or ""),
        ("status", f"{o.status}{closed}{missing}"),
        ("seen", f"{_day(o.first_seen)} to {_day(o.last_seen)}, posted {_day(o.date_posted)}"),
        ("source", o.feed or found.source_key or o.ats or o.source_type),
        ("extraction", o.extraction_method),
        ("", ""),
        ("verdict", f"{e.verdict} (confidence {e.confidence:.2f})"),
        ("decided by", _METHODS[e.method]),
        ("evidence", e.evidence or "none"),
        ("regions", ", ".join(e.regions)),
        ("location", o.location_raw or "not given"),
        ("workplace", o.remote_type),
    ]
    if found.company_memory and found.company_memory[0] != "unknown":
        status, evidence = found.company_memory
        fields.append(("company", f"Colombia: {status} ({evidence or 'no evidence kept'})"))
    for call in found.llm_calls:
        outcome = "ok" if call.success else f"failed: {call.error}"
        fields.append(("llm call", f"{_day(call.created_at)} {call.purpose}, {outcome}"))
    for name, value in fields:
        typer.echo(f"{name:<11} {value}".rstrip())


_METHODS = {
    "structured": "the location field of the feed or page",
    "ats": "the location field of the ATS",
    "rules": "rules on the title and description, or company memory",
    "llm": "the LLM",
}


# --- helpers ------------------------------------------------------------------------------


def _load_config(settings: FinderSettings) -> Config:
    from finder.runs import load_config  # noqa: PLC0415

    try:
        return load_config(settings.config_dir)
    except (ValueError, OSError) as exc:
        _fail(str(exc))


def _run[T](settings: FinderSettings, config: Config, work: Callable[[Context], Awaitable[T]]) -> T:
    """Run ``work`` with a database, a fetcher and an LLM budget."""
    from finder.runs import open_context  # noqa: PLC0415

    async def go() -> T:
        async with open_context(settings, config) as run:
            return await work(run)

    return _run_db(go())


# PostgreSQL's undefined_table and undefined_column: the code is newer than the database schema.
_SCHEMA_BEHIND = frozenset({"42P01", "42703"})


def _run_db[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run a DB-using coroutine, turning connection failures into a readable error."""
    from sqlalchemy.exc import OperationalError, ProgrammingError  # noqa: PLC0415

    try:
        return asyncio.run(coro)
    except OperationalError as exc:  # any failure to connect (db.engine.create_engine)
        cause = exc.driver_exception
        _fail(
            f"Database unavailable ({str(cause) or type(cause).__name__}). "
            "Is Postgres running and migrated?"
        )
    except ProgrammingError as exc:
        if getattr(exc.driver_exception, "sqlstate", None) not in _SCHEMA_BEHIND:
            raise
        _fail("The database schema is out of date. Run `uv run alembic upgrade head`.")


def _day(value: datetime | None) -> str:
    return value.date().isoformat() if value else ""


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
