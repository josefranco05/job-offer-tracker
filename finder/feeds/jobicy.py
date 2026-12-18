"""Jobicy: ``GET jobicy.com/api/jobs?count=100&industry=...&geo=...`` (last 7 days of postings).

Relevant fields: ``url``, ``jobTitle``, ``companyName``, ``jobGeo`` (comma-separated places),
``jobType[]``, ``jobDescription`` (HTML), ``pubDate``, ``salaryMin``/``salaryMax``/
``salaryCurrency``/``salaryPeriod``. ``geo=latam`` includes jobs open to "Anywhere".
"""

from __future__ import annotations

from typing import Any, ClassVar
from urllib.parse import urlencode

from finder.feeds.base import BaseFeed
from finder.feeds.config import JobicyConfig
from finder.sources.base import Clock
from schemas.normalize import join_locations, make_salary, parse_datetime
from schemas.offer import Offer
from schemas.posting import RawPosting
from web.fetch.fetcher import Fetcher

API = "https://jobicy.com/api/jobs"


def parse_job(job: dict[str, Any]) -> RawPosting:
    return RawPosting(
        url=job["url"],
        title=job["jobTitle"],
        company=job["companyName"],
        description_html=job.get("jobDescription"),
        apply_url=job["url"],
        location_raw=join_locations(str(job.get("jobGeo") or "").split(",")),
        remote_hint="remote",
        employment_type=", ".join(job.get("jobType") or []) or None,
        salary=make_salary(
            job.get("salaryMin"),
            job.get("salaryMax"),
            job.get("salaryCurrency"),
            job.get("salaryPeriod"),
        ),
        date_posted=parse_datetime(job.get("pubDate")),
    )


class JobicyFeed(BaseFeed):
    name: ClassVar[str] = "jobicy"

    def __init__(
        self, fetcher: Fetcher, config: JobicyConfig, *, clock: Clock | None = None
    ) -> None:
        super().__init__(fetcher, clock=clock)
        self._config = config

    async def fetch_offers(self) -> list[Offer]:
        urls = [
            f"{API}?{urlencode({'count': 100} | s.model_dump(exclude_none=True))}"
            for s in self._config.searches
        ]
        return await self._collect(urls, lambda p: p["jobs"], parse_job)
