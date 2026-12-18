"""A job posting before normalization, as every source produces it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from schemas.offer import Salary


@dataclass
class RawPosting:
    """A posting's fields as its source gives them, before normalization: from an ATS API,
    a job feed or a web page. ``build_offer`` in finder turns one into an ``Offer``."""

    url: str
    title: str
    company: str
    description_html: str | None = None
    description_text: str | None = None
    apply_url: str | None = None
    location_raw: str | None = None
    remote_hint: str | None = None
    employment_type: str | None = None
    salary: Salary | None = None
    salary_text: str | None = None
    date_posted: datetime | None = None
    company_domain: str | None = None
