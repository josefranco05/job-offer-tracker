"""Helpers shared by the tailor tests (fixtures are in conftest.py)."""

from __future__ import annotations

from pathlib import Path

from schemas.analysis import OfferAnalysis, Requirement
from tailor.draft import CVContent, Draft, Line, RoleBlock
from tailor.profile import ProfileIndex

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "master.example.yaml"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def line(text: str, *sources: str) -> Line:
    return Line(text=text, sources=list(sources))


def valid_content(index: ProfileIndex, *, per_role: int = 4) -> CVContent:
    """A CV made only of verbatim facts: what a perfect writer could return."""
    roles = [
        RoleBlock(
            experience_id=role.id,
            title=role.title,
            bullets=[line(f.text, f.id) for f in role.facts[:per_role]],
        )
        for role in index.roles_by_recency()
    ]
    return CVContent(
        headline=line("Senior Backend Engineer", "exp-norte"),
        summary=[line(s.text, s.id) for s in index.profile.summaries[:2]],
        skills=["python", "fastapi", "postgresql", "kafka", "kubernetes", "aws", "terraform"],
        roles=roles,
        projects=[line(index.projects["proj-ledgerkit"].facts[0].text, "ledgerkit-lib")],
        education=["edu-systems"],
        certifications=["cert-aws-dev"],
    )


def make_draft(index: ProfileIndex, **overrides: object) -> Draft:
    data = valid_content(index).model_dump() | {
        "company": "Acme Pagos",
        "title": "Senior Python Engineer",
        "keywords": ["Python", "Postgres", "Kubernetes"],
    }
    return Draft.model_validate(data | overrides)


def fixture_analysis() -> OfferAnalysis:
    """What a good analysis of ``posting_backend.txt`` looks like, plus one invented requirement."""
    return OfferAnalysis(
        title="Senior Python Engineer",
        seniority="senior",
        language="en",
        domain="fintech",
        requirements=[
            Requirement(
                id="r1",
                text="5+ years building backend services in Python",
                kind="must",
                skills=["Python"],
            ),
            Requirement(
                id="r2",
                text="Strong experience with Postgres and data modeling",
                kind="must",
                skills=["Postgres"],
            ),
            Requirement(
                id="r3",
                text="Experience running services on Kubernetes in AWS",
                kind="must",
                skills=["Kubernetes", "AWS"],
            ),
            Requirement(id="r4", text="Experience with Rust", kind="must", skills=["Rust"]),
            Requirement(
                id="r5",
                text="Familiarity with Kafka or other event streaming",
                kind="nice",
                skills=["Kafka"],
            ),
            Requirement(id="r6", text="Excellent written English", kind="must", skills=[]),
            # Not in the posting: the analysis step must drop it.
            Requirement(id="r7", text="Ten years of Haskell", kind="must", skills=["Haskell"]),
        ],
        keywords=["Python", "Postgres", "Kubernetes", "AWS", "Kafka", "Rust", "Haskell"],
    )
