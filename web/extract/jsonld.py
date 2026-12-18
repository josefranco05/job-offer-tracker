"""schema.org ``JobPosting`` in JSON-LD (finder/CLAUDE.md §7.5.2).

Handles arrays, ``@graph`` and nesting (``mainEntity``, ``itemListElement``), and the malformed JSON
real pages have: raw line breaks, trailing commas, comments, HTML entities. The mapping from a
``JobPosting`` to our fields is shared with the microdata extractor.
"""

from __future__ import annotations

import html
import json
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urljoin

from schemas.normalize import join_locations, make_salary, normalize_domain, parse_datetime
from schemas.offer import Salary
from schemas.posting import RawPosting
from web.page import Page

log = logging.getLogger(__name__)

MAX_DEPTH = 8


@dataclass(frozen=True)
class StructuredLocation:
    """Location data of a schema.org ``JobPosting``, for eligibility."""

    telecommute: bool  # jobLocationType == "TELECOMMUTE"
    applicant_locations: tuple[str, ...] = ()  # applicantLocationRequirements names


@dataclass(frozen=True)
class StructuredPosting:
    """One ``JobPosting``. ``raw.company`` may be empty: the cascade fills it from the site."""

    raw: RawPosting
    location: StructuredLocation
    valid_through: datetime | None

    def expired(self, now: datetime) -> bool:
        """With a day of grace: it's often a bare date, in some other time zone."""
        return self.valid_through is not None and self.valid_through + timedelta(days=1) < now


# --- Reading JSON-LD ----------------------------------------------------------------------

_COMMENT_WRAPPER = re.compile(r"^\s*(?:<!--|//\s*<!\[CDATA\[|/\*\s*<!\[CDATA\[\s*\*/|<!\[CDATA\[)")
_COMMENT_END = re.compile(r"(?:-->|//\s*\]\]>|/\*\s*\]\]>\s*\*/|\]\]>)\s*;?\s*$")
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")
_LINE_COMMENT = re.compile(r"^\s*//.*$", re.MULTILINE)


def lenient_loads(text: str) -> Any:
    """``json.loads`` that forgives common mistakes. ``None`` when nothing helps."""
    cleaned = _COMMENT_END.sub("", _COMMENT_WRAPPER.sub("", text)).strip().rstrip(";")
    for attempt in (
        cleaned,
        _TRAILING_COMMA.sub(r"\1", _LINE_COMMENT.sub("", cleaned)),
        _TRAILING_COMMA.sub(r"\1", html.unescape(cleaned)),
    ):
        try:
            # strict=False: raw line breaks inside strings are the most common mistake.
            return json.loads(attempt, strict=False)
        except ValueError, RecursionError:
            continue
    return None


def _types(node: dict[str, Any]) -> set[str]:
    kinds = node.get("@type") or node.get("type") or []
    kinds = kinds if isinstance(kinds, list) else [kinds]
    return {str(k).rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1] for k in kinds}


def _walk(node: Any, depth: int = 0) -> Iterator[dict[str, Any]]:
    if depth > MAX_DEPTH:
        return
    if isinstance(node, list):
        for item in node:
            yield from _walk(item, depth + 1)
    elif isinstance(node, dict):
        if "JobPosting" in _types(node):
            yield node
            return
        for value in node.values():
            if isinstance(value, dict | list):
                yield from _walk(value, depth + 1)


def find_job_postings(page: Page) -> list[dict[str, Any]]:
    postings: list[dict[str, Any]] = []
    for node in page.tree.css('script[type*="ld+json"]'):
        text = node.text(deep=True)
        if "JobPosting" not in text:
            continue
        data = lenient_loads(text)
        if data is None:
            log.warning("skip", extra={"reason": "malformed_jsonld", "url": page.url})
            continue
        postings += _walk(data)
    return postings


# --- JobPosting → RawPosting --------------------------------------------------------------


def _list(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]


def _text(value: Any) -> str | None:
    """Text of a field that may be a string, a number, ``{"@value": …}`` or a list of those."""
    for item in _list(value):
        found = item.get("@value") or item.get("name") if isinstance(item, dict) else item
        if isinstance(found, str | int | float) and str(found).strip():
            return html.unescape(str(found)).strip()
    return None


def _place(value: Any) -> str | None:
    """``Place``, ``PostalAddress``, ``Country`` or plain text → "Bogotá, Colombia"."""
    if not isinstance(value, dict):
        return _text(value)
    address = value.get("address", value)
    if isinstance(address, list):
        address = address[0] if address else None
    if not isinstance(address, dict):
        return _text(address) or _text(value.get("name"))
    parts = [_text(address.get(k)) for k in ("addressLocality", "addressRegion", "addressCountry")]
    named = list(dict.fromkeys(p for p in parts if p and p.lower() not in ("n/a", "none", "null")))
    return ", ".join(named) or _text(address.get("name")) or _text(value.get("name"))


def _places(value: Any) -> list[str]:
    places = [_place(v) for v in _list(value)]
    return list(dict.fromkeys(p for p in places if p))


def _salary(value: Any) -> Salary | None:
    for item in _list(value):
        if not isinstance(item, dict):
            continue
        amount = item.get("value")
        currency = _text(item.get("currency"))
        if isinstance(amount, list):
            amount = amount[0] if amount else None
        if not isinstance(amount, dict):
            amount = {"value": amount, "unitText": item.get("unitText")} | {
                k: item.get(k) for k in ("minValue", "maxValue")
            }
        exact = amount.get("value")
        salary = make_salary(
            amount.get("minValue") or exact,
            amount.get("maxValue") or exact,
            currency or _text(amount.get("currency")),
            _text(amount.get("unitText")),
        )
        if salary is not None:
            return salary
    return None


def parse_job_posting(item: dict[str, Any], page_url: str) -> StructuredPosting:
    organization = next(iter(_list(item.get("hiringOrganization"))), None)
    website = None
    if isinstance(organization, dict):
        website = _text(organization.get("sameAs")) or _text(organization.get("url"))
    remote = any(str(t).upper() == "TELECOMMUTE" for t in _list(item.get("jobLocationType")))
    applicants = _places(item.get("applicantLocationRequirements"))
    offices = _places(item.get("jobLocation"))
    url = _text(item.get("url")) or ""
    return StructuredPosting(
        raw=RawPosting(
            url=urljoin(page_url, url) if url else page_url,
            title=_text(item.get("title")) or _text(item.get("name")) or "",
            company=_text(organization) or "",
            company_domain=normalize_domain(website),
            description_html=_text(item.get("description")),
            location_raw=join_locations(applicants if remote and applicants else offices),
            remote_hint="remote" if remote else None,
            employment_type=", ".join(str(t) for t in _list(item.get("employmentType"))) or None,
            salary=_salary(item.get("baseSalary")) or _salary(item.get("estimatedSalary")),
            date_posted=parse_datetime(_text(item.get("datePosted"))),
        ),
        location=StructuredLocation(telecommute=remote, applicant_locations=tuple(applicants)),
        valid_through=parse_datetime(_text(item.get("validThrough"))),
    )


def extract_jsonld(page: Page) -> list[StructuredPosting]:
    return [parse_job_posting(item, page.url) for item in find_job_postings(page)]
