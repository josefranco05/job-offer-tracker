"""Text helpers: numbers with units, term matching, tokens (tailor/text.py)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from tailor.text import Quantity, TermMatcher, fold, quantities, slug, squash, tokens


def q(value: str, unit: str = "") -> Quantity:
    return Quantity(Decimal(value), unit)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("cut latency by 40%", [q("40", "%")]),
        ("cut latency by 40 %", [q("40", "%")]),
        ("forty percent faster", [q("40", "%")]),
        ("redujo el tiempo un 40 por ciento", [q("40", "%")]),
        ("2x faster", [q("2", "x")]),
        ("two times faster", [q("2", "x")]),
        ("twice as fast", [q("2", "x")]),
        ("duplicó el throughput", [q("2", "x")]),
        ("3-fold", [q("3", "x")]),
        ("handled 1,200 requests", [q("1200")]),
        ("$1.2M saved", [q("1200000", "$")]),
        ("3.5k events", [q("3500")]),
        ("two million users", [q("2000000")]),
        ("twenty-five services", [q("25")]),
        ("treinta y cinco servicios", [q("35")]),
        ("veinticinco servicios", [q("25")]),
        ("halved the cost", [q("50", "%")]),
    ],
)
def test_quantities(text: str, expected: list[Quantity]) -> None:
    assert quantities(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "files from S3 and EC2",
        "OAuth2 and 2FA on 5G",
        "one of the first teams",
        "Python is great",
        "double-entry ledgers",
    ],
)
def test_not_quantities(text: str) -> None:
    assert quantities(text) == []


def test_equal_quantities_compare_equal_across_spellings() -> None:
    assert set(quantities("40 percent")) == set(quantities("40%"))
    assert set(quantities("9 years")) == {Quantity(Decimal("9.0"), "")}


def test_fold_keeps_length_and_drops_accents() -> None:
    assert fold("Logística’s") == "logistica's"
    assert len(fold("Ñandú")) == len("Ñandú")
    assert squash("  Hello\n  WORLD ") == "hello world"


def test_slug() -> None:
    assert slug("Acme Pagos S.A.S.") == "acme-pagos-s-a-s"
    assert slug("Trópico") == "tropico"
    assert slug("!!!") == "untitled"


def test_term_matcher_prefers_longest_and_respects_boundaries() -> None:
    matcher = TermMatcher(
        [("Google Cloud", "gcp"), ("Cloud", "cloud"), ("C++", "cpp"), ("Node.js", "node")]
    )
    found = [(m.term, m.key) for m in matcher.find("Moved Node.js and C++ jobs to Google Cloud.")]
    assert found == [("Node.js", "node"), ("C++", "cpp"), ("Google Cloud", "gcp")]


def test_short_capitalized_terms_match_exactly() -> None:
    matcher = TermMatcher([("Go", "go"), ("AWS", "aws")])
    assert [m.key for m in matcher.find("Let go of the old jobs; Go services on AWS")] == [
        "go",
        "aws",
    ]
    assert matcher.find("aws in lowercase") == []


def test_long_terms_ignore_case_and_accents() -> None:
    matcher = TermMatcher([("PostgreSQL", "pg")])
    assert [m.term for m in matcher.find("on postgresql and POSTGRESQL")] == [
        "postgresql",
        "POSTGRESQL",
    ]


def test_tokens_know_sentence_starts() -> None:
    found = [(t.text, t.sentence_start) for t in tokens("Led the team at Acme. Then: Built APIs.")]
    assert found == [
        ("Led", True),
        ("the", False),
        ("team", False),
        ("at", False),
        ("Acme", False),
        ("Then", True),
        ("Built", True),
        ("APIs", False),
    ]
