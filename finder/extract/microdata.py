"""schema.org ``JobPosting`` in microdata, and OpenGraph tags as a last structured resort
(CLAUDE.md §7.5.3)."""

from __future__ import annotations

import logging
import re
from typing import Any

from extruct.w3cmicrodata import MicrodataExtractor

from finder.crawl.page import Page
from finder.eligibility.geo import find_places, fold
from finder.extract.jsonld import StructuredPosting, parse_job_posting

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
MAX_LOCATION_CHARS = 90
_LOCATION_LABEL = re.compile(r"^(?:job )?(?:locations?|ubicacion|lugar(?: de trabajo)?)\s*:?\s*$")
_WORKPLACE = re.compile(r"\b(?:remote|remoto|remota|hybrid|hibrido|on-?site|presencial|anywhere)\b")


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


def _says_where(text: str) -> bool:
    if not 0 < len(text) <= MAX_LOCATION_CHARS:
        return False
    return bool(_WORKPLACE.search(fold(text)) or find_places(text, field=True))


def page_location(page: Page, title: str, link_text: str | None) -> str | None:
    """Location of a posting whose markup has none: what a listing shows next to the title, or the
    short lines under the title on the page ("Remote, U.S."), which article extraction drops."""
    beside = " ".join((link_text or "").split())
    if beside.casefold().startswith(title.casefold()):
        beside = beside[len(title) :].strip(" -|,()\u2013\u2014\u00b7")
        if _says_where(beside):
            return beside
    lines = [line for line in page.visible_text.splitlines() if line]
    for start, line in enumerate(lines):
        if not line.casefold().endswith(title.casefold()):
            continue
        labelled = False
        for below in lines[start + 1 : start + 9]:
            text = below.removeprefix("- ")
            if len(text) > MAX_LOCATION_CHARS:
                break
            if _LOCATION_LABEL.match(fold(text)):
                labelled = True
            elif labelled or _says_where(text):
                return text
    return None
