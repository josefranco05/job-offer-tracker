"""Get on Board (LATAM-focused): ``GET getonbrd.com/api/v0/categories/{category}/jobs``.

Relevant ``attributes``: ``title``, ``description``/``functions``/``desirable``/``benefits``/
``projects`` (HTML, each with an optional ``*_headline``), ``remote_modality``
(``fully_remote``/``remote_local``/``hybrid``/``no_remote``), ``countries[]``, ``min_salary``/
``max_salary`` (gross USD per month), ``published_at`` (epoch seconds), and the expanded relations
``company``, ``location_cities``, ``location_tenants`` (countries), ``location_regions``.
"""

from __future__ import annotations

import json
from html import escape
from typing import Any, ClassVar
from urllib.parse import quote, urlencode

from finder.feeds.base import BaseFeed
from finder.feeds.config import GetOnBoardConfig
from finder.sources.base import Clock, SourceError
from schemas.normalize import join_locations, make_salary, parse_datetime
from schemas.offer import Offer
from schemas.posting import RawPosting
from web.fetch.fetcher import Fetcher

API = "https://www.getonbrd.com/api/v0/categories/{category}/jobs"
PER_PAGE = 100
_EXPAND = ["company", "location_cities", "location_tenants", "location_regions", "modality"]
_SECTIONS = ("projects", "functions", "description", "desirable", "benefits")
_REMOTE_HINT = {
    "fully_remote": "remote",
    "remote_local": "remote",
    "hybrid": "hybrid",
    "no_remote": "onsite",
    "temporarily_remote": "onsite",
}


def _names(attributes: dict[str, Any], relation: str) -> list[str]:
    data = (attributes.get(relation) or {}).get("data") or []
    items = data if isinstance(data, list) else [data]
    names = [(item.get("attributes") or {}).get("name") for item in items]
    return [str(n) for n in names if n]


def _location(a: dict[str, Any]) -> str | None:
    if a.get("remote_modality") == "fully_remote":
        # The posting page says: "Candidates can reside anywhere in the world".
        return "Anywhere in the world"
    if a.get("remote_modality") == "remote_local":
        places = [*_names(a, "location_tenants"), *_names(a, "location_regions")]
        return join_locations(places) or "Remote"
    return join_locations([*_names(a, "location_cities"), *(a.get("countries") or [])])


def parse_job(job: dict[str, Any]) -> RawPosting:
    a = job["attributes"]
    html = "\n".join(
        (f"<h3>{escape(str(a[f'{s}_headline']))}</h3>" if a.get(f"{s}_headline") else "") + a[s]
        for s in _SECTIONS
        if a.get(s)
    )
    return RawPosting(
        url=job["links"]["public_url"],
        title=a["title"],
        company=a["company"]["data"]["attributes"]["name"],
        description_html=html or None,
        apply_url=job["links"]["public_url"],
        location_raw=_location(a),
        remote_hint=_REMOTE_HINT.get(str(a.get("remote_modality"))),
        employment_type=next(iter(_names(a, "modality")), None),
        salary=make_salary(a.get("min_salary"), a.get("max_salary"), "USD", "month"),
        date_posted=parse_datetime(a["published_at"] * 1000) if a.get("published_at") else None,
    )


class GetOnBoardFeed(BaseFeed):
    name: ClassVar[str] = "getonbrd"

    def __init__(
        self, fetcher: Fetcher, config: GetOnBoardConfig, *, clock: Clock | None = None
    ) -> None:
        super().__init__(fetcher, clock=clock)
        self._config = config

    async def fetch_offers(self) -> list[Offer]:
        offers: list[Offer] = []
        errors: list[SourceError] = []
        for category in self._config.categories:
            try:
                offers += await self._category(category)
            except SourceError as exc:
                errors.append(exc)
        if errors and not offers:
            raise errors[0]
        return offers

    async def _category(self, category: str) -> list[Offer]:
        offers: list[Offer] = []
        page = last = 1
        while page <= min(last, self._config.max_pages):
            query = urlencode({"per_page": PER_PAGE, "page": page, "expand": json.dumps(_EXPAND)})
            url = f"{API.format(category=quote(category, safe=''))}?{query}"

            def records(payload: Any) -> Any:
                nonlocal last
                last = int(payload["meta"]["total_pages"])
                return payload["data"]

            try:
                offers += await self._collect([url], records, parse_job)
            except SourceError:
                if not offers:
                    raise
                break  # keep the pages already loaded; the failure was logged
            page += 1
        return offers
