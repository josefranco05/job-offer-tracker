from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from finder.dedupe import dedupe_batch, fingerprint, merge, offer_id
from finder.models.offer import Eligibility, Offer, Salary

T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
UNKNOWN = Eligibility(verdict="unknown", confidence=0.0, regions=[], method="ats")


def make(**overrides: Any) -> Offer:
    canonical = overrides.pop("canonical_url", "https://jobs.lever.co/acme/1")
    data: dict[str, Any] = {
        "id": offer_id(canonical),
        "source_url": canonical,
        "canonical_url": canonical,
        "source_type": "ats_api",
        "ats": "lever",
        "company": "Acme",
        "company_domain": "acme.com",
        "title": "Senior Python Engineer",
        "title_normalized": "python engineer",
        "description_text": "Build things.",
        "location_raw": "Remote - LATAM",
        "remote_type": "remote",
        "first_seen": T0,
        "last_seen": T0,
        "extraction_method": "ats",
        "eligibility": UNKNOWN,
    }
    data.update(overrides)
    return Offer.model_validate(data)


def test_offer_id_is_stable_and_short() -> None:
    assert offer_id("https://a.example/1") == offer_id("https://a.example/1")
    assert offer_id("https://a.example/1") != offer_id("https://a.example/2")
    assert len(offer_id("x")) == 16


def test_fingerprint_ignores_url_and_company_spelling_when_domain_known() -> None:
    a = make(canonical_url="https://jobs.lever.co/acme/1", company="Acme")
    b = make(
        canonical_url="https://acme.com/careers/1", company="ACME Inc.", extraction_method="jsonld"
    )
    assert fingerprint(a) == fingerprint(b)


def test_fingerprint_uses_normalized_company_without_domain() -> None:
    a = make(company_domain=None, company="Acme, Inc.")
    b = make(company_domain=None, company="acme")
    assert fingerprint(a) == fingerprint(b)


def test_fingerprint_keeps_same_title_in_different_locations_apart() -> None:
    us = make(location_raw="Remote - US")
    latam = make(location_raw="Remote - LATAM")
    assert fingerprint(us) != fingerprint(latam)


def test_fingerprint_uses_regions_once_known() -> None:
    elig = Eligibility(verdict="eligible", confidence=0.9, regions=["latam"], method="rules")
    a = make(location_raw="Remote - LATAM", eligibility=elig)
    b = make(location_raw="Latin America (remote)", eligibility=elig)
    assert fingerprint(a) == fingerprint(b)


def test_merge_prefers_better_method_and_fills_gaps() -> None:
    stored = make(
        canonical_url="https://acme.com/careers/1",
        extraction_method="llm",
        salary=Salary(min=1, max=2, currency="USD", period="month"),
        employment_type=None,
        first_seen=T0 - timedelta(days=3),
    )
    fresh = make(
        canonical_url="https://jobs.lever.co/acme/1",
        title="Sr. Python Engineer",
        employment_type="full-time",
        last_seen=T0 + timedelta(hours=1),
    )
    merged = merge(stored, fresh)
    assert merged.title == "Sr. Python Engineer"  # ats beats llm
    assert merged.extraction_method == "ats"
    assert merged.salary == stored.salary  # missing in the ats record → filled
    assert merged.employment_type == "full-time"
    # identity stays with the stored record, the seen window spans both
    assert (merged.id, merged.canonical_url) == (stored.id, stored.canonical_url)
    assert (merged.first_seen, merged.last_seen) == (stored.first_seen, fresh.last_seen)


def test_merge_tie_prefers_newer_record() -> None:
    old = make(title="Python Engineer", description_text="Old text.")
    new = make(title="Senior Python Engineer", description_text="New text.")
    assert merge(old, new).title == "Senior Python Engineer"
    assert merge(old, new).description_text == "New text."


def test_merge_keeps_known_eligibility_over_unknown() -> None:
    known = Eligibility(
        verdict="eligible", confidence=0.9, regions=["LATAM"], evidence="LATAM", method="rules"
    )
    assert merge(make(eligibility=known), make()).eligibility == known


def test_dedupe_batch_collapses_url_and_fingerprint_duplicates() -> None:
    a = make(canonical_url="https://jobs.lever.co/acme/1")
    a_again = make(canonical_url="https://jobs.lever.co/acme/1", employment_type="full-time")
    same_job_other_url = make(canonical_url="https://acme.com/jobs/1")
    other_location = make(canonical_url="https://jobs.lever.co/acme/2", location_raw="Remote - US")
    out = dedupe_batch([a, a_again, same_job_other_url, other_location])
    assert len(out) == 2
    assert {o.location_raw for o in out} == {"Remote - LATAM", "Remote - US"}
    latam = next(o for o in out if o.location_raw == "Remote - LATAM")
    assert latam.employment_type == "full-time"
