"""Read-only reports for ``finder stats`` and ``finder explain`` (CLAUDE.md §7.8, §7.9)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finder.models.database import AtsBoard, Company, CrawlRun, Domain, LlmCall, OfferRow
from finder.models.offer import Offer
from finder.store import row_to_offer


@dataclass
class SourceYield:
    """Open offers of one feed, one ATS or the crawler. Only target-role titles are counted."""

    source: str
    open: int = 0
    eligible: int = 0
    unknown: int = 0
    closed: int = 0
    last_eligible: datetime | None = None  # first seen

    @property
    def rate(self) -> float:
        return self.eligible / self.open if self.open else 0.0


@dataclass
class LlmUsage:
    purpose: str
    calls: int
    failed: int
    prompt_tokens: int
    completion_tokens: int
    cache_hit_tokens: int
    cost_usd: Decimal


@dataclass
class Stats:
    sources: list[SourceYield] = field(default_factory=list)
    companies: list[tuple[str, int]] = field(default_factory=list)  # eligible open offers
    boards: list[tuple[str, str, int, int]] = field(default_factory=list)
    sites: list[tuple[str, int]] = field(default_factory=list)
    llm: list[LlmUsage] = field(default_factory=list)
    blocked: list[tuple[str, str, datetime | None]] = field(default_factory=list)
    runs: list[CrawlRun] = field(default_factory=list)


async def collect_stats(
    session: AsyncSession, *, is_target: Callable[[str], bool], top: int = 15, runs: int = 10
) -> Stats:
    stats = Stats(
        boards=[
            (source, status, count, int(eligible or 0))
            for source, status, count, eligible in await session.execute(
                select(
                    AtsBoard.source,
                    AtsBoard.status,
                    func.count(),
                    func.sum(AtsBoard.eligible_count),
                )
                .group_by(AtsBoard.source, AtsBoard.status)
                .order_by(AtsBoard.source, AtsBoard.status)
            )
        ],
        llm=await _llm_usage(session),
        blocked=[
            (domain, reason or "", at)
            for domain, reason, at in await session.execute(
                select(Domain.domain, Domain.block_reason, Domain.blocked_at)
                .where(Domain.status == "blocked")
                .order_by(Domain.blocked_at.desc())
            )
        ],
        runs=list(await session.scalars(select(CrawlRun).order_by(CrawlRun.id.desc()).limit(runs))),
    )
    crawled = case((Domain.last_crawled_at.is_(None), "not crawled yet"), else_="crawled")
    stats.sites = [
        (state, count)
        for state, count in await session.execute(
            select(crawled, func.count())
            .where(Domain.source.is_not(None))
            .group_by(crawled)
            .order_by(crawled)
        )
    ]
    await _offer_yield(session, stats, is_target, top)
    return stats


async def _offer_yield(
    session: AsyncSession, stats: Stats, is_target: Callable[[str], bool], top: int
) -> None:
    sources: dict[str, SourceYield] = {}
    companies: dict[str, int] = {}
    rows = await session.execute(
        select(
            OfferRow.source_type,
            OfferRow.ats,
            OfferRow.feed,
            OfferRow.title,
            OfferRow.company,
            OfferRow.status,
            OfferRow.eligibility_verdict,
            OfferRow.first_seen,
        )
    )
    for source_type, ats, feed, title, company, status, verdict, first_seen in rows:
        if not is_target(title):
            continue
        name = {"ats_api": f"ats: {ats}", "feed": f"feed: {feed}"}.get(source_type, "crawled sites")
        row = sources.setdefault(name, SourceYield(name))
        if verdict == "eligible":
            row.last_eligible = max(row.last_eligible or first_seen, first_seen)
        if status == "closed":
            row.closed += 1
            continue
        row.open += 1
        row.unknown += verdict == "unknown"
        if verdict == "eligible":
            row.eligible += 1
            companies[company] = companies.get(company, 0) + 1
    stats.sources = sorted(sources.values(), key=lambda s: (-s.eligible, s.source))
    stats.companies = sorted(companies.items(), key=lambda c: (-c[1], c[0]))[:top]


async def _llm_usage(session: AsyncSession) -> list[LlmUsage]:
    rows = await session.execute(
        select(
            LlmCall.purpose,
            func.count(),
            func.count().filter(LlmCall.success.is_(False)),
            func.coalesce(func.sum(LlmCall.prompt_tokens), 0),
            func.coalesce(func.sum(LlmCall.completion_tokens), 0),
            func.coalesce(func.sum(LlmCall.cache_hit_tokens), 0),
            func.coalesce(func.sum(LlmCall.cost_estimate_usd), 0),
        )
        .group_by(LlmCall.purpose)
        .order_by(LlmCall.purpose)
    )
    return [
        LlmUsage(purpose, calls, failed, prompt, completion, int(cached or 0), cost)
        for purpose, calls, failed, prompt, completion, cached, cost in rows
    ]


@dataclass
class Explanation:
    offer: Offer
    source_key: str | None
    missing_runs: int
    closed_at: datetime | None
    company_memory: tuple[str, str | None] | None  # (colombia_eligibility, evidence)
    llm_calls: list[LlmCall]


async def explain_offer(session: AsyncSession, offer_id: str) -> Explanation | None:
    row = await session.get(OfferRow, offer_id.strip().lower())
    if row is None:
        return None
    company = await session.get(Company, row.company_id) if row.company_id else None
    calls = await session.scalars(
        select(LlmCall).where(LlmCall.offer_id == row.id).order_by(LlmCall.id)
    )
    return Explanation(
        offer=row_to_offer(row),
        source_key=row.source_key,
        missing_runs=row.missing_runs,
        closed_at=row.closed_at,
        company_memory=(company.colombia_eligibility, company.colombia_eligibility_evidence)
        if company
        else None,
        llm_calls=list(calls),
    )
