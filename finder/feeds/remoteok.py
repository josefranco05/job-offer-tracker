"""Remote OK: ``GET remoteok.com/api``, the ~100 newest jobs of every kind.

The first element is a legal notice. Job fields: ``url``, ``position``, ``company``, ``location``
("US Only", "Latin America", often empty), ``description`` (HTML), ``date``, ``salary_min``/
``salary_max`` (USD per year, 0 when unknown).
"""

from __future__ import annotations

from typing import Any, ClassVar

from finder.feeds.base import BaseFeed
from finder.models.offer import Offer
from finder.normalize import join_locations, make_salary, parse_datetime
from finder.sources.base import RawPosting

API = "https://remoteok.com/api"


def parse_job(job: dict[str, Any]) -> RawPosting | None:
    if "position" not in job:  # the legal notice
        return None
    return RawPosting(
        url=job["url"],
        title=job["position"],
        company=job["company"],
        description_html=job.get("description"),
        apply_url=job.get("apply_url"),
        location_raw=join_locations([job.get("location")]),
        remote_hint="remote",
        salary=make_salary(
            job.get("salary_min") or None, job.get("salary_max") or None, "USD", "year"
        ),
        date_posted=parse_datetime(job.get("date")),
    )


class RemoteOkFeed(BaseFeed):
    name: ClassVar[str] = "remoteok"

    async def fetch_offers(self) -> list[Offer]:
        return await self._collect([API], lambda p: p, parse_job)
