"""What an offer asks for, as the tailor's analysis step reads it (tailor/CLAUDE.md §6.1).

Shared because the scorer will rank offers from the same analysis.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Language = Literal["en", "es"]
RequirementKind = Literal["must", "nice"]


class Requirement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="Short ID such as r1, r2, ...")
    text: str = Field(description="The requirement, copied verbatim from the posting.")
    kind: RequirementKind
    skills: list[str] = Field(
        default_factory=list,
        description="Technologies or skills it names, as the posting writes them.",
    )


class OfferAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    seniority: str | None = None
    language: Language = Field(description="Language the posting is written in.")
    domain: str | None = Field(default=None, description="Business domain, e.g. fintech.")
    requirements: list[Requirement] = Field(default_factory=list)
    keywords: list[str] = Field(
        default_factory=list, description="Terms an ATS would match on, as the posting writes them."
    )
