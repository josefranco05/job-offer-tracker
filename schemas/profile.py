"""The owner's master profile: a database of facts, not a CV (tailor/CLAUDE.md §5).

Read by the tailor now and the scorer later. These models only check shape; the rules that span
several entries (unique IDs, known skill references, dates in order, numbers matching metrics) are
in ``candidate.profile.check_profile`` so that every problem is reported at once.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

SkillCategory = Literal[
    "language", "framework", "cloud", "data", "devops", "ai", "practice", "tool"
]
SkillLevel = Literal["expert", "advanced", "working", "familiar"]
# Ordered weakest → strongest: a CV verb may not claim more than the facts it cites (§6.4).
Scope = Literal["contributed", "built", "owned", "led"]
SCOPE_RANK: dict[str, int] = {"contributed": 0, "built": 1, "owned": 2, "led": 3}

ID_PATTERN = re.compile(r"^[a-z0-9-]+$")
_YEAR_MONTH = re.compile(r"^(\d{4})(?:-(\d{2}))?$")


def _as_text(value: object) -> object:
    # YAML reads `2019` as an int; dates are strings here.
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else value


# "2022-03" or "2022". Whether it's a real month and in order is checked by the profile checks.
YearMonth = Annotated[str, BeforeValidator(_as_text), Field(pattern=r"^\d{4}(-\d{2})?$")]


def parse_year_month(value: str) -> tuple[int, int]:
    """``(year, month)``; a bare year counts as January. Raises ``ValueError``."""
    match = _YEAR_MONTH.match(value)
    if match is None:
        raise ValueError(f"not a YYYY-MM date: {value!r}")
    year, month = int(match[1]), int(match[2] or 1)
    if not 1 <= month <= 12:  # noqa: PLR2004
        raise ValueError(f"month out of range: {value!r}")
    return year, month


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Link(_Strict):
    label: str
    url: str


class SpokenLanguage(_Strict):
    name: str
    level: str


class Person(_Strict):
    """Contact details are added at render time; they never go to the LLM (§2 rule 5)."""

    name: str = Field(min_length=1)
    headline: str
    location: str
    remote: bool = True
    email: str = Field(min_length=3)
    phone: str | None = None
    links: list[Link] = Field(default_factory=list)
    work_authorization: str | None = None
    languages: list[SpokenLanguage] = Field(default_factory=list)


class Summary(_Strict):
    id: str
    text: str
    management: bool = False  # only for management offers
    tags: list[str] = Field(default_factory=list)


class Skill(_Strict):
    id: str
    name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    category: SkillCategory
    level: SkillLevel
    years: float | None = Field(default=None, ge=0)


class Fact(_Strict):
    id: str
    text: str = Field(min_length=1)
    skills: list[str] = Field(default_factory=list)  # skill IDs
    metrics: list[str] = Field(default_factory=list)  # every number in `text`, as written
    scope: Scope
    tags: list[str] = Field(default_factory=list)


class Experience(_Strict):
    id: str
    company: str = Field(min_length=1)
    title: str = Field(min_length=1)
    titles_alt: list[str] = Field(default_factory=list)
    start: YearMonth
    end: YearMonth | None = None  # null: current role
    # A management role: for other offers it's left out, and the role named here runs to its end.
    folds_into: str | None = None
    location: str
    industry: str | None = None
    context: str | None = None
    facts: list[Fact] = Field(default_factory=list)


class Project(_Strict):
    id: str
    name: str = Field(min_length=1)
    url: str | None = None
    facts: list[Fact] = Field(default_factory=list)


class Education(_Strict):
    id: str
    school: str
    degree: str
    start: YearMonth
    end: YearMonth | None = None


class Certification(_Strict):
    id: str
    name: str
    issuer: str
    date: YearMonth


class MasterProfile(_Strict):
    person: Person
    summaries: list[Summary] = Field(default_factory=list)
    skills: list[Skill] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    certifications: list[Certification] = Field(default_factory=list)
