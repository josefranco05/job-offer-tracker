"""schema.org ``JobPosting`` in microdata, and OpenGraph tags as a last structured resort
(finder/CLAUDE.md §7.5.3)."""

from __future__ import annotations

import logging
import re
from typing import Any

from extruct.w3cmicrodata import MicrodataExtractor

from web.extract.jsonld import StructuredPosting, parse_job_posting
from web.page import Page

log = logging.getLogger(__name__)


def _flatten(value: Any) -> Any:
    """extruct's ``{"type": …, "properties": {…}}`` → the JSON-LD shape."""
    if isinstance(value, list):
        return [_flatten(v) for v in value]
    if isinstance(value, dict) and "properties" in value:
        properties = {k: _flatten(v) for k, v in value["properties"].items()}
        return {"@type": value.get("type")} | properties
    return value


def extract_microdata(page: Page) -> list[StructuredPosting]:
    if "schema.org/JobPosting" not in page.html:  # parsing is slow; most pages have none
        return []
    try:
        items = MicrodataExtractor(nested=True).extract(page.html, base_url=page.url)
    except Exception as exc:  # extruct raises whatever lxml does on broken markup
        log.warning(
            "skip", extra={"reason": "malformed_microdata", "url": page.url, "error": repr(exc)}
        )
        return []
    return [
        parse_job_posting(_flatten(item), page.url)
        for item in items
        if "JobPosting" in str(item.get("type"))
    ]


_SEPARATOR = re.compile("\\s+[|\u2013\u2014\u00b7-]\\s+|\\s+(?:at|@)\\s+(?=[A-Z])")
MAX_TITLE_CHARS = 140


def page_title(page: Page, company: str | None) -> str | None:
    """Job title of a posting page: its only ``<h1>``, else ``og:title`` without the site's name."""
    if len(page.headings) == 1 and len(page.headings[0]) <= MAX_TITLE_CHARS:
        return page.headings[0]
    raw = page.meta("og:title") or page.title
    names = {n.casefold() for n in (company, page.meta("og:site_name")) if n}
    parts = [p.strip() for p in _SEPARATOR.split(raw) if p.strip()]
    kept = [p for p in parts if p.casefold() not in names]
    title = kept[0] if kept else ""
    return title if 0 < len(title) <= MAX_TITLE_CHARS else None
