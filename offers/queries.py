"""Which stored offers to work on: open, eligible, recent, with a title of interest."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.convert import row_to_offer
from db.models import OfferRow
from schemas.offer import Offer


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
