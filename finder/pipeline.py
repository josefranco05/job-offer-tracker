"""Stage orchestration (CLAUDE.md §7).

``poll_ats`` and ``poll_feeds`` = adapter → normalize (inside the adapter) → eligibility → dedupe →
store. Feeds also drop titles outside the target roles before classifying.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from db.engine import session_scope
from db.models import CrawlRun
from finder.config import FinderSettings
from finder.crawl.blocklist import Blocklist
from finder.crawl.domains import load_domain_options, rate_overrides
from finder.crawl.fetcher import Fetcher
from finder.crawl.ratelimit import RateLimiter
from finder.crawl.state import DomainState
from finder.dedupe import dedupe_batch
from finder.eligibility.classifier import CompanyMemory, classify_offers
from finder.feeds import make_feed
from finder.feeds.config import FeedName, FeedsConfig
from finder.roles import RoleFilter
from finder.seeds import AtsName, BoardSeed
from finder.sources.base import BoardContext, BoardNotFoundError, SourceError
from finder.sources.boards import (
    add_boards,
    add_sites,
    feed_companies,
    leads_from_companies,
    leads_from_offers,
    record_poll,
)
from finder.sources.directory import DirectoryCompany, fetch_directory
from finder.sources.registry import make_adapter
from finder.store import (
    UpsertResult,
    ensure_company,
    load_company_memory,
    load_llm_verdicts,
    mark_missing,
    record_llm_call,
    record_yield,
    remember_company,
    upsert_offers,
)
from llm.base import CallRecord, CallRecorder, LLMProvider
from schemas.offer import Offer

log = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 30.0
DIRECTORY_TTL = timedelta(days=7)

LLM_RUNS = frozenset({"poll_ats", "poll_feeds", "crawl"})

# Builds the run's LLM provider around a call recorder; None when no LLM is configured.
LLMFactory = Callable[[CallRecorder], LLMProvider | None]


@dataclass
class BoardResult:
    ats: str  # "feed" for job feeds
    slug: str  # board slug or feed name
    found: int = 0
    new: int = 0
    updated: int = 0
    eligible: int = 0
    unknown: int = 0
    off_role: int = 0  # dropped by the role filter
    closed: int = 0
    pages: int = 0  # crawled sites only
    note: str | None = None  # crawled sites only, e.g. "uses lever:acme"
    missing: bool = False  # a guessed board that doesn't exist: expected, not an error
    error: str | None = None


@dataclass
class PollReport:
    run_id: int | None
    boards: list[BoardResult] = field(default_factory=list)

    @property
    def failed(self) -> list[BoardResult]:
        return [b for b in self.boards if b.error]


@dataclass
class DiscoveryReport:
    boards: dict[str, int] = field(default_factory=dict)  # new boards by source
    sites: int = 0
    error: str | None = None


@asynccontextmanager
async def open_fetcher(
    settings: FinderSettings,
    *,
    engine: AsyncEngine | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[Fetcher]:
    """The one way out to the network. With an ``engine``, robots.txt files and blocked domains are
    remembered between runs."""
    options = load_domain_options(settings.config_dir / "domains.yaml")
    state = DomainState(engine) if engine is not None else None
    limits = httpx.Limits(max_connections=settings.max_concurrency)
    # No cookies: public pages don't need them, and a malformed one would break later requests.
    no_cookies = CookieJar(DefaultCookiePolicy(allowed_domains=[]))
    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT_SECONDS, limits=limits, transport=transport, cookies=no_cookies
    ) as client:
        fetcher = Fetcher(
            client,
            user_agent=settings.effective_user_agent,
            rate_limiter=RateLimiter(
                settings.rate_limit_per_second, overrides=rate_overrides(options)
            ),
            blocklist=Blocklist.load(settings.config_dir / "blocklist.txt"),
            robots_store=state,
            blocked_hosts=await state.blocked_hosts() if state else (),
        )
        try:
            yield fetcher
        finally:
            if state is not None:
                await state.save_outcomes(
                    fetcher.outcomes, fetcher.blocked, block_after=settings.block_after_failed_runs
                )


@dataclass
class Run:
    """What every source polled in one run shares."""

    id: int
    llm: LLMProvider | None
    now: Callable[[], datetime]
    semaphore: asyncio.Semaphore
    report: PollReport
    # `finder run` shares one fetcher and one LLM budget between several runs.
    requests_before: int = 0
    llm_calls_before: int = 0
    results: dict[str, Any] = field(default_factory=dict)  # extra totals, kept in `params`
    # Serializes writes: dedupe lookups must see the rows of sources stored earlier in the run.
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


async def poll_ats(
    engine: AsyncEngine,
    fetcher: Fetcher,
    boards: list[tuple[AtsName, BoardSeed]],
    *,
    max_concurrency: int = 10,
    clock: Callable[[], datetime] | None = None,
    params: dict[str, Any] | None = None,
    llm_factory: LLMFactory | None = None,
    roles: RoleFilter | None = None,
    discovered: Sequence[tuple[AtsName, BoardSeed]] = (),
) -> PollReport:
    """Poll each board, then classify, dedupe and store its offers.

    ``boards`` are the owner's favorites: every posting is stored. ``discovered`` boards are there
    for the target roles only, so other titles are dropped.
    """
    roles = roles or RoleFilter()

    async def one(ats: AtsName, board: BoardSeed, favorite: bool, run: Run) -> BoardResult:
        context = BoardContext(slug=board.slug, company=board.company, company_domain=board.domain)

        async def process(offers: list[Offer], result: BoardResult) -> list[Offer]:
            listed = {o.canonical_url for o in offers}
            if not favorite:
                kept = [o for o in offers if roles.matches(o.title)]
                result.off_role = len(offers) - len(kept)
                offers = kept
            offers, memory = await _classify_board(
                engine, ats=ats, board=board, offers=offers, llm=run.llm
            )
            offers = dedupe_batch(offers)
            async with run.write_lock:
                stored, result.closed = await _store_board(
                    engine,
                    ats=ats,
                    board=board,
                    offers=offers,
                    listed=listed,
                    memory=memory,
                    roles=roles,
                    run_id=run.id,
                    now=run.now(),
                )
            result.new, result.updated = stored.new, stored.updated
            return offers

        async def fetch() -> list[Offer]:
            try:
                return await adapter.fetch_offers(board.slug, context=context)
            except SourceError as exc:
                missing = isinstance(exc, BoardNotFoundError)
                async with session_scope(engine) as session:
                    await record_poll(
                        session,
                        ats=ats,
                        slug=board.slug,
                        company=None,
                        now=run.now(),
                        missing=missing,
                        failed=not missing,
                    )
                    if missing:  # the board is gone, and its openings with it
                        result.closed = await mark_missing(
                            session,
                            source_key(ats, board.slug),
                            listed_urls=(),
                            run_id=run.id,
                            now=run.now(),
                            at_once=True,
                        )
                if missing and not favorite:
                    result.missing = True
                    return []
                raise

        async def process_found(offers: list[Offer], result: BoardResult) -> list[Offer]:
            return [] if result.missing else await process(offers, result)

        adapter = make_adapter(ats, fetcher, clock=run.now)
        result = BoardResult(ats=ats, slug=board.slug)
        return await _poll_source(run, result, fetch, process_found)

    return await _execute_run(
        engine,
        fetcher,
        [
            *(partial(one, ats, board, True) for ats, board in boards),
            *(partial(one, ats, board, False) for ats, board in discovered),
        ],
        kind="poll_ats",
        max_concurrency=max_concurrency,
        clock=clock,
        params=params,
        llm_factory=llm_factory,
    )


async def poll_feeds(
    engine: AsyncEngine,
    fetcher: Fetcher,
    feeds: Sequence[FeedName],
    config: FeedsConfig,
    *,
    roles: RoleFilter,
    max_concurrency: int = 10,
    clock: Callable[[], datetime] | None = None,
    params: dict[str, Any] | None = None,
    llm_factory: LLMFactory | None = None,
) -> PollReport:
    """Poll each feed, keep the target roles, then classify, dedupe and store them."""

    async def one(name: FeedName, run: Run) -> BoardResult:
        async def process(offers: list[Offer], result: BoardResult) -> list[Offer]:
            # A feed's queries overlap; drop repeats before anything could pay for them twice.
            unique = list({o.canonical_url: o for o in offers}.values())
            kept = [o for o in unique if roles.matches(o.title)]
            result.off_role = len(unique) - len(kept)
            async with session_scope(engine) as session:
                known = await load_llm_verdicts(session, kept)
            # DECISION: no company memory for feeds. Their "company" is often a recruiter or an
            # aggregator, where one role open to Colombia says nothing about the next.
            kept, _ = await classify_offers(kept, llm=run.llm, known=known, learn=False)
            kept = dedupe_batch(kept)
            async with run.write_lock, session_scope(engine) as session:
                stored = await upsert_offers(session, kept, now=run.now(), run_id=run.id)
            result.new, result.updated = stored.new, stored.updated
            return kept

        adapter = make_feed(name, fetcher, config, clock=run.now)
        return await _poll_source(
            run, BoardResult(ats="feed", slug=name), adapter.fetch_offers, process
        )

    return await _execute_run(
        engine,
        fetcher,
        [partial(one, name) for name in feeds],
        kind="poll_feeds",
        max_concurrency=max_concurrency,
        clock=clock,
        params=params,
        llm_factory=llm_factory,
    )


async def discover_boards(
    engine: AsyncEngine,
    fetcher: Fetcher,
    *,
    ats: AtsName | None = None,
    clock: Callable[[], datetime] | None = None,
) -> DiscoveryReport:
    """Find new ATS boards and company sites (§7.0). They're polled / crawled by later runs."""
    report = DiscoveryReport()
    params = {"ats": ats} if ats else {}
    async with open_run(engine, fetcher, kind="discover", clock=clock, params=params) as run:
        now = run.now()
        async with session_scope(engine) as session:
            leads = await leads_from_offers(session)
            leads += leads_from_companies(await feed_companies(session), "feed_company")
            directory_due = not await _directory_loaded_since(session, now - DIRECTORY_TTL)
        companies: list[DirectoryCompany] = []
        if directory_due:
            try:
                companies = await fetch_directory(fetcher)
            except SourceError as exc:
                log.warning("directory failed", extra={"reason": exc.reason, "status": exc.status})
                report.error = str(exc)
        leads += leads_from_companies([(c.name, c.domain) for c in companies], "directory")
        async with session_scope(engine) as session:
            report.boards = dict(
                await add_boards(session, (b for b in leads if ats in (None, b.ats)), now=now)
            )
            report.sites = await add_sites(session, companies, now=now)
        run.results = {"boards": report.boards, "sites": report.sites}
        if companies and ats is None:
            run.results["directory"] = True
    return report


async def _directory_loaded_since(session: AsyncSession, cutoff: datetime) -> bool:
    loaded = await session.scalar(
        select(CrawlRun.id)
        .where(
            CrawlRun.kind == "discover",
            CrawlRun.started_at >= cutoff,
            CrawlRun.params["directory"].as_boolean(),
        )
        .limit(1)
    )
    return loaded is not None


async def _poll_source(
    run: Run,
    result: BoardResult,
    fetch: Callable[[], Awaitable[list[Offer]]],
    process: Callable[[list[Offer], BoardResult], Awaitable[list[Offer]]],
) -> BoardResult:
    """Fetch and process one board or feed, turning failures into ``result.error``."""
    source = {"ats": result.ats, "slug": result.slug}
    try:
        async with run.semaphore:
            fetched = await fetch()
    except SourceError as exc:
        result.error = exc.reason + (f" (HTTP {exc.status})" if exc.status else "")
        log.warning("board failed", extra={**source, "reason": exc.reason, "status": exc.status})
        return result
    try:
        offers = await process(fetched, result)
    except Exception as exc:
        log.exception("store failed", extra=source)
        result.error = f"store_failed: {type(exc).__name__}"
        return result
    verdicts = Counter(o.eligibility.verdict for o in offers)
    result.found = len(offers)
    result.eligible, result.unknown = verdicts["eligible"], verdicts["unknown"]
    if result.missing:
        log.info("skip", extra={**source, "reason": "board_not_found"})
        return result
    log.info(
        "board polled",
        extra={
            **source,
            "found": result.found,
            "new": result.new,
            "updated": result.updated,
            "eligible": result.eligible,
            "unknown": result.unknown,
            "off_role": result.off_role,
            "closed": result.closed,
        },
    )
    return result


async def _execute_run(
    engine: AsyncEngine,
    fetcher: Fetcher,
    jobs: Sequence[Callable[[Run], Awaitable[BoardResult]]],
    *,
    kind: str,
    max_concurrency: int,
    clock: Callable[[], datetime] | None,
    params: dict[str, Any] | None,
    llm_factory: LLMFactory | None,
) -> PollReport:
    """Run ``jobs`` concurrently inside one ``crawl_runs`` record.

    The fetcher's per-host rate limit still applies. Each job stores its offers in its own
    transaction, so one bad source never loses another's results.
    """
    async with open_run(
        engine,
        fetcher,
        kind=kind,
        max_concurrency=max_concurrency,
        clock=clock,
        params=params,
        llm_factory=llm_factory,
    ) as run:
        run.report.boards = list(await asyncio.gather(*(job(run) for job in jobs)))
    return run.report


@asynccontextmanager
async def open_run(
    engine: AsyncEngine,
    fetcher: Fetcher,
    *,
    kind: str,
    max_concurrency: int = 10,
    clock: Callable[[], datetime] | None = None,
    params: dict[str, Any] | None = None,
    llm_factory: LLMFactory | None = None,
) -> AsyncIterator[Run]:
    """One ``crawl_runs`` record around the block, finished with the totals of ``run.report``."""
    now_fn = clock or (lambda: datetime.now(UTC))
    async with session_scope(engine) as session:
        row = CrawlRun(kind=kind, params=params or {}, started_at=now_fn())
        session.add(row)
        await session.flush()
        run_id = row.id

    async def record(call: CallRecord) -> None:
        async with session_scope(engine) as session:
            await record_llm_call(session, call, run_id=run_id)

    llm = llm_factory(record) if llm_factory else None
    if llm is None and kind in LLM_RUNS:
        log.info("llm fallback off", extra={"reason": "not_configured"})
    run = Run(
        id=run_id,
        llm=llm,
        now=now_fn,
        semaphore=asyncio.Semaphore(max_concurrency),
        report=PollReport(run_id=run_id),
        requests_before=fetcher.requests_made,
        llm_calls_before=llm.calls_made if llm is not None else 0,
    )
    try:
        yield run
    except BaseException:
        await _finish_run(engine, run, fetcher, status="aborted")
        raise
    finally:
        if llm is not None:
            await llm.aclose()
    boards = run.report.boards
    all_failed = bool(boards) and len(run.report.failed) == len(boards)
    await _finish_run(engine, run, fetcher, status="failed" if all_failed else "completed")


def source_key(ats: str, slug: str) -> str:
    return f"{ats}:{slug.lower()}"


async def _classify_board(
    engine: AsyncEngine,
    *,
    ats: str,
    board: BoardSeed,
    offers: list[Offer],
    llm: LLMProvider | None,
) -> tuple[list[Offer], CompanyMemory]:
    # The session is closed before classifying: LLM calls must not hold a DB connection.
    async with session_scope(engine) as session:
        memory = await load_company_memory(session, ats=ats, slug=board.slug, domain=board.domain)
        known = await load_llm_verdicts(session, offers)
    return await classify_offers(offers, memory=memory, llm=llm, known=known)


async def _store_board(
    engine: AsyncEngine,
    *,
    ats: str,
    board: BoardSeed,
    offers: list[Offer],
    listed: Collection[str],
    memory: CompanyMemory,
    roles: RoleFilter,
    run_id: int,
    now: datetime,
) -> tuple[UpsertResult, int]:
    """Store one complete listing. Returns the upsert counts and how many offers it closed."""
    key = source_key(ats, board.slug)
    target = [o for o in offers if roles.matches(o.title)]
    eligible = sum(o.eligibility.verdict == "eligible" for o in target)
    async with session_scope(engine) as session:
        company_name = board.company or (offers[0].company if offers else None)
        company_id = None
        if company_name:
            domain = board.domain or next(
                (o.company_domain for o in offers if o.company_domain), None
            )
            company = await ensure_company(
                session, name=company_name, domain=domain, ats=ats, slug=board.slug
            )
            company_id = company.id
            remember_company(company, memory, now=now)
            record_yield(company, found=len(target), eligible=eligible, now=now)
        result = await upsert_offers(
            session, offers, now=now, run_id=run_id, company_id=company_id, source_key=key
        )
        closed = await mark_missing(session, key, listed_urls=listed, run_id=run_id, now=now)
        await record_poll(
            session,
            ats=ats,
            slug=board.slug,
            company=company_name,
            now=now,
            found=len(target),
            eligible=eligible,
        )
    return result, closed


async def _finish_run(engine: AsyncEngine, run: Run, fetcher: Fetcher, *, status: str) -> None:
    boards = run.report.boards
    errors = [f"{b.ats}:{b.slug}: {b.error}" for b in run.report.failed]
    async with session_scope(engine) as session:
        row = await session.get(CrawlRun, run.id)
        if row is None:
            return
        row.status = status
        row.finished_at = run.now()
        row.params = {**row.params, **run.results}
        row.pages_fetched = fetcher.requests_made - run.requests_before
        row.offers_found = sum(b.found for b in boards)
        row.offers_new = sum(b.new for b in boards)
        row.offers_eligible = sum(b.eligible for b in boards)
        row.offers_closed = sum(b.closed for b in boards)
        row.llm_calls_count = run.llm.calls_made - run.llm_calls_before if run.llm else 0
        row.error = "\n".join(errors) or None
