"""Himalayas: ``GET himalayas.app/jobs/api/search?country=CO&q=...`` (docs: himalayas.app/api).

Relevant fields: ``title``, ``companyName``, ``guid`` (page URL), ``applicationLink``,
``locationRestrictions[]`` (country names), ``description`` (HTML), ``pubDate`` (epoch seconds),
``minSalary``/``maxSalary``/``currency``/``salaryPeriod``, ``employmentType``.

Search returns 20 jobs a page and robots.txt disallows ``&page=`` under ``/jobs``, so several
narrow queries, newest first, are used instead of paging.
"""

from __future__ import annotations

from typing import Any, ClassVar
from urllib.parse import urlencode

from finder.feeds.base import BaseFeed
from finder.feeds.config import HimalayasConfig
from finder.sources.base import Clock
from schemas.normalize import join_locations, make_salary, parse_datetime
from schemas.offer import Offer
from schemas.posting import RawPosting
from web.fetch.fetcher import Fetcher

API = "https://himalayas.app/jobs/api/search"


def parse_job(job: dict[str, Any]) -> RawPosting:
    return RawPosting(
        url=job["guid"],
        title=job["title"],
        company=job["companyName"],
        description_html=job.get("description"),
        apply_url=job.get("applicationLink"),  # their terms: use it unchanged
        # API docs: "A job is open to a country when locationRestrictions is empty or includes
        # that country".
        location_raw=join_locations(job.get("locationRestrictions") or []) or "Worldwide",
        remote_hint="remote",
        employment_type=job.get("employmentType"),
        salary=make_salary(
            job.get("minSalary"), job.get("maxSalary"), job.get("currency"), job.get("salaryPeriod")
        ),
        date_posted=parse_datetime(job["pubDate"] * 1000) if job.get("pubDate") else None,
    )


class HimalayasFeed(BaseFeed):
    name: ClassVar[str] = "himalayas"

    def __init__(
        self, fetcher: Fetcher, config: HimalayasConfig, *, clock: Clock | None = None
    ) -> None:
        super().__init__(fetcher, clock=clock)
        self._config = config

    async def fetch_offers(self) -> list[Offer]:
        base = {"country": self._config.country, "sort": "recent", "ai_training": "hide"}
        urls = [
            f"{API}?{urlencode(base | extra | {'q': query})}"
            for query in self._config.queries
            # Worldwide jobs can crowd out the ones that name the country; ask for those first.
            for extra in ({"exclude_worldwide": "true"}, {})
        ]
        return await self._collect(urls, lambda p: p["jobs"], parse_job)
