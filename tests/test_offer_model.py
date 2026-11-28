from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from finder.models import Eligibility, Offer, Salary

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def _offer(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "abc123",
        "source_url": "https://boards.greenhouse.io/acme/jobs/1?gh_src=x",
        "canonical_url": "https://boards.greenhouse.io/acme/jobs/1",
        "source_type": "ats_api",
        "ats": "greenhouse",
        "company": "Acme",
        "title": "Senior Python Engineer",
        "title_normalized": "python engineer",
        "description_text": "Build things.",
        "first_seen": NOW,
        "last_seen": NOW,
        "extraction_method": "ats",
        "eligibility": {
            "verdict": "eligible",
            "confidence": 0.9,
            "regions": ["LATAM"],
            "evidence": "Remote - LATAM",
            "method": "ats",
        },
    }
    data.update(overrides)
    return data


def test_valid_offer_defaults() -> None:
    offer = Offer.model_validate(_offer())
    assert offer.status == "open"
    assert offer.remote_type == "unknown"
    assert offer.salary is None
    assert offer.eligibility.regions == ["LATAM"]


def test_offer_json_round_trip() -> None:
    offer = Offer.model_validate(
        _offer(salary={"min": 5000, "max": 7000, "currency": "USD", "period": "month"})
    )
    assert Offer.model_validate_json(offer.model_dump_json()) == offer


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_type": "scrape"},
        {"remote_type": "anywhere"},
        {"status": "expired"},
        {"extraction_method": "regex"},
        {"company": ""},
        {"title": ""},
        {"first_seen": datetime(2026, 11, 27, 12, 0)},  # naive datetime
        {"unexpected_field": 1},
    ],
)
def test_invalid_offer_rejected(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Offer.model_validate(_offer(**overrides))


@pytest.mark.parametrize("confidence", [-0.1, 1.01])
def test_eligibility_confidence_bounds(confidence: float) -> None:
    with pytest.raises(ValidationError):
        Eligibility(verdict="unknown", confidence=confidence, regions=[], method="rules")


def test_eligibility_rejects_unknown_method() -> None:
    with pytest.raises(ValidationError):
        Eligibility.model_validate({"verdict": "eligible", "confidence": 1, "method": "magic"})


def test_salary_min_greater_than_max_rejected() -> None:
    with pytest.raises(ValidationError, match="greater than max"):
        Salary(min=10, max=5, currency="USD", period="year")


@pytest.mark.parametrize("currency", ["usd", "US", "DOLLARS"])
def test_salary_currency_must_be_iso4217_shape(currency: str) -> None:
    with pytest.raises(ValidationError):
        Salary(min=1, max=2, currency=currency, period="year")
