"""Stage orchestration (CLAUDE.md §7).

``poll_ats`` = ATS adapter → normalize (inside the adapter) → eligibility → dedupe → store.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
import yaml
from sqlalchemy.ext.asyncio import AsyncEngine

from finder.config import Settings
from finder.crawl.blocklist import Blocklist
from finder.crawl.fetcher import Fetcher
from finder.crawl.ratelimit import RateLimiter
from finder.dedupe import dedupe_batch
from finder.eligibility.classifier import CompanyMemory, classify_offers
from finder.llm.base import CallRecord, CallRecorder, LLMProvider
from finder.models.database import CrawlRun, session_scope
from finder.models.offer import Offer
from finder.seeds import AtsName, BoardSeed
from finder.sources.base import BoardContext, SourceError
from finder.sources.registry import make_adapter
from finder.store import (
    ensure_company,
    load_company_memory,
    load_llm_verdicts,
    record_llm_call,
    remember_company,
    upsert_offers,
)

log = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 30.0

# Builds the run's LLM provider around a call recorder; None when no LLM is configured.
LLMFactory = Callable[[CallRecorder], LLMProvider | None]


@dataclass
class BoardResult:
    ats: str
    slug: str
    found: int = 0
    new: int = 0
    updated: int = 0
    eligible: int = 0
    unknown: int = 0
    error: str | None = None


@dataclass
class PollReport:
    run_id: int | None
    boards: list[BoardResult] = field(default_factory=list)

    @property
    def failed(self) -> list[BoardResult]:
        return [b for b in self.boards if b.error]


def load_rate_overrides(settings: Settings) -> dict[str, float]:
    """``rate_limit_per_second`` per host from ``config/domains.yaml`` (the rest: milestone 4)."""
    path = settings.config_dir / "domains.yaml"
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    overrides: dict[str, float] = {}
    for domain, opts in data.items():
        if isinstance(opts, dict) and opts.get("rate_limit_per_second"):
            overrides[str(domain).lower()] = float(opts["rate_limit_per_second"])
    return overrides


@asynccontextmanager
async def open_fetcher(
    settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
) -> AsyncIterator[Fetcher]:
    limits = httpx.Limits(max_connections=settings.max_concurrency)
    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT_SECONDS, limits=limits, transport=transport
    ) as client:
        yield Fetcher(
            client,
            user_agent=settings.effective_user_agent,
            rate_limiter=RateLimiter(
                settings.rate_limit_per_second, overrides=load_rate_overrides(settings)
            ),
            blocklist=Blocklist.load(settings.config_dir / "blocklist.txt"),
        )


async def poll_ats(
    engine: AsyncEngine,
    fetcher: Fetcher,
    boards: list[tuple[AtsName, BoardSeed]],
    *,
    max_concurrency: int = 10,
    clock: Callable[[], datetime] | None = None,
    params: dict[str, Any] | None = None,
    llm_factory: LLMFactory | None = None,
) -> PollReport:
    """Poll each board, then classify, dedupe and store its offers.

    Boards are fetched concurrently (the fetcher's per-host rate limit still applies; most
    boards of one ATS share an API host). Each board is stored in its own transaction, so one
    bad board never loses another's results.
    """
    now_fn = clock or (lambda: datetime.now(UTC))
    async with session_scope(engine) as session:
        run = CrawlRun(kind="poll_ats", params=params or {}, started_at=now_fn())
        session.add(run)
        await session.flush()
        run_id = run.id

    async def record(call: CallRecord) -> None:
        async with session_scope(engine) as session:
            await record_llm_call(session, call, run_id=run_id)

    llm = llm_factory(record) if llm_factory else None
    if llm is None:
        log.info("llm fallback off", extra={"reason": "not_configured"})

    report = PollReport(run_id=run_id)
    semaphore = asyncio.Semaphore(max_concurrency)
    write_lock = asyncio.Lock()  # serialize writes: dedupe lookups must see earlier boards' rows

    async def one(ats: AtsName, board: BoardSeed) -> BoardResult:
        result = BoardResult(ats=ats, slug=board.slug)
        context = BoardContext(slug=board.slug, company=board.company, company_domain=board.domain)
        try:
            async with semaphore:
                offers = await make_adapter(ats, fetcher, clock=now_fn).fetch_offers(
                    board.slug, context=context
                )
        except SourceError as exc:
            result.error = exc.reason + (f" (HTTP {exc.status})" if exc.status else "")
            log.warning(
                "board failed",
                extra={"ats": ats, "slug": board.slug, "reason": exc.reason, "status": exc.status},
            )
            return result
        try:
            offers, memory = await _classify_board(
                engine, ats=ats, board=board, offers=offers, llm=llm
            )
            offers = dedupe_batch(offers)
            async with write_lock:
                stored = await _store_board(
                    engine,
                    ats=ats,
                    board=board,
                    offers=offers,
                    memory=memory,
                    run_id=run_id,
                    now=now_fn(),
                )
        except Exception as exc:
            log.exception("store failed", extra={"ats": ats, "slug": board.slug})
            result.error = f"store_failed: {type(exc).__name__}"
            return result
        verdicts = Counter(o.eligibility.verdict for o in offers)
        result.found = len(offers)
        result.eligible, result.unknown = verdicts["eligible"], verdicts["unknown"]
        result.new, result.updated = stored
        log.info(
            "board polled",
            extra={
                "ats": ats,
                "slug": board.slug,
                "found": result.found,
                "new": result.new,
                "updated": result.updated,
                "eligible": result.eligible,
                "unknown": result.unknown,
            },
        )
        return result

    try:
        report.boards = list(await asyncio.gather(*(one(a, b) for a, b in boards)))
    except BaseException:
        await _finish_run(engine, run_id, report, fetcher, now_fn(), status="aborted", llm=llm)
        raise
    finally:
        if llm is not None:
            await llm.aclose()
    all_failed = bool(report.boards) and len(report.failed) == len(report.boards)
    status = "failed" if all_failed else "completed"
    await _finish_run(engine, run_id, report, fetcher, now_fn(), status=status, llm=llm)
    return report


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
    memory: CompanyMemory,
    run_id: int,
    now: datetime,
) -> tuple[int, int]:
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
        result = await upsert_offers(session, offers, now=now, run_id=run_id, company_id=company_id)
    return result.new, result.updated


async def _finish_run(
    engine: AsyncEngine,
    run_id: int,
    report: PollReport,
    fetcher: Fetcher,
    now: datetime,
    *,
    status: str,
    llm: LLMProvider | None,
) -> None:
    errors = [f"{b.ats}:{b.slug}: {b.error}" for b in report.failed]
    async with session_scope(engine) as session:
        run = await session.get(CrawlRun, run_id)
        if run is None:
            return
        run.status = status
        run.finished_at = now
        run.pages_fetched = fetcher.requests_made
        run.offers_found = sum(b.found for b in report.boards)
        run.offers_new = sum(b.new for b in report.boards)
        run.offers_eligible = sum(b.eligible for b in report.boards)
        run.llm_calls_count = llm.calls_made if llm is not None else 0
        run.error = "\n".join(errors) or None
