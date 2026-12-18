"""Remote-job feeds: sources that list offers of many companies, so none has to be known upfront.

Each feed links its offers to its own site: their terms ask for a link back, so ``source_url`` is
always the feed's page and ``Offer.feed`` names the source.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any, Protocol

from finder.sources.base import BaseSource, SourceError, build_offer
from schemas.offer import Offer
from schemas.posting import RawPosting

log = logging.getLogger(__name__)


class FeedAdapter(Protocol):
    async def fetch_offers(self) -> list[Offer]:
        """Current postings of the feed, normalized. Raises ``SourceError`` if nothing loads."""
        ...


class BaseFeed(BaseSource):
    def _build(self, raw: RawPosting, now: datetime) -> Offer:
        return build_offer(raw, feed=self.name, now=now)

    async def _collect(
        self,
        urls: Iterable[str],
        records_of: Callable[[Any], list[Any]],
        to_raw: Callable[[Any], RawPosting | None],
    ) -> list[Offer]:
        """Offers of several JSON queries. One failing query doesn't lose the others."""
        offers: list[Offer] = []
        errors: list[SourceError] = []
        loaded = 0
        for url in urls:
            try:
                records = self._records(url, await self._get_json("", url), records_of)
            except SourceError as exc:
                log.warning("feed query failed", extra={"url": url, "reason": exc.reason})
                errors.append(exc)
                continue
            loaded += 1
            offers += self._build_all("", records, to_raw)
        if errors and not loaded:
            raise errors[0]
        return offers

    def _records(self, url: str, payload: Any, records_of: Callable[[Any], Any]) -> list[Any]:
        try:
            records = records_of(payload)
        except (KeyError, TypeError) as exc:
            raise SourceError(self.name, "", "unexpected_payload") from exc
        if not isinstance(records, list):
            raise SourceError(self.name, "", "unexpected_payload")
        return records
