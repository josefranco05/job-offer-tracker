"""Ashby Posting API:
``GET api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true``.

Relevant job fields: ``id``, ``title``, ``jobUrl``, ``applyUrl``, ``location``,
``secondaryLocations[].location``, ``isRemote``, ``workplaceType`` (``Remote``/``Hybrid``/
``OnSite``), ``employmentType`` (``FullTime``/``PartTime``/``Contract``/``Intern``/
``Temporary``), ``descriptionHtml``, ``descriptionPlain``, ``publishedAt``, ``isListed``,
``compensation.{compensationTierSummary, summaryComponents[]}``.

The feed has no company name or domain; they come from seeds.yaml or the slug.
"""

from __future__ import annotations

from typing import Any, ClassVar
from urllib.parse import quote

from finder.sources.base import BaseAtsAdapter, BoardContext, SourceError, company_label
from schemas.normalize import join_locations, make_salary, parse_datetime
from schemas.offer import Offer, Salary
from schemas.posting import RawPosting

API = "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"

_EMPLOYMENT = {
    "FullTime": "full-time",
    "PartTime": "part-time",
    "Contract": "contractor",
    "Intern": "internship",
    "Temporary": "temporary",
}


def _salary(job: dict[str, Any]) -> Salary | None:
    comp = job.get("compensation") or {}
    components = comp.get("summaryComponents") or []
    salaries = [c for c in components if str(c.get("compensationType", "")).lower() == "salary"]
    for c in salaries:
        salary = make_salary(
            c.get("minValue"), c.get("maxValue"), c.get("currencyCode"), c.get("interval")
        )
        if salary is not None:
            return salary
    return None


def _remote_hint(job: dict[str, Any]) -> str | None:
    workplace = job.get("workplaceType")
    if isinstance(workplace, str) and workplace:
        return {"OnSite": "onsite"}.get(workplace, workplace)
    if job.get("isRemote") is True:
        return "remote"
    return None


def parse_job(job: dict[str, Any], context: BoardContext) -> RawPosting | None:
    if job.get("isListed") is False:
        return None
    secondary = [s.get("location") for s in job.get("secondaryLocations") or []]
    comp = job.get("compensation") or {}
    employment = job.get("employmentType")
    return RawPosting(
        url=job["jobUrl"],
        title=job["title"],
        company=company_label(context),
        description_html=job.get("descriptionHtml"),
        description_text=job.get("descriptionPlain"),
        apply_url=job.get("applyUrl"),
        location_raw=join_locations([job.get("location"), *secondary]),
        remote_hint=_remote_hint(job),
        employment_type=_EMPLOYMENT.get(str(employment), employment),
        salary=_salary(job),
        salary_text=comp.get("compensationTierSummary"),
        date_posted=parse_datetime(job.get("publishedAt")),
        company_domain=context.company_domain,
    )


class AshbyAdapter(BaseAtsAdapter):
    name: ClassVar[str] = "ashby"

    async def fetch_offers(self, slug: str, *, context: BoardContext | None = None) -> list[Offer]:
        context = context or BoardContext(slug=slug)
        payload = await self._get_json(slug, API.format(slug=quote(slug, safe="")))
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise SourceError(self.name, slug, "unexpected_payload")
        return self._build_all(slug, payload["jobs"], lambda job: parse_job(job, context))
