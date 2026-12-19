"""Which facts the writer gets (tailor/CLAUDE.md §6.2). Deterministic: no LLM here."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from common.text import TermMatcher
from schemas.analysis import OfferAnalysis
from schemas.profile import SCOPE_RANK, Summary
from tailor.profile import FactRef, ProfileIndex

MAX_FACTS = {1: 24, 2: 40}
RECENT_ROLES = 3
MIN_FACTS_PER_RECENT_ROLE = 2


@dataclass(frozen=True)
class ScoredFact:
    ref: FactRef
    must: int  # must-have requirements it covers
    nice: int
    recency: tuple[int, int]  # end of its role; projects have none
    scope: int

    @property
    def key(self) -> tuple[int, int, tuple[int, int], int]:
        return (self.must, self.nice, self.recency, self.scope)


@dataclass
class Selection:
    requirement_skills: dict[str, set[str]]  # requirement ID → profile skill IDs
    facts: list[ScoredFact]  # best first
    roles: list[str]  # experience IDs with selected facts, most recent first
    summaries: list[Summary] = field(default_factory=list)

    @property
    def fact_ids(self) -> set[str]:
        return {f.ref.fact.id for f in self.facts}

    @property
    def skill_ids(self) -> set[str]:
        """Skills the writer may list: those the offer asks for and those the facts show."""
        wanted: set[str] = set().union(*self.requirement_skills.values())
        return wanted | {s for f in self.facts for s in f.ref.fact.skills}


def match_requirements(analysis: OfferAnalysis, index: ProfileIndex) -> dict[str, set[str]]:
    """Profile skills each requirement asks for, through names and aliases only (§2 rule 3)."""
    matcher = TermMatcher((t, sid) for sid, s in index.skills.items() for t in (s.name, *s.aliases))
    matched: dict[str, set[str]] = {}
    for req in analysis.requirements:
        skills = {sid for term in req.skills if (sid := index.skill_for(term))}
        skills |= {m.key for m in matcher.find(req.text)}
        matched[req.id] = skills
    return matched


def select_facts(analysis: OfferAnalysis, index: ProfileIndex, *, pages: int = 2) -> Selection:
    req_skills = match_requirements(analysis, index)
    kinds = {r.id: r.kind for r in analysis.requirements}
    scored = sorted(
        (_score(ref, req_skills, kinds, index) for ref in index.facts.values()),
        key=lambda f: f.key,
        reverse=True,
    )
    limit = MAX_FACTS.get(pages, MAX_FACTS[2])
    chosen = scored[:limit]
    # The most recent roles always appear (§6.2): top up with their best facts.
    for role in index.roles_by_recency()[:RECENT_ROLES]:
        have = sum(1 for f in chosen if f.ref.owner_id == role.id)
        extra = [f for f in scored if f.ref.owner_id == role.id and f not in chosen]
        chosen += extra[: max(0, MIN_FACTS_PER_RECENT_ROLE - have)]
    chosen.sort(key=lambda f: f.key, reverse=True)
    order = [r.id for r in index.roles_by_recency()]
    roles = [r for r in order if any(f.ref.owner_id == r for f in chosen)]
    return Selection(req_skills, chosen, roles, list(index.profile.summaries))


def _score(
    ref: FactRef, req_skills: dict[str, set[str]], kinds: Mapping[str, str], index: ProfileIndex
) -> ScoredFact:
    skills = set(ref.fact.skills)
    covered = [rid for rid, wanted in req_skills.items() if wanted & skills]
    recency = index.recency(ref.owner_id) if ref.owner_kind == "experience" else (0, 0)
    return ScoredFact(
        ref=ref,
        must=sum(1 for rid in covered if kinds[rid] == "must"),
        nice=sum(1 for rid in covered if kinds[rid] == "nice"),
        recency=recency,
        scope=SCOPE_RANK[ref.fact.scope],
    )
