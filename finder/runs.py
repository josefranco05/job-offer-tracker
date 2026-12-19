"""What a command needs to run (config files, database, fetcher, LLM budget), and one function per
stage. The CLI commands and ``finder run`` both go through here.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from db.engine import create_engine, session_scope
from db.models import Domain
from finder import pipeline
from finder.config import FinderSettings
from finder.crawl.crawler import SiteJob, crawl_sites
from finder.feeds.config import FeedName, FeedsConfig, load_feeds
from finder.freshness import refresh as refresh_offers
from finder.pipeline import BoardResult, DiscoveryReport
from finder.seeds import ATS_NAMES, AtsName, BoardSeed, Seeds, load_seeds
from finder.sources.boards import due_boards
from llm.base import Budget, CallRecorder, LLMProvider
from llm.openai_compat import provider_from_settings
from offers.roles import RoleFilter
from web.fetch.blocklist import Blocklist
from web.fetch.browser import BrowserRenderer
from web.fetch.domains import DomainOptions, load_domain_options
from web.fetch.factory import open_fetcher
from web.fetch.fetcher import Fetcher

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Config:
    """The owner's files under ``config/``."""

    seeds: Seeds
    feeds: FeedsConfig
    roles: RoleFilter
    domains: dict[str, DomainOptions]
    blocklist: Blocklist


def load_config(config_dir: Path) -> Config:
    """Raises ``ValueError`` naming the file that is wrong."""

    def load[T](name: str, loader: Callable[[Path], T]) -> T:
        try:
            return loader(config_dir / name)
        except Exception as exc:  # YAML, validation and file errors alike
            raise ValueError(f"Invalid {name}: {exc}") from exc

    return Config(
        seeds=load("seeds.yaml", load_seeds),
        feeds=load("feeds.yaml", load_feeds),
        roles=load("roles.yaml", RoleFilter.load),
        domains=load("domains.yaml", load_domain_options),
        blocklist=load("blocklist.txt", Blocklist.load),
    )


@dataclass
class Context:
    settings: FinderSettings
    config: Config
    engine: AsyncEngine
    fetcher: Fetcher
    budget: Budget  # shared by every stage of the run
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))

    def llm(self, record: CallRecorder) -> LLMProvider | None:
        return provider_from_settings(
            self.settings.llm, record, self.budget, max_concurrency=self.settings.max_concurrency
        )


@asynccontextmanager
async def open_context(settings: FinderSettings, config: Config) -> AsyncIterator[Context]:
    engine = create_engine(settings.database.url)
    try:
        async with open_fetcher(
            settings.fetch, engine=engine, max_connections=settings.max_concurrency
        ) as fetcher:
            yield Context(
                settings=settings,
                config=config,
                engine=engine,
                fetcher=fetcher,
                budget=Budget(settings.llm.max_calls_per_run),
            )
    finally:
        await engine.dispose()


async def poll_feeds(run: Context, names: Sequence[FeedName]) -> list[BoardResult]:
    report = await pipeline.poll_feeds(
        run.engine,
        run.fetcher,
        names,
        run.config.feeds,
        roles=run.config.roles,
        max_concurrency=run.settings.max_concurrency,
        clock=run.clock,
        params={"feeds": list(names)},
        llm_factory=run.llm,
    )
    return report.boards


async def discover(run: Context, *, ats: AtsName | None = None) -> DiscoveryReport:
    return await pipeline.discover_boards(run.engine, run.fetcher, ats=ats, clock=run.clock)


async def due_ats_boards(run: Context) -> list[tuple[AtsName, BoardSeed]]:
    """Discovered boards to poll now, leaving out the seeded ones (always polled)."""
    async with session_scope(run.engine) as session:
        boards = await due_boards(session, now=run.clock(), limit=run.settings.max_boards_per_run)
    due: list[tuple[AtsName, BoardSeed]] = []
    for board in boards:
        ats = next((a for a in ATS_NAMES if a == board.ats), None)
        if ats is None or run.config.seeds.find_board(ats, board.slug):
            continue
        # Greenhouse says whose board it is, which beats the name a guess came from.
        company = None if ats == "greenhouse" else board.company
        due.append((ats, BoardSeed(slug=board.slug, company=company)))
    return due


async def poll_ats(
    run: Context,
    boards: Sequence[tuple[AtsName, BoardSeed]],
    discovered: Sequence[tuple[AtsName, BoardSeed]],
) -> list[BoardResult]:
    report = await pipeline.poll_ats(
        run.engine,
        run.fetcher,
        list(boards),
        max_concurrency=run.settings.max_concurrency,
        clock=run.clock,
        params={"boards": len(boards), "discovered": len(discovered)},
        llm_factory=run.llm,
        roles=run.config.roles,
        discovered=discovered,
    )
    return report.boards


async def due_sites(
    run: Context,
    *,
    domain: str | None = None,
    max_pages: int | None = None,
    max_depth: int | None = None,
) -> list[SiteJob]:
    """Sites to crawl now: favorites first, then the directory's by yield. ``domain`` crawls just
    that one, due or not."""
    settings, now = run.settings, run.clock()
    favorites = run.config.seeds.domains
    async with session_scope(run.engine) as session:
        for name in favorites:
            site = await session.get(Domain, name)
            if site is None:
                session.add(Domain(domain=name, source="seed"))
            else:
                site.source = "seed"
        await session.flush()
        blocked = set(
            await session.scalars(select(Domain.domain).where(Domain.status == "blocked"))
        )
        query = select(Domain)
        if domain is not None:
            query = query.where(Domain.domain == domain)
        else:
            query = (
                query.where(
                    Domain.source.is_not(None),
                    or_(Domain.next_crawl_at.is_(None), Domain.next_crawl_at <= now),
                )
                .order_by(
                    (Domain.source == "seed").desc(),
                    Domain.eligible_count.desc(),
                    # Sites that never had anything wait until the others are done (§7.8).
                    Domain.runs_without_eligible >= settings.deprioritize_after_runs,
                    # A known careers page is where an ATS shows up soonest.
                    Domain.careers_url.is_(None),
                    func.coalesce(Domain.last_crawled_at, Domain.created_at),
                    Domain.domain,
                )
                .limit(settings.max_sites_per_run + len(blocked) + len(favorites))
            )
        sites = list(await session.scalars(query))
    if domain is not None and not sites:
        sites = [Domain(domain=domain, js_required=False)]
    jobs: list[SiteJob] = []
    for site in sites:
        host = site.domain
        if run.config.blocklist.is_blocked(host) or {host, f"www.{host}"} & blocked:
            log.info("skip", extra={"reason": "domain_blocked", "site": host})
            continue
        favorite = host in favorites or domain is not None
        options = run.config.domains.get(host, DomainOptions())
        default_pages = settings.max_pages_per_domain
        if not favorite:
            default_pages = min(settings.directory_max_pages, default_pages)
        depth = max_depth if max_depth is not None else options.max_depth
        jobs.append(
            SiteJob(
                domain=host,
                max_pages=max_pages or options.max_pages or default_pages,
                max_depth=settings.max_depth if depth is None else depth,
                favorite=favorite,
                company=site.company,
                careers_url=site.careers_url,
                js_required=bool(site.js_required)
                if options.js_required is None
                else options.js_required,
                recrawl=domain is not None,
            )
        )
    return jobs[: settings.max_sites_per_run + len(favorites)]


async def crawl(run: Context, sites: Sequence[SiteJob]) -> list[BoardResult]:
    async def go(renderer: BrowserRenderer | None) -> list[BoardResult]:
        report = await crawl_sites(
            run.engine,
            run.fetcher,
            sites,
            roles=run.config.roles,
            blocklist=run.config.blocklist,
            renderer=renderer,
            max_concurrency=run.settings.max_concurrency,
            clock=run.clock,
            params={"sites": len(sites)},
            llm_factory=run.llm,
        )
        return report.boards

    if not run.settings.browser:
        return await go(None)
    async with BrowserRenderer(
        run.fetcher, user_agent=run.settings.fetch.effective_user_agent
    ) as renderer:
        return await go(renderer)


async def refresh(run: Context) -> list[BoardResult]:
    """Close offers that are gone or that nothing has confirmed for a long time."""
    report = await refresh_offers(
        run.engine,
        run.fetcher,
        max_concurrency=run.settings.max_concurrency,
        clock=run.clock,
    )
    return report.boards


# --- finder run ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StageResult:
    name: str
    summary: str
    failed: bool = False


def _summary(results: Sequence[BoardResult]) -> str:
    totals = {
        "offers": sum(b.found for b in results),
        "new": sum(b.new for b in results),
        "eligible": sum(b.eligible for b in results),
        "closed": sum(b.closed for b in results),
    }
    text = ", ".join(f"{n} {name}" for name, n in totals.items())
    failed = [f"{b.ats}:{b.slug}" for b in results if b.error]
    return text + (f"; failed: {', '.join(failed[:5])}" if failed else "")


async def run_everything(
    run: Context, progress: Callable[[StageResult], None] = lambda _: None
) -> list[StageResult]:
    """Every stage once, taking only what is due. The crawl comes before ``poll-ats``, so a board
    found on a career page is polled right away. One stage failing doesn't stop the next."""

    async def feeds() -> str:
        return _summary(await poll_feeds(run, run.config.feeds.enabled()))

    async def boards() -> str:
        report = await discover(run)
        found = f"{sum(report.boards.values())} new boards, {report.sites} new sites"
        return found + (f"; {report.error}" if report.error else "")

    async def sites() -> str:
        results = await crawl(run, await due_sites(run))
        with_ats = sum((b.note or "").startswith("uses ") for b in results)
        return f"{len(results)} sites, {with_ats} using a supported ATS, {_summary(results)}"

    async def ats() -> str:
        results = await poll_ats(run, run.config.seeds.boards(), await due_ats_boards(run))
        return f"{sum(not b.missing for b in results)} boards, {_summary(results)}"

    async def freshness() -> str:
        return f"{sum(b.closed for b in await refresh(run))} closed"

    stages: list[StageResult] = []
    for name, stage in {
        "feeds": feeds,
        "discovery": boards,
        "crawl": sites,
        "ats": ats,
        "freshness": freshness,
    }.items():
        try:
            result = StageResult(name, await stage())
        except DBAPIError:
            raise  # nothing else can work without the database
        except Exception as exc:
            log.exception("stage failed", extra={"stage": name})
            result = StageResult(name, f"failed: {type(exc).__name__}: {exc}", failed=True)
        stages.append(result)
        progress(result)
    return stages
