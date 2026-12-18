"""Everything the tailor reads from and writes to the database."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import LlmCall, OfferAnalysisRow, TailoredCv
from llm.base import CallRecord
from schemas.analysis import OfferAnalysis


async def record_llm_call(session: AsyncSession, call: CallRecord) -> None:
    session.add(LlmCall(crawl_run_id=None, **asdict(call)))


async def load_analysis(session: AsyncSession, key: str) -> OfferAnalysis | None:
    row = await session.get(OfferAnalysisRow, key)
    return None if row is None else OfferAnalysis.model_validate(row.analysis)


async def save_analysis(
    session: AsyncSession,
    *,
    key: str,
    offer_id: str | None,
    prompt_version: str,
    model: str,
    analysis: OfferAnalysis,
) -> None:
    await session.merge(
        OfferAnalysisRow(
            key=key,
            offer_id=offer_id,
            prompt_version=prompt_version,
            model=model,
            analysis=analysis.model_dump(mode="json"),
        )
    )


async def create_cv(session: AsyncSession, **values: Any) -> TailoredCv:
    row = TailoredCv(**values)
    session.add(row)
    await session.flush()
    return row


async def cv_by_dir(session: AsyncSession, out_dir: str) -> TailoredCv | None:
    return await session.scalar(select(TailoredCv).where(TailoredCv.out_dir == out_dir))


async def update_cv(session: AsyncSession, row: TailoredCv, **values: Any) -> None:
    for name, value in values.items():
        setattr(row, name, value)
    row.updated_at = func.now()  # pyright: ignore[reportAttributeAccessIssue]


async def approve_cv(session: AsyncSession, row: TailoredCv, *, now: datetime) -> None:
    await update_cv(session, row, status="approved", approved_at=now)


async def list_cvs(session: AsyncSession, status: str | None) -> Sequence[TailoredCv]:
    query = select(TailoredCv).order_by(TailoredCv.created_at.desc(), TailoredCv.id.desc())
    if status:
        query = query.where(TailoredCv.status == status)
    return (await session.scalars(query)).all()


async def latest_for_offer(session: AsyncSession, offer_id: str) -> TailoredCv | None:
    return await session.scalar(
        select(TailoredCv)
        .where(TailoredCv.offer_id == offer_id)
        .order_by(TailoredCv.created_at.desc(), TailoredCv.id.desc())
        .limit(1)
    )


def total_cost(calls: Sequence[CallRecord]) -> Decimal:
    return sum((c.cost_estimate_usd for c in calls), Decimal(0))
