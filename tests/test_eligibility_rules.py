"""Table-driven tests for the deterministic eligibility stages (CLAUDE.md §7.6, §10)."""

from __future__ import annotations

from typing import Any

import pytest
from fakes import make_offer

from common.text import fold
from finder.eligibility.classifier import CompanyMemory, assess, decide, learn_company
from finder.eligibility.geo import find_places
from schemas.offer import RemoteType, Verdict
from web.extract.jsonld import StructuredLocation

NO_MEMORY = CompanyMemory()


def classify(
    location: str | None = None,
    text: str = "Build things.",
    remote: RemoteType = "remote",
    title: str = "Python Engineer",
    memory: CompanyMemory = NO_MEMORY,
) -> Any:
    offer = make_offer(
        location_raw=location, description_text=text, remote_type=remote, title=title
    )
    return decide(assess(offer), memory)


# --- Location field -------------------------------------------------------------------------

LOCATIONS: list[tuple[str, Verdict, list[str]]] = [
    # Open to Colombia
    ("Remote - Latin America | Remote", "eligible", ["LATAM"]),
    ("Remote, LATAM", "eligible", ["LATAM"]),
    ("LATAM only", "eligible", ["LATAM"]),
    ("Remote – Americas", "eligible", ["AMERICAS"]),
    ("Remote - Americas | Bogotá, Colombia", "eligible", ["AMERICAS", "CO"]),
    ("Remote (Colombia)", "eligible", ["CO"]),
    ("Colombia | Mexico", "eligible", ["CO", "MX"]),
    ("Remote: Argentina, Brazil, Colombia", "eligible", ["AR", "BR", "CO"]),
    ("United States | Colombia", "eligible", ["CO", "US"]),
    ("Remote - US or LATAM", "eligible", ["LATAM", "US"]),
    ("South America", "eligible", ["SOUTH_AMERICA"]),
    ("Anywhere", "eligible", ["WORLDWIDE"]),
    ("Remote, Worldwide", "eligible", ["WORLDWIDE"]),
    ("Anywhere in the world except Russia and Belarus", "eligible", ["WORLDWIDE"]),
    ("Remoto - Latinoamérica", "eligible", ["LATAM"]),
    ("LATAM (Brazil preferred)", "eligible", ["BR", "LATAM"]),
    ("LATAM (e.g. Mexico, Argentina)", "eligible", ["AR", "LATAM", "MX"]),
    # Closed to Colombia
    ("Remote - US", "ineligible", ["US"]),
    ("remote, us", "ineligible", ["US"]),
    ("Remote (US & Canada)", "ineligible", ["CA", "US"]),
    ("Remote (Spain)", "ineligible", ["ES"]),
    ("Remote - North America", "ineligible", ["NORTH_AMERICA"]),
    ("Remote; Anywhere in the US", "ineligible", ["US"]),
    ("Remote | United States", "ineligible", ["US"]),
    ("Remote, EMEA", "ineligible", ["EMEA"]),
    ("Remote - EU only", "ineligible", ["EUROPE"]),
    ("Remote - UK", "ineligible", ["GB"]),
    ("Denver, CO", "ineligible", ["US"]),
    ("Remote - New York, NY", "ineligible", ["US"]),
    ("Anywhere in the United States", "ineligible", ["US"]),
    ("LATAM (Brazil only)", "ineligible", ["BR"]),
    ("LATAM - Brazil", "ineligible", ["BR"]),
    ("Latin America (Mexico)", "ineligible", ["MX"]),
    ("Americas (US only)", "ineligible", ["US"]),
    ("Worldwide except Colombia", "ineligible", []),
    ("Worldwide (excluding LATAM)", "ineligible", []),
    ("Remoto (México)", "ineligible", ["MX"]),
    # Doesn't settle it
    ("Remote", "unknown", []),
    ("Remote (EST time zone)", "unknown", []),
    ("Remote - US timezones", "unknown", []),
    ("Remote | New York, NY", "unknown", []),
    ("Remote | San Francisco, CA | Austin", "unknown", []),
    ("Remote - US | Americas", "unknown", []),
    ("LATAM: Mexico, Brazil", "unknown", []),
]


@pytest.mark.parametrize(("location", "verdict", "regions"), LOCATIONS)
def test_remote_locations(location: str, verdict: Verdict, regions: list[str]) -> None:
    decision = classify(location)
    assert decision.eligibility.verdict == verdict
    assert decision.eligibility.regions == regions
    assert decision.ask_llm is (verdict == "unknown")
    if verdict != "unknown":
        assert decision.eligibility.method == "ats"
        assert decision.eligibility.evidence == location


@pytest.mark.parametrize(
    ("location", "remote", "verdict"),
    [
        ("New York, NY", "unknown", "ineligible"),
        ("Latin America", "unknown", "eligible"),
        ("Bogotá, Colombia", "unknown", "unknown"),  # probably an office: not a verdict
        ("Austin, TX", "onsite", "ineligible"),
        ("London", "hybrid", "ineligible"),
        (None, "onsite", "ineligible"),
        ("Medellín, Colombia", "hybrid", "unknown"),
        ("Bogotá", "onsite", "unknown"),
    ],
)
def test_non_remote_locations(location: str | None, remote: RemoteType, verdict: Verdict) -> None:
    decision = classify(location, remote=remote)
    assert decision.eligibility.verdict == verdict
    if remote in ("onsite", "hybrid"):
        assert not decision.ask_llm


# --- Description text -----------------------------------------------------------------------

TEXTS: list[tuple[str, Verdict, list[str]]] = [
    # Negative
    ("You must be authorized to work in the US.", "ineligible", ["US"]),
    ("Must be legally authorized to work in the United States.", "ineligible", ["US"]),
    ("Applicants must be U.S. citizens.", "ineligible", ["US"]),
    ("US citizenship is required.", "ineligible", ["US"]),
    ("This is a W-2 position, no C2C.", "ineligible", ["US"]),
    ("An active security clearance is required.", "ineligible", []),
    ("Candidates must reside in Canada.", "ineligible", ["CA"]),
    ("You must be based in the UK or Ireland.", "ineligible", ["GB", "IE"]),
    ("This role is US-only.", "ineligible", ["US"]),
    ("Open to LATAM (Brazil residents only).", "ineligible", ["BR"]),
    ("Brazil residents only.", "ineligible", ["BR"]),
    ("We are unable to hire outside of the US.", "ineligible", ["US"]),
    ("We can’t consider candidates located in Colombia.", "ineligible", []),
    ("We only hire in the United States and Canada.", "ineligible", ["CA", "US"]),
    ("Work remotely from anywhere in the U.S.", "ineligible", ["US"]),
    ("Location: Remote (Spain)", "ineligible", ["ES"]),
    ("Debes residir en México.", "ineligible", ["MX"]),
    ("Es necesario tener permiso de trabajo en España.", "ineligible", ["ES"]),
    # Positive
    ("This role is open to candidates in Latin America.", "eligible", ["LATAM"]),
    ("We are hiring engineers across LATAM.", "eligible", ["LATAM"]),
    ("You can work from anywhere in the world.", "eligible", ["WORLDWIDE"]),
    ("You can work from anywhere in the Americas.", "eligible", ["AMERICAS"]),
    ("Must be located in Latin America.", "eligible", ["LATAM"]),
    ("Must be based in the US, Canada or Colombia.", "eligible", ["CA", "CO", "US"]),
    ("We're looking for Colombia-based engineers.", "eligible", ["CO"]),
    ("Buscamos desarrolladores en Colombia.", "eligible", ["CO"]),
    ("Trabajo 100% remoto desde cualquier lugar de Latinoamérica.", "eligible", ["LATAM"]),
    ("Debes residir en Colombia o Perú.", "eligible", ["CO", "PE"]),
    ("Ubicación: Remoto, LATAM", "eligible", ["LATAM"]),
    ("We hire globally.", "eligible", ["WORLDWIDE"]),
    ("We are a nearshore software company.", "eligible", []),
    ("Paid through Deel. You need 4 hours of overlap with EST.", "eligible", []),
    # Neither: places and words that aren't about who can apply
    ("Acme is headquartered in New York.", "unknown", []),
    ("Our customers in Brazil love us.", "unknown", []),
    ("Join us and work with a global team.", "unknown", []),
    ("Perks: work from anywhere 4 weeks a year.", "unknown", []),
    ("You will work US hours.", "unknown", []),
    ("100% Remote, Global Culture.", "unknown", []),
    ("We have openings ranging anywhere from junior to senior.", "unknown", []),
    ("We bring together talent from around the world.", "unknown", []),
    ("No security clearance required.", "unknown", []),
    ("If you are in the US, you must be authorized to work in the US.", "unknown", []),
    ("The salary range for candidates based in New York is $100k-$120k.", "unknown", []),
    ("We hire regardless of US citizenship status.", "unknown", []),
    ("We cannot hire in Cuba or Iran.", "unknown", []),
    ("You will be an independent contractor.", "unknown", []),
    ("You must work well in a fast-paced environment.", "unknown", []),
]


@pytest.mark.parametrize(("text", "verdict", "regions"), TEXTS)
def test_description_rules(text: str, verdict: Verdict, regions: list[str]) -> None:
    full = f"About the role\nWe build data tools. {text} Apply today!"
    decision = classify("Remote", full)
    assert decision.eligibility.verdict == verdict, decision
    assert decision.eligibility.regions == regions
    assert decision.ask_llm is (verdict == "unknown")
    if verdict != "unknown":
        assert decision.eligibility.method == "rules"
        assert decision.eligibility.evidence is not None
        assert decision.eligibility.evidence in full  # verbatim


def test_office_text_only_counts_when_the_remote_type_is_unknown() -> None:
    text = "On-site in our NYC office, 5 days a week."
    assert classify(None, text, remote="unknown").eligibility.verdict == "ineligible"
    assert classify(None, text, remote="remote").eligibility.verdict == "unknown"


@pytest.mark.parametrize(
    ("title", "verdict"),
    [
        ("Senior Backend Engineer (Python) - LATAM", "eligible"),
        ("Backend Engineer (Remote, US)", "ineligible"),
        ("Product Manager, US Expansion", "unknown"),  # names the product, not the location
    ],
)
def test_title_qualifiers(title: str, verdict: Verdict) -> None:
    assert classify("Remote", title=title).eligibility.verdict == verdict


# --- Precedence -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("location", "text"),
    [
        ("Remote - LATAM", "You must be authorized to work in the US."),
        ("Remote - US", "This role is open to candidates in Latin America."),
        ("Remote", "Open to candidates in LATAM. Applicants must be US citizens."),
    ],
)
def test_contradictions_go_to_the_llm(location: str, text: str) -> None:
    decision = classify(location, text)
    assert decision.eligibility.verdict == "unknown"
    assert decision.ask_llm


def test_vague_openness_does_not_reopen_a_us_posting() -> None:
    decision = classify("Remote - US", "You can work from anywhere in the world.")
    assert decision.eligibility.verdict == "ineligible"


def test_structured_json_ld_location_wins() -> None:
    offer = make_offer(
        location_raw="New York, NY", remote_type="unknown", extraction_method="jsonld"
    )
    us_co = StructuredLocation(telecommute=True, applicant_locations=("US", "CO"))
    result = decide(assess(offer, us_co), NO_MEMORY).eligibility
    assert (result.verdict, result.method, result.regions) == (
        "eligible",
        "structured",
        ["CO", "US"],
    )
    us = StructuredLocation(telecommute=True, applicant_locations=("United States",))
    assert decide(assess(offer, us), NO_MEMORY).eligibility.verdict == "ineligible"


# --- Company memory -------------------------------------------------------------------------


def test_confirmed_no_overrides_rules_but_not_an_explicit_location() -> None:
    no = CompanyMemory("confirmed_no", "We only hire in the US.")
    bare = classify("Remote", memory=no)
    assert bare.eligibility.verdict == "ineligible" and not bare.ask_llm
    assert "We only hire in the US." in (bare.eligibility.evidence or "")
    assert classify("Remote - Colombia", memory=no).eligibility.verdict == "eligible"


def test_confirmed_yes_raises_the_prior() -> None:
    yes = CompanyMemory("confirmed_yes", "Remote - LATAM")
    bare = classify("Remote", memory=yes)
    assert (bare.eligibility.verdict, bare.eligibility.confidence) == ("eligible", 0.6)
    text = "We are a nearshore software company."
    with_memory = classify("Remote", text, memory=yes).eligibility
    assert with_memory.confidence > classify("Remote", text).eligibility.confidence
    # A prior, not an override.
    assert classify("Remote - US", memory=yes).eligibility.verdict == "ineligible"
    assert classify(None, remote="unknown", memory=yes).eligibility.verdict == "unknown"


@pytest.mark.parametrize(
    ("postings", "expected"),
    [
        ([("Remote - LATAM", "")], "confirmed_yes"),
        ([("Remote", "We are unable to hire outside of the US.")], "confirmed_no"),
        ([("Remote - US", "We only hire in the United States.")], "confirmed_no"),
        # One role's limits say nothing about the company.
        ([("Remote - US", "")], "unknown"),
        ([("Remote", "For this role we only hire in the United States.")], "unknown"),
        ([("Remote", "You can work from anywhere in the world.")], "unknown"),
        # An open posting beats a blanket statement.
        (
            [("Remote", "We only hire in the United States."), ("Remote - Colombia", "")],
            "confirmed_yes",
        ),
    ],
)
def test_learn_company(postings: list[tuple[str, str]], expected: str) -> None:
    batch = [assess(make_offer(location_raw=loc, description_text=text)) for loc, text in postings]
    assert learn_company(batch, NO_MEMORY).status == expected


def test_learn_company_keeps_what_it_knew() -> None:
    stored = CompanyMemory("confirmed_yes", "before")
    assert learn_company([assess(make_offer(location_raw="Remote"))], stored) == stored


# --- Geography ------------------------------------------------------------------------------


def test_fold_keeps_offsets() -> None:
    text = "Bogotá – México’s ﬁrst İstanbul"
    assert len(fold(text)) == len(text)
    assert fold("Bogotá’s") == "bogota's"


@pytest.mark.parametrize(
    ("text", "field", "codes"),
    [
        ("Join us today", False, []),
        ("remote, us", True, ["US"]),
        ("Bogotá, CO", True, ["CO"]),
        ("Boulder, CO", True, ["US", "US"]),
        ("New Mexico", False, ["US"]),
        ("a US-based company", False, []),
        ("New York Office", True, ["US"]),
        ("1 Avenue of the Americas", False, []),
    ],
)
def test_find_places(text: str, field: bool, codes: list[str]) -> None:
    assert [p.code for p in find_places(text, field=field)] == codes
