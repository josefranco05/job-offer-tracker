"""Persistence for offers and companies: dedupe-aware upserts and the ``show`` query."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finder.dedupe import fingerprint, merge
from finder.eligibility.classifier import CompanyMemory, content_hash
from finder.llm.base import CallRecord
from finder.models.database import Company, LlmCall, OfferRow
from finder.models.offer import Eligibility, Offer, Salary
from finder.normalize import normalize_company

# Columns written from an Offer. Identity (id, canonical_url) and first_seen are set on insert only.
_OFFER_COLUMNS = (
    "source_url",
    "apply_url",
    "source_type",
    "ats",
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
    session: AsyncSession, *, ats: str, slug: str, domain: str | None
) -> CompanyMemory:
    """What earlier runs learned about the company behind an ATS board (§7.6)."""
    company = await session.scalar(
        select(Company).where(Company.ats == ats, Company.ats_slug == slug)
    )
    if company is None and domain:
        company = await session.scalar(select(Company).where(Company.domain == domain))
    if company is None:
        return CompanyMemory()
    return CompanyMemory(
        status=company.colombia_eligibility,  # type: ignore[arg-type]
        evidence=company.colombia_eligibility_evidence,
    )


def remember_company(company: Company, memory: CompanyMemory, *, now: datetime) -> None:
    current = (company.colombia_eligibility, company.colombia_eligibility_evidence)
    if memory.status == "unknown" or (memory.status, memory.evidence) == current:
        return
    company.colombia_eligibility = memory.status
    company.colombia_eligibility_evidence = memory.evidence
    company.colombia_eligibility_updated_at = now
    company.updated_at = now


async def load_llm_verdicts(
    session: AsyncSession, offers: Sequence[Offer]
) -> dict[str, Eligibility]:
    """Stored LLM verdicts for these exact postings, by content hash, so they aren't paid twice."""
    hashes = {content_hash(o) for o in offers}
    rows = await session.scalars(
        select(OfferRow).where(
            OfferRow.eligibility_method == "llm",
            OfferRow.canonical_url.in_([o.canonical_url for o in offers]),
        )
    )
    return {r.content_hash: _row_eligibility(r) for r in rows if r.content_hash in hashes}


async def record_llm_call(session: AsyncSession, call: CallRecord, *, run_id: int | None) -> None:
    session.add(LlmCall(crawl_run_id=run_id, **asdict(call)))


async def ensure_company(
    session: AsyncSession, *, name: str, domain: str | None, ats: str, slug: str
) -> Company:
    """Company row for an ATS board, matched by ``(ats, slug)`` then by domain."""
    company = await session.scalar(
        select(Company).where(Company.ats == ats, Company.ats_slug == slug)
    )
    if company is None and domain:
        company = await session.scalar(select(Company).where(Company.domain == domain))
        if company is not None and company.ats_slug is None:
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
) -> UpsertResult:
    """Insert new offers, merge seen ones (canonical URL first, then fingerprint).

    Every offer passed in was just seen, so it's (re)marked open with ``missing_runs = 0``.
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
                    **values,
                )
            )
            result.new += 1
            continue
        merged = merge(row_to_offer(row), offer).model_copy(
            update={"last_seen": now, "status": "open"}
        )
        for key, value in offer_values(merged).items():
            setattr(row, key, value)
        row.closed_at = None
        row.missing_runs = 0
        row.last_seen_run_id = run_id
        row.updated_at = now
        if company_id is not None:
            row.company_id = company_id
        result.updated += 1
        result.merged += int(by_fingerprint)
    await session.flush()
    return result


async def query_offers(
    session: AsyncSession,
    *,
    eligible_only: bool = True,
    include_closed: bool = False,
    since: datetime | None = None,
    limit: int | None = None,
) -> list[Offer]:
    stmt = select(OfferRow)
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
    if limit is not None:
        stmt = stmt.limit(limit)
    rows = (await session.scalars(stmt)).all()
    return [row_to_offer(r) for r in rows]
