"""Greenhouse Job Board API: ``GET boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true``.

Relevant job fields: ``id``, ``title``, ``absolute_url``, ``location.name``, ``offices[]``,
``content`` (entity-escaped HTML), ``first_published`` / ``updated_at``, ``metadata[]``
(custom fields, sometimes employment type), ``company_name`` (newer responses).
"""

from __future__ import annotations

from typing import Any, ClassVar
from urllib.parse import quote

from finder.sources.base import BaseAtsAdapter, BoardContext, SourceError, company_label
from schemas.normalize import join_locations, parse_datetime, unescape_html
from schemas.offer import Offer
from schemas.posting import RawPosting

API = "https://boards-api.greenhouse.io/v1/boards/{slug}"


def _metadata_value(job: dict[str, Any], *needles: str) -> str | None:
    for item in job.get("metadata") or []:
        name = str(item.get("name") or "").lower()
        if any(n in name for n in needles):
            value = item.get("value")
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value if v)
            return str(value) if value else None
    return None


def parse_job(job: dict[str, Any], context: BoardContext, board_name: str | None) -> RawPosting:
    offices = job.get("offices") or []
    location = join_locations(
        [(job.get("location") or {}).get("name")]
        + [o.get("location") or o.get("name") for o in offices]
    )
    content = unescape_html(job.get("content"))
    return RawPosting(
        url=job["absolute_url"],
        title=job["title"],
        company=context.company or job.get("company_name") or board_name or company_label(context),
        description_html=content,
        apply_url=job["absolute_url"],  # Greenhouse applications live on the posting page
        location_raw=location,
        remote_hint=_metadata_value(job, "workplace", "remote"),
        employment_type=_metadata_value(job, "employment type", "time type", "commitment"),
        date_posted=parse_datetime(job.get("first_published")),
        company_domain=context.company_domain,
    )


class GreenhouseAdapter(BaseAtsAdapter):
    name: ClassVar[str] = "greenhouse"

    async def fetch_offers(self, slug: str, *, context: BoardContext | None = None) -> list[Offer]:
        context = context or BoardContext(slug=slug)
        base = API.format(slug=quote(slug, safe=""))
        payload = await self._get_json(slug, f"{base}/jobs?content=true")
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise SourceError(self.name, slug, "unexpected_payload")
        jobs: list[Any] = payload["jobs"]
        board_name = None
        needs_name = not context.company and not any(
            isinstance(j, dict) and j.get("company_name") for j in jobs
        )
        if jobs and needs_name:
            board_name = await self._board_name(slug, base)
        return self._build_all(slug, jobs, lambda job: parse_job(job, context, board_name))

    async def _board_name(self, slug: str, base: str) -> str | None:
        try:
            info = await self._get_json(slug, base)
        except SourceError:
            return None
        name = info.get("name") if isinstance(info, dict) else None
        return str(name) if name else None
