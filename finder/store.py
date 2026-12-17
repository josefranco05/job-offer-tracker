"""Persistence for offers and companies: dedupe-aware upserts and the ``show`` query."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from finder.dedupe import fingerprint, merge
from finder.eligibility.classifier import CompanyMemory, content_hash
from finder.llm.base import CallRecord
from finder.models.database import Company, Domain, LlmCall, OfferRow
from finder.models.offer import Eligibility, Offer, Salary
from finder.normalize import normalize_company

log = logging.getLogger(__name__)

MISSING_RUNS_TO_CLOSE = 2

# Columns written from an Offer. Identity (id, canonical_url) and first_seen are set on insert only.
_OFFER_COLUMNS = (
    "source_url",
    "apply_url",
    "source_type",
    "ats",
    "feed",
    "company",
    "company_domain",
    "title",
    "title_normalized",
    "seniority",
    "description_text",
    "description_html",
    "location_raw",
    "remote_type",
    "employment_type",
    "date_posted",
    "last_seen",
    "status",
    "extraction_method",
)


def _decimal(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(round(value, 2)))


def offer_values(offer: Offer) -> dict[str, Any]:
    """Flat column values for ``offers`` (§6 nested salary/eligibility flattened)."""
    values: dict[str, Any] = {name: getattr(offer, name) for name in _OFFER_COLUMNS}
    salary = offer.salary
    values |= {
        "salary_min": _decimal(salary.min) if salary else None,
        "salary_max": _decimal(salary.max) if salary else None,
        "salary_currency": salary.currency if salary else None,
        "salary_period": salary.period if salary else None,
        "eligibility_verdict": offer.eligibility.verdict,
        "eligibility_confidence": offer.eligibility.confidence,
        "eligibility_regions": list(offer.eligibility.regions),
        "eligibility_evidence": offer.eligibility.evidence,
        "eligibility_method": offer.eligibility.method,
        "dedupe_fingerprint": fingerprint(offer),
        "content_hash": content_hash(offer),
    }
    return values


def _row_eligibility(row: OfferRow) -> Eligibility:
    return Eligibility(
        verdict=row.eligibility_verdict,  # pyright: ignore[reportArgumentType]
        confidence=row.eligibility_confidence,
        regions=list(row.eligibility_regions or []),
        evidence=row.eligibility_evidence,
        method=row.eligibility_method,  # pyright: ignore[reportArgumentType]
    )


def row_to_offer(row: OfferRow) -> Offer:
    salary = None
    if row.salary_min is not None or row.salary_max is not None:
        salary = Salary(
            min=float(row.salary_min) if row.salary_min is not None else None,
            max=float(row.salary_max) if row.salary_max is not None else None,
            currency=row.salary_currency,
            period=row.salary_period,  # pyright: ignore[reportArgumentType]
        )
    data: dict[str, Any] = {name: getattr(row, name) for name in _OFFER_COLUMNS}
    data |= {
        "id": row.id,
        "canonical_url": row.canonical_url,
        "first_seen": row.first_seen,
        "salary": salary,
        "eligibility": _row_eligibility(row),
    }
    return Offer.model_validate(data)


@dataclass
class UpsertResult:
    new: int = 0
    updated: int = 0
    merged: int = 0  # matched an existing record through the fingerprint, not the URL


async def load_company_memory(
    session: AsyncSession, *, ats: str | None = None, slug: str | None = None, domain: str | None
) -> CompanyMemory:
    """What earlier runs learned about the company behind an ATS board or a site (§7.6)."""
    company = await _find_company(session, ats=ats, slug=slug, domain=domain)
    if company is None:
        return CompanyMemory()
    return CompanyMemory(
        status=company.colombia_eligibility,  # type: ignore[arg-type]
        evidence=company.colombia_eligibility_evidence,
    )


async def _find_company(
    session: AsyncSession, *, ats: str | None, slug: str | None, domain: str | None
) -> Company | None:
    """By ``(ats, slug)``, then by domain."""
    company = None
    if ats and slug:
        company = await session.scalar(
            select(Company).where(Company.ats == ats, Company.ats_slug == slug)
        )
    if company is None and domain:
        company = await session.scalar(select(Company).where(Company.domain == domain))
    return company


def remember_company(company: Company, memory: CompanyMemory, *, now: datetime) -> None:
    current = (company.colombia_eligibility, company.colombia_eligibility_evidence)
    if memory.status == "unknown" or (memory.status, memory.evidence) == current:
        return
    company.colombia_eligibility = memory.status
    company.colombia_eligibility_evidence = memory.evidence
    company.colombia_eligibility_updated_at = now
    company.updated_at = now


def record_yield(target: Company | Domain, *, found: int, eligible: int, now: datetime) -> None:
    """Latest yield of a company or site, counting target-role offers only (§7.8)."""
    target.offers_found, target.eligible_count = found, eligible
    if eligible:
        target.last_eligible_at = now
    target.updated_at = now


async def load_llm_verdicts(
    session: AsyncSession, offers: Sequence[Offer]
) -> dict[str, Eligibility]:
    """Stored LLM verdicts for these exact postings, by content hash, so they aren't paid twice."""
    # By hash, not URL: an offer merged into another source's record is stored under that URL.
    rows = await session.scalars(
        select(OfferRow).where(
            OfferRow.eligibility_method == "llm",
            OfferRow.content_hash.in_({content_hash(o) for o in offers}),
        )
    )
    return {r.content_hash: _row_eligibility(r) for r in rows if r.content_hash}


async def record_llm_call(session: AsyncSession, call: CallRecord, *, run_id: int | None) -> None:
    session.add(LlmCall(crawl_run_id=run_id, **asdict(call)))


async def ensure_company(
    session: AsyncSession,
    *,
    name: str,
    domain: str | None,
    ats: str | None = None,
    slug: str | None = None,
) -> Company:
    """Company row for an ATS board or a site, created if needed."""
    company = await _find_company(session, ats=ats, slug=slug, domain=domain)
    if company is not None and company.ats_slug is None and slug:
        company.ats, company.ats_slug = ats, slug
    if company is None:
        company = Company(
            name=name,
            name_normalized=normalize_company(name),
            domain=domain,
            ats=ats,
            ats_slug=slug,
        )
        session.add(company)
        await session.flush()
        return company
    if domain and company.domain is None:
        # Only fill a missing domain; never steal one another company row already holds.
        taken = await session.scalar(select(Company.id).where(Company.domain == domain))
        if taken is None:
            company.domain = domain
    return company


async def upsert_offers(
    session: AsyncSession,
    offers: list[Offer],
    *,
    now: datetime,
    run_id: int | None = None,
    company_id: int | None = None,
    source_key: str | None = None,
) -> UpsertResult:
    """Insert new offers, merge seen ones (canonical URL first, then fingerprint).

    Every offer passed in was just seen, so it's (re)marked open with ``missing_runs = 0``.
    ``source_key`` names what lists them ("lever:acme", a crawled site); feeds have none.
    """
    result = UpsertResult()
    for offer in offers:
        fp = fingerprint(offer)
        row = await session.scalar(
            select(OfferRow).where(OfferRow.canonical_url == offer.canonical_url)
        )
        by_fingerprint = False
        if row is None:
            row = await session.scalar(
                select(OfferRow)
                .where(OfferRow.dedupe_fingerprint == fp)
                .order_by(OfferRow.status.desc(), OfferRow.last_seen.desc())  # 'open' > 'closed'
                .limit(1)
            )
            by_fingerprint = row is not None
        if row is None:
            values = offer_values(offer)
            session.add(
                OfferRow(
                    id=offer.id,
                    canonical_url=offer.canonical_url,
                    first_seen=offer.first_seen,
                    company_id=company_id,
                    last_seen_run_id=run_id,
                    missing_runs=0,
                    source_key=source_key,
                    **values,
                )
            )
            result.new += 1
            continue
        # DECISION: a feed can lag behind the company's own board, so it doesn't reopen (or keep
        # alive) an offer the board stopped listing, unless it was posted again since.
        reopened = (
            source_key is not None
            or row.source_key is None
            or bool(row.closed_at and offer.date_posted and offer.date_posted > row.closed_at)
        )
        merged = merge(row_to_offer(row), offer).model_copy(
            update={"last_seen": now, "status": "open" if reopened else row.status}
        )
        for key, value in offer_values(merged).items():
            setattr(row, key, value)
        if reopened:
            row.closed_at = None
            row.missing_runs = 0
        row.source_key = source_key or row.source_key
        row.last_seen_run_id = run_id
        row.updated_at = now
        if company_id is not None:
            row.company_id = company_id
        result.updated += 1
        result.merged += int(by_fingerprint)
    await session.flush()
    return result


async def mark_missing(
    session: AsyncSession,
    source_key: str,
    *,
    listed_urls: Collection[str],
    run_id: int,
    now: datetime,
    at_once: bool = False,
) -> int:
    """Count a missed run for every open offer its board or site no longer lists (§7.8).

    Call it after storing a complete listing. Returns how many offers that closed. ``at_once``
    closes them without waiting for a second miss: the board itself no longer exists.
    """
    rows = await session.scalars(
        select(OfferRow).where(
            OfferRow.source_key == source_key,
            OfferRow.status == "open",
            OfferRow.last_seen_run_id.is_distinct_from(run_id),
        )
    )
    closed = 0
    for row in rows:
        # Still listed, just not stored this time (e.g. roles.yaml was edited).
        if row.canonical_url in listed_urls or row.source_url in listed_urls:
            row.missing_runs = 0
            continue
        row.missing_runs += 1
        if at_once or row.missing_runs >= MISSING_RUNS_TO_CLOSE:
            close_offer(row, now=now, reason="board_gone" if at_once else "not_listed")
            closed += 1
    return closed


def _open_at(url: str) -> ColumnElement[bool]:
    """Open offers whose page is ``url``."""
    at_url = or_(OfferRow.canonical_url == url, OfferRow.source_url == url)
    return and_(at_url, OfferRow.status == "open")


async def touch_offers(session: AsyncSession, url: str, *, run_id: int, now: datetime) -> None:
    """The page of these offers is still there, unchanged."""
    await session.execute(
        update(OfferRow)
        .where(_open_at(url))
        .values(last_seen=now, last_seen_run_id=run_id, missing_runs=0)
    )


async def close_offers_at(session: AsyncSession, url: str, *, now: datetime, reason: str) -> int:
    """Close the offers of a page that is gone (404/410) or past its ``validThrough``."""
    rows = (await session.scalars(select(OfferRow).where(_open_at(url)))).all()
    for row in rows:
        close_offer(row, now=now, reason=reason)
    return len(rows)


def close_offer(row: OfferRow, *, now: datetime, reason: str) -> None:
    row.status, row.closed_at, row.updated_at = "closed", now, now
    log.info("offer closed", extra={"reason": reason, "url": row.canonical_url, "offer": row.id})


async def query_offers(
    session: AsyncSession,
    *,
    eligible_only: bool = True,
    include_closed: bool = False,
    since: datetime | None = None,
    title_filter: Callable[[str], bool] | None = None,
    limit: int | None = None,
) -> list[Offer]:
    stmt = select(OfferRow.id, OfferRow.title)
    if not include_closed:
        stmt = stmt.where(OfferRow.status == "open")
    if eligible_only:
        stmt = stmt.where(OfferRow.eligibility_verdict == "eligible")
    if since is not None:
        # DECISION: age is the posting date when the source gives one, else when we first saw it;
        # otherwise the first poll of a board would make year-old postings look new.
        stmt = stmt.where(func.coalesce(OfferRow.date_posted, OfferRow.first_seen) >= since)
    stmt = stmt.order_by(
        OfferRow.date_posted.desc().nulls_last(), OfferRow.first_seen.desc(), OfferRow.id
    )
    if limit is not None and title_filter is None:
        stmt = stmt.limit(limit)
    matches = await session.execute(stmt)
    ids = [i for i, title in matches if title_filter is None or title_filter(title)][:limit]
    # Full rows (with descriptions) only for what is returned, in the order found above.
    rows = {r.id: r for r in await session.scalars(select(OfferRow).where(OfferRow.id.in_(ids)))}
    return [row_to_offer(rows[i]) for i in ids]
