"""Lever Postings API: ``GET api.lever.co/v0/postings/{slug}?mode=json``.

Relevant posting fields: ``id``, ``text`` (title), ``hostedUrl``, ``applyUrl``,
``categories.{location, allLocations, commitment}``, ``workplaceType``
(``remote``/``hybrid``/``on-site``/``unspecified``), ``description`` (HTML), ``lists[]``
(``{text, content}`` sections), ``additional`` (HTML), ``createdAt`` (epoch ms),
``salaryRange.{min, max, currency, interval}``, ``salaryDescriptionPlain``.

The feed has no company name or domain; they come from seeds.yaml or the slug.
"""

from __future__ import annotations

from html import escape
from typing import Any, ClassVar
from urllib.parse import quote

from finder.sources.base import BaseAtsAdapter, BoardContext, SourceError, company_label
from schemas.normalize import join_locations, make_salary, parse_datetime
from schemas.offer import Offer
from schemas.posting import RawPosting

API = "https://api.lever.co/v0/postings/{slug}?mode=json"


def _description_html(posting: dict[str, Any]) -> str | None:
    parts: list[str] = []
    if posting.get("description"):
        parts.append(str(posting["description"]))
    for section in posting.get("lists") or []:
        heading = section.get("text")
        if heading:
            parts.append(f"<h3>{escape(str(heading))}</h3>")
        if section.get("content"):
            parts.append(f"<ul>{section['content']}</ul>")
    if posting.get("additional"):
        parts.append(str(posting["additional"]))
    return "\n".join(parts) or None


def parse_posting(posting: dict[str, Any], context: BoardContext) -> RawPosting:
    categories = posting.get("categories") or {}
    all_locations = categories.get("allLocations") or []
    salary_range = posting.get("salaryRange") or {}
    salary = (
        make_salary(
            salary_range.get("min"),
            salary_range.get("max"),
            salary_range.get("currency"),
            salary_range.get("interval"),
        )
        if salary_range
        else None
    )
    return RawPosting(
        url=posting["hostedUrl"],
        title=posting["text"],
        company=company_label(context),
        description_html=_description_html(posting),
        apply_url=posting.get("applyUrl"),
        location_raw=join_locations([categories.get("location"), *all_locations]),
        remote_hint=posting.get("workplaceType"),
        employment_type=categories.get("commitment"),
        salary=salary,
        salary_text=posting.get("salaryDescriptionPlain"),
        date_posted=parse_datetime(posting.get("createdAt")),
        company_domain=context.company_domain,
    )


class LeverAdapter(BaseAtsAdapter):
    name: ClassVar[str] = "lever"

    async def fetch_offers(self, slug: str, *, context: BoardContext | None = None) -> list[Offer]:
        context = context or BoardContext(slug=slug)
        payload = await self._get_json(slug, API.format(slug=quote(slug, safe="")))
        if not isinstance(payload, list):
            raise SourceError(self.name, slug, "unexpected_payload")
        return self._build_all(slug, payload, lambda p: parse_posting(p, context))
