"""Typer CLI (CLAUDE.md §8). Milestone 1: command surface only; each command is a stub."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, NoReturn

import typer

from finder.config import get_settings
from finder.log import configure_logging

app = typer.Typer(
    name="finder",
    help="Discover remote job offers open to Colombia-based candidates.",
    no_args_is_help=True,
)
seed_app = typer.Typer(help="Manage seeds (config/seeds.yaml).", no_args_is_help=True)
app.add_typer(seed_app, name="seed")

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
    _not_implemented("poll-ats", 2)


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
    target: Annotated[str, typer.Argument(help="A domain, or ats:slug (e.g. greenhouse:acme).")],
) -> None:
    """Add a domain or ATS board to seeds.yaml."""
    _not_implemented("seed add", 2)


@app.command()
def show(
    eligible_only: Annotated[
        bool, typer.Option("--eligible-only/--all", help="Only eligible offers.")
    ] = True,
    since: Annotated[str | None, typer.Option(help="Age window, e.g. 7d, 12h.")] = None,
    output_format: Annotated[
        OutputFormat, typer.Option("--format", help="Output format.")
    ] = OutputFormat.table,
) -> None:
    """List stored offers (default: open and eligible)."""
    _not_implemented("show", 2)


@app.command()
def stats() -> None:
    """Yield per source, LLM usage/cost, blocked domains."""
    _not_implemented("stats", 6)


@app.command()
def explain(offer_id: Annotated[str, typer.Argument(help="Offer id.")]) -> None:
    """Show eligibility evidence and extraction method for one offer."""
    _not_implemented("explain", 6)
