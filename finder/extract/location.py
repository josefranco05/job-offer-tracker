"""Where a posting says candidates may work, when its markup doesn't say."""

from __future__ import annotations

import re

from common.text import fold
from finder.eligibility.geo import find_places
from web.page import Page

MAX_LOCATION_CHARS = 90
_LOCATION_LABEL = re.compile(r"^(?:job )?(?:locations?|ubicacion|lugar(?: de trabajo)?)\s*:?\s*$")
_WORKPLACE = re.compile(r"\b(?:remote|remoto|remota|hybrid|hibrido|on-?site|presencial|anywhere)\b")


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
