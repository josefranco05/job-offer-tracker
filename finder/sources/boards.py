"""ATS board discovery (CLAUDE.md §7.0): finds boards of companies nobody told us about.

Sources, most reliable first:

1. ATS links in stored offers: many feed postings link to the company's own board.
2. Likely slugs of companies that had an eligible offer on a feed.
3. Likely slugs of companies in the directory of remote companies.

Guessed slugs are stored as ``candidate`` and checked by the next ``poll-ats``: the board either
answers or returns 404, and is then never asked again. (The crawler adds a fourth source: career
pages that embed an ATS.)

Common Crawl's URL index would list every board, but its robots.txt disallows all paths (§3.1).
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finder.eligibility.geo import fold
from finder.models.database import AtsBoard, Domain, OfferRow
from finder.normalize import normalize_company
from finder.seeds import ATS_NAMES, AtsName
from finder.sources.directory import DirectoryCompany
from finder.sources.registry import find_boards

log = logging.getLogger(__name__)

POLL_INTERVAL = timedelta(hours=20)  # under a day, so a daily job never skips a turn
MAX_POLL_INTERVAL = timedelta(days=30)
MISSING_RETRY = timedelta(days=30)
MIN_SLUG_CHARS = 3
_PAREN = re.compile(r"\([^)]*\)")
_SOURCE_RANK = {"seed": 0, "offer_link": 1, "crawl": 1, "feed_company": 2, "directory": 3}


@dataclass(frozen=True)
class BoardLead:
    ats: AtsName
    slug: str
    source: str
    company: str | None = None
    found_in: str | None = None
    guessed: bool = False


def slug_guesses(company: str, domain: str | None = None) -> list[str]:
    """``"Acme Labs, Inc."`` → ``["acmelabs", "acme-labs"]``, plus the domain's label."""
    words = re.findall(r"[a-z0-9]+", fold(normalize_company(_PAREN.sub(" ", company))))
    guesses = ["".join(words), "-".join(words)]
    if domain:
        guesses.append(domain.split(".")[0])
    return [g for g in dict.fromkeys(guesses) if len(g) >= MIN_SLUG_CHARS]


def leads_from_companies(
    companies: Iterable[tuple[str, str | None]], source: str
) -> list[BoardLead]:
    """Candidate boards for ``(company, domain)`` pairs.

    DECISION: the guessed board may belong to another company with the same name. Its offers are
    still real and go through the same checks, so that's harmless; but the domain isn't kept.
    """
    return [
        BoardLead(ats, slug, source, company=name, found_in=domain or name, guessed=True)
        for name, domain in companies
        for slug in slug_guesses(name, domain)
        for ats in ATS_NAMES
    ]


async def leads_from_offers(session: AsyncSession) -> list[BoardLead]:
    """ATS links in postings that came from feeds or crawled pages."""
    rows = await session.execute(
        select(
            OfferRow.company,
            OfferRow.canonical_url,
            OfferRow.apply_url,
            OfferRow.description_html,
            OfferRow.description_text,
        ).where(OfferRow.source_type != "ats_api")
    )
    leads: dict[tuple[str, str], BoardLead] = {}
    for company, url, apply_url, markup, text in rows:
        boards = find_boards("\n".join(filter(None, (apply_url, markup, text))))
        for ats, slug in boards:
            # Only a lone link is surely the posting's own company.
            name = _PAREN.sub("", company).strip() if len(boards) == 1 else None
            lead = BoardLead(ats, slug, "offer_link", company=name, found_in=url)
            leads.setdefault((ats, slug.lower()), lead)
    return list(leads.values())


async def feed_companies(session: AsyncSession) -> list[tuple[str, str | None]]:
    """Companies with an eligible feed offer: the ones whose other openings are worth finding."""
    names = await session.scalars(
        select(OfferRow.company)
        .where(OfferRow.source_type == "feed", OfferRow.eligibility_verdict == "eligible")
        .distinct()
        .order_by(OfferRow.company)
    )
    return [(name, None) for name in names]


async def add_boards(
    session: AsyncSession, leads: Iterable[BoardLead], *, now: datetime
) -> Counter[str]:
    """Store new boards. Returns how many were added, by source.

    A known slug is left alone, except that a real link revives a board that was missing a month
    ago and confirms one that was only a guess.
    """
    known = {(b.ats, b.slug.lower()): b for b in await session.scalars(select(AtsBoard))}
    added: Counter[str] = Counter()
    for lead in leads:
        key = (lead.ats, lead.slug.lower())
        board = known.get(key)
        if board is not None:
            stale = board.last_polled_at is None or board.last_polled_at < now - MISSING_RETRY
            if not lead.guessed and board.status != "active":
                if board.status == "missing" and not stale:
                    continue
                board.status, board.next_poll_at = "active", now
                board.source, board.found_in = lead.source, lead.found_in
            continue
        board = AtsBoard(
            ats=lead.ats,
            slug=lead.slug,
            company=lead.company,
            status="candidate" if lead.guessed else "active",
            source=lead.source,
            found_in=lead.found_in,
            polls=0,
            empty_polls=0,
            next_poll_at=now,
            created_at=now,
        )
        session.add(board)
        known[key] = board
        added[lead.source] += 1
    await session.flush()
    return added


async def add_sites(
    session: AsyncSession, companies: Iterable[DirectoryCompany], *, now: datetime
) -> int:
    """Register directory companies as sites to crawl. Returns how many are new."""
    known = {d.domain: d for d in await session.scalars(select(Domain))}
    added = 0
    for company in companies:
        site = known.get(company.domain)
        if site is None:
            site = Domain(domain=company.domain)
            session.add(site)
            known[company.domain] = site
        if site.source is None:
            site.source, site.next_crawl_at = "directory", now
            added += 1
        site.company = company.name
        site.careers_url = company.careers_url or site.careers_url
    await session.flush()
    return added


def poll_delay(empty_polls: int) -> timedelta:
    """Daily while a board has eligible target-role offers; then 2, 4, 8… days, up to 30."""
    doubled: timedelta = POLL_INTERVAL * 2 ** min(empty_polls, 10)
    return min(doubled, MAX_POLL_INTERVAL)


async def due_boards(session: AsyncSession, *, now: datetime, limit: int) -> list[AtsBoard]:
    """Boards to poll now: proven ones first, then the most reliable leads.

    The ATSs take turns, because each one has its own rate limit: a run of one ATS's boards would
    leave the others idle.
    """
    rank = case(_SOURCE_RANK, value=AtsBoard.source)
    turn = func.row_number().over(
        partition_by=AtsBoard.ats,
        order_by=(AtsBoard.eligible_count.desc(), rank, AtsBoard.next_poll_at, AtsBoard.id),
    )
    due = (
        select(AtsBoard.id, turn.label("turn"))
        .where(AtsBoard.status != "missing", AtsBoard.next_poll_at <= now)
        .subquery()
    )
    boards = await session.scalars(
        select(AtsBoard)
        .join(due, due.c.id == AtsBoard.id)
        .order_by(due.c.turn, AtsBoard.ats)
        .limit(limit)
    )
    return list(boards)


async def record_poll(
    session: AsyncSession,
    *,
    ats: str,
    slug: str,
    company: str | None,
    now: datetime,
    found: int = 0,
    eligible: int = 0,
    missing: bool = False,
    failed: bool = False,
) -> None:
    """Update a board's yield and next poll. Boards polled from seeds get a row too."""
    board = await session.scalar(
        select(AtsBoard).where(AtsBoard.ats == ats, func.lower(AtsBoard.slug) == slug.lower())
    )
    if board is None:
        if missing or failed:
            return  # a typo in seeds.yaml or --slug isn't a board
        board = AtsBoard(ats=ats, slug=slug, source="seed", polls=0, empty_polls=0, created_at=now)
        session.add(board)
    board.last_polled_at = now
    if missing:
        board.status = "missing"
        return
    if failed:
        board.next_poll_at = now + POLL_INTERVAL
        return
    board.status = "active"
    board.company = company or board.company
    board.polls += 1
    board.offers_found, board.eligible_count = found, eligible
    if eligible:
        board.last_eligible_at = now
        board.empty_polls = 0
    else:
        board.empty_polls += 1
    board.next_poll_at = now + poll_delay(board.empty_polls)
