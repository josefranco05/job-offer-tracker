"""Structured job postings on a page: JSON-LD first, else microdata."""

from __future__ import annotations

from schemas.offer import ExtractionMethod
from web.extract.jsonld import StructuredPosting, extract_jsonld
from web.extract.microdata import extract_microdata
from web.page import Page


def structured_postings(page: Page) -> tuple[ExtractionMethod, list[StructuredPosting]]:
    if found := extract_jsonld(page):
        return "jsonld", found
    return "microdata", extract_microdata(page)
