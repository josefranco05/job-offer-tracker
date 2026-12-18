"""Read the PDF back the way an ATS would and check that nothing got lost (tailor/CLAUDE.md §7)."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Any

import pypdf

from tailor.text import squash

# Dates must sit next to their role: the date range starts within this many characters of the
# company name in the extracted text (they share one line in the template).
DATE_DISTANCE = 120
_GARBLED = re.compile(r"[\ufffd\ue000-\uf8ff\ufb00-\ufb06\x00-\x08\x0b\x0c\x0e-\x1f]|\(cid:\d+\)")


@dataclass(frozen=True)
class Expected:
    """What must survive extraction, taken from the document that was rendered."""

    name: str
    email: str
    headings: list[str]
    companies: list[str]
    role_dates: list[tuple[str, str]]  # (company, date range)
    keywords: list[str]
    max_pages: int

    @classmethod
    def from_document(
        cls, document: dict[str, Any], keywords: list[str], max_pages: int
    ) -> Expected:
        headings = document["headings"]
        present = [
            headings[key]
            for key in (
                "summary",
                "skills",
                "experience",
                "projects",
                "education",
                "certifications",
            )
            if document[key if key != "experience" else "roles"]
        ]
        if document["languages"]:
            present.append(headings["languages"])
        email = next(
            (part for line in document["contact"] for part in line.split(" | ") if "@" in part), ""
        )
        roles = document["roles"]
        return cls(
            name=document["name"],
            email=email,
            headings=present,
            companies=[r["company"] for r in roles],
            role_dates=[(r["company"], r["dates"]) for r in roles],
            keywords=keywords,
            max_pages=max_pages,
        )


@dataclass
class AtsReport:
    pages: int
    problems: list[str] = field(default_factory=list)
    keywords_found: list[str] = field(default_factory=list)
    keywords_missing: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def extract_text(pdf: bytes) -> tuple[str, int]:
    reader = pypdf.PdfReader(io.BytesIO(pdf))
    return "\n".join(page.extract_text() or "" for page in reader.pages), len(reader.pages)


def check_pdf(pdf: bytes, expected: Expected) -> AtsReport:
    raw, pages = extract_text(pdf)
    text = squash(raw)
    report = AtsReport(pages=pages)
    problems = report.problems
    if pages > expected.max_pages:
        problems.append(f"{pages} pages, limit is {expected.max_pages}")
    if garbled := sorted({m.group() for m in _GARBLED.finditer(raw)}):
        problems.append(f"garbled characters in the extracted text: {garbled!r}")
    for label, value in (("name", expected.name), ("email", expected.email)):
        if value and squash(value) not in text:
            problems.append(f"{label} not found in the extracted text")
    problems += [
        f"section heading {heading!r} not found"
        for heading in expected.headings
        if squash(heading) not in text
    ]
    problems += [
        f"company {company!r} not found"
        for company in expected.companies
        if squash(company) not in text
    ]
    for company, dates in expected.role_dates:
        if squash(company) in text and not _near(text, squash(company), squash(dates)):
            problems.append(f"dates {dates!r} are not next to {company!r}")
    for keyword in expected.keywords:
        target = (
            report.keywords_found
            if _contains_word(text, squash(keyword))
            else report.keywords_missing
        )
        target.append(keyword)
    return report


def _near(text: str, anchor: str, other: str) -> bool:
    anchors = [m.start() for m in re.finditer(re.escape(anchor), text)]
    others = [m.start() for m in re.finditer(re.escape(other), text)]
    return any(abs(a - o) <= DATE_DISTANCE for a in anchors for o in others)


def _contains_word(text: str, term: str) -> bool:
    return (
        bool(term) and re.search(rf"(?<![0-9a-z]){re.escape(term)}(?![0-9a-z])", text) is not None
    )
