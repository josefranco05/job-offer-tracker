"""Helpers shared by the tailor tests (fixtures are in conftest.py)."""

from __future__ import annotations

from candidate.profile import ProfileIndex
from tailor.draft import CVContent, Draft, Line, RoleBlock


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
