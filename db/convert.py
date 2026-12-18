"""``offers`` rows ↔ the shared ``Offer`` schema. Used by every component that reads offers."""

from __future__ import annotations

from typing import Any

from db.models import OfferRow
from schemas.offer import Eligibility, Offer, Salary

# Columns written from an Offer. Identity (id, canonical_url) and first_seen are set on insert only.
OFFER_COLUMNS = (
    "source_url",
    "apply_url",
    "source_type",
    "ats",
    "feed",
    "company",
    "company_domain",
    "title",
    "title_normalized",
    "seniority",
    "description_text",
    "description_html",
    "location_raw",
    "remote_type",
    "employment_type",
    "date_posted",
    "last_seen",
    "status",
    "extraction_method",
)


def row_eligibility(row: OfferRow) -> Eligibility:
    return Eligibility(
        verdict=row.eligibility_verdict,  # pyright: ignore[reportArgumentType]
        confidence=row.eligibility_confidence,
        regions=list(row.eligibility_regions or []),
        evidence=row.eligibility_evidence,
        method=row.eligibility_method,  # pyright: ignore[reportArgumentType]
    )


def row_to_offer(row: OfferRow) -> Offer:
    salary = None
    if row.salary_min is not None or row.salary_max is not None:
        salary = Salary(
            min=float(row.salary_min) if row.salary_min is not None else None,
            max=float(row.salary_max) if row.salary_max is not None else None,
            currency=row.salary_currency,
            period=row.salary_period,  # pyright: ignore[reportArgumentType]
        )
    data: dict[str, Any] = {name: getattr(row, name) for name in OFFER_COLUMNS}
    data |= {
        "id": row.id,
        "canonical_url": row.canonical_url,
        "first_seen": row.first_seen,
        "salary": salary,
        "eligibility": row_eligibility(row),
    }
    return Offer.model_validate(data)
