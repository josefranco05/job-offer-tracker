"""Which of the candidate's skills an offer asks for. Deterministic: no LLM here."""

from __future__ import annotations

from candidate.profile import ProfileIndex
from common.text import TermMatcher
from schemas.analysis import OfferAnalysis


def match_requirements(analysis: OfferAnalysis, index: ProfileIndex) -> dict[str, set[str]]:
    """Profile skills each requirement asks for, through names and aliases only
    (tailor/CLAUDE.md §2 rule 3)."""
    matcher = TermMatcher((t, sid) for sid, s in index.skills.items() for t in (s.name, *s.aliases))
    matched: dict[str, set[str]] = {}
    for req in analysis.requirements:
        skills = {sid for term in req.skills if (sid := index.skill_for(term))}
        skills |= {m.key for m in matcher.find(req.text)}
        matched[req.id] = skills
    return matched
