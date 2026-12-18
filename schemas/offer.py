"""Normalized offer schema (finder/CLAUDE.md §6), read by every component."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

SalaryPeriod = Literal["hour", "month", "year"]
Verdict = Literal["eligible", "ineligible", "unknown"]
EligibilityMethod = Literal["structured", "ats", "rules", "llm"]
SourceType = Literal["ats_api", "feed", "crawl"]
RemoteType = Literal["remote", "hybrid", "onsite", "unknown"]
OfferStatus = Literal["open", "closed"]
ExtractionMethod = Literal["ats", "jsonld", "feed", "microdata", "llm"]


class Salary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min: float | None = Field(default=None, ge=0)
    max: float | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")  # ISO 4217
    period: SalaryPeriod | None = None

    @model_validator(mode="after")
    def _min_le_max(self) -> Salary:
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError(f"salary min ({self.min}) is greater than max ({self.max})")
        return self


class Eligibility(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Verdict
    confidence: float = Field(ge=0.0, le=1.0)
    # ISO country codes or region tokens: "LATAM", "AMERICAS", "WORLDWIDE", "EMEA", ...
    regions: list[str] = Field(default_factory=list)
    evidence: str | None = None  # exact sentence/field that decided it
    method: EligibilityMethod


class Offer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str  # stable hash, see dedupe
    source_url: str
    canonical_url: str
    apply_url: str | None = None
    source_type: SourceType
    ats: str | None = None  # "greenhouse", "lever", ...
    feed: str | None = None  # "himalayas", "remoteok", ...; the source to credit
    company: str = Field(min_length=1)
    company_domain: str | None = None
    title: str = Field(min_length=1)
    title_normalized: str
    seniority: str | None = None
    description_text: str  # plain text, cleaned
    description_html: str | None = None
    location_raw: str | None = None
    remote_type: RemoteType = "unknown"
    employment_type: str | None = None  # full-time, contractor, ...
    salary: Salary | None = None
    date_posted: datetime | None = None
    # DECISION: first_seen/last_seen must be timezone-aware so ordering never mixes naive/aware.
    first_seen: AwareDatetime
    last_seen: AwareDatetime
    status: OfferStatus = "open"
    extraction_method: ExtractionMethod
    eligibility: Eligibility
