"""Where the posting comes from: an offer in the database or a pasted text file
(tailor/CLAUDE.md §6.1).

URL input is in ``offers/posting_url.py``, so commands that don't use it skip loading the page
parsers.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from db.convert import row_to_offer
from db.models import OfferRow


class PostingError(Exception):
    pass


@dataclass(frozen=True)
class Posting:
    offer_id: str | None
    company: str
    title: str
    description: str
    url: str | None = None

    @property
    def text(self) -> str:
        """Everything the analysis may quote from."""
        return f"{self.title}\n{self.description}"


def posting_from_row(row: OfferRow) -> Posting:
    offer = row_to_offer(row)
    return Posting(
        offer_id=offer.id,
        company=offer.company,
        title=offer.title,
        description=offer.description_text,
        url=offer.apply_url or offer.canonical_url,
    )


async def posting_from_db(session: AsyncSession, offer_id: str) -> Posting:
    row = await session.get(OfferRow, offer_id)
    if row is None:
        raise PostingError(f"no offer with ID {offer_id!r} (see `finder show --format json`)")
    return posting_from_row(row)


def posting_from_file(path: Path, *, company: str, title: str | None) -> Posting:
    """A pasted posting. Without ``title``, the first non-empty line is the title."""
    if not path.is_file():
        raise PostingError(f"no file at {path}")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise PostingError(f"{path} is empty")
    if title is None:
        first, _, rest = text.partition("\n")
        title, text = first.strip(), rest.strip() or text
    return Posting(offer_id=None, company=company, title=title, description=text)
