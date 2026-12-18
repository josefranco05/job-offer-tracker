"""We Work Remotely RSS: ``GET weworkremotely.com/categories/{category}.rss``.

Relevant item tags: ``title`` ("Company: Job title"), ``region`` ("Anywhere in the World", "USA
Only"; ``country`` is the company's), ``type``, ``description`` (HTML), ``pubDate``, ``guid``.
"""

from __future__ import annotations

import logging
import re
from email.utils import parsedate_to_datetime
from typing import ClassVar
from urllib.parse import quote
from xml.etree import ElementTree

from finder.eligibility.geo import find_places
from finder.feeds.base import BaseFeed
from finder.feeds.config import WeWorkRemotelyConfig
from finder.sources.base import Clock, SourceError
from schemas.normalize import html_to_text, join_locations
from schemas.offer import Offer
from schemas.posting import RawPosting
from web.fetch.fetcher import Fetcher

log = logging.getLogger(__name__)

FEED = "https://weworkremotely.com/categories/{category}.rss"


_HEADQUARTERS = re.compile(r"^Headquarters:[ \t]*(.+)$", re.MULTILINE)


def _location(region: str | None, description: str | None) -> str | None:
    """DECISION: postings imported from an ATS say "Anywhere in the World" by default and carry the
    job's real location in the "Headquarters" line ("Remote, Canada"). A line that says "remote" is
    such a location and wins; otherwise it's just an address."""
    line = _HEADQUARTERS.search(html_to_text(description))
    if line and "remote" in line.group(1).lower() and find_places(line.group(1), field=True):
        return join_locations([line.group(1)])
    return join_locations([region])


def parse_item(item: ElementTree.Element) -> RawPosting:
    company, separator, title = item.findtext("title", "").partition(":")
    if not separator:
        raise ValueError("title has no company")
    url = item.findtext("guid") or item.findtext("link") or ""
    if not url.startswith("http"):
        raise ValueError("item has no link")
    published = item.findtext("pubDate")
    return RawPosting(
        url=url,
        title=title,
        company=company,
        description_html=item.findtext("description"),
        apply_url=url,
        location_raw=_location(item.findtext("region"), item.findtext("description")),
        remote_hint="remote",
        employment_type=item.findtext("type"),
        date_posted=parsedate_to_datetime(published) if published else None,
    )


class WeWorkRemotelyFeed(BaseFeed):
    name: ClassVar[str] = "weworkremotely"

    def __init__(
        self, fetcher: Fetcher, config: WeWorkRemotelyConfig, *, clock: Clock | None = None
    ) -> None:
        super().__init__(fetcher, clock=clock)
        self._config = config

    async def fetch_offers(self) -> list[Offer]:
        offers: list[Offer] = []
        errors: list[SourceError] = []
        for category in self._config.categories:
            try:
                items = await self._items(FEED.format(category=quote(category, safe="")))
            except SourceError as exc:
                log.warning("feed query failed", extra={"url": category, "reason": exc.reason})
                errors.append(exc)
                continue
            offers += self._build_all("", items, parse_item)
        if errors and len(errors) == len(self._config.categories):
            raise errors[0]
        return offers

    async def _items(self, url: str) -> list[ElementTree.Element]:
        response = await self._get("", url, accept="application/rss+xml")
        try:
            return ElementTree.fromstring(response.content).findall("./channel/item")
        except ElementTree.ParseError as exc:
            raise SourceError(self.name, "", "invalid_xml") from exc
