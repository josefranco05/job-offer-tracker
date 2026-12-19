"""Which requirements the CV covers (tailor/CLAUDE.md §6.5).

For interview prep now, and for the scorer later.

Gaps stay gaps: they are listed here and never written into the CV (§2 rule 4).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from candidate.profile import ProfileIndex
from common.text import TermMatcher
from schemas.analysis import OfferAnalysis, RequirementKind
from tailor.draft import CVContent, iter_lines

Status = Literal["covered", "partial", "gap"]
_ORDER: dict[str, int] = {"gap": 0, "partial": 1, "covered": 2}


class CoverageItem(BaseModel):
    requirement_id: str
    text: str
    kind: RequirementKind
    status: Status
    skills: list[str] = Field(default_factory=list)  # profile skill IDs it maps to
    covered_by: str | None = None  # path of the CV line that covers it
    line: str | None = None
    note: str | None = None


class Coverage(BaseModel):
    items: list[CoverageItem] = Field(default_factory=list)

    def count(self, status: Status, kind: RequirementKind | None = None) -> int:
        return sum(1 for i in self.items if i.status == status and kind in (None, i.kind))


def build_coverage(
    analysis: OfferAnalysis,
    requirement_skills: dict[str, set[str]],
    content: CVContent,
    index: ProfileIndex,
) -> Coverage:
    matcher = TermMatcher((t, sid) for sid, s in index.skills.items() for t in (s.name, *s.aliases))
    # What each CV line shows: the skills of the facts it cites plus the ones it names.
    shown: list[tuple[str, str, set[str]]] = []
    for ref in iter_lines(content):
        skills = {
            s
            for src in ref.line.sources
            if src in index.facts
            for s in index.facts[src].fact.skills
        }
        skills |= {m.key for m in matcher.find(ref.line.text)}
        shown.append((ref.path, ref.line.text, skills))
    listed = set(content.skills)

    items: list[CoverageItem] = []
    for req in analysis.requirements:
        wanted = requirement_skills.get(req.id, set())
        item = CoverageItem(
            requirement_id=req.id, text=req.text, kind=req.kind, status="gap", skills=sorted(wanted)
        )
        if not wanted:
            # DECISION: a requirement naming nothing the profile knows ("5+ years", "English C1",
            # a technology the profile lacks) can't be checked against skills. If it names a
            # technology, it's a gap; if it names none, it's partial and left to the owner.
            if not req.skills:
                item.status, item.note = "partial", "names no skill; check it by hand"
            else:
                item.note = "not in the profile"
            items.append(item)
            continue
        lines = [(path, text, skills & wanted) for path, text, skills in shown if skills & wanted]
        covered = set().union(*(s for _, _, s in lines)) | (wanted & listed)
        if lines:
            best = max(lines, key=lambda line: len(line[2]))
            item.covered_by, item.line = best[0], best[1]
        if covered >= wanted and lines:
            item.status = "covered"
        elif covered or lines:
            item.status = "partial"
            item.note = "only listed in skills" if not lines else "covers part of it"
        else:
            item.status = "partial"
            item.note = "in the profile, not in this CV"
        items.append(item)
    items.sort(key=lambda i: (i.kind != "must", _ORDER[i.status]))
    return Coverage(items=items)


def coverage_markdown(coverage: Coverage, *, company: str, title: str, extra: list[str]) -> str:
    """``coverage.md``: gaps on musts first. ``extra`` lines go in a notes section at the end."""
    out = [f"# Coverage: {title} at {company}", ""]
    out.append(
        f"Must: {coverage.count('covered', 'must')} covered, {coverage.count('partial', 'must')} "
        f"partial, {coverage.count('gap', 'must')} gaps. "
        f"Nice to have: {coverage.count('covered', 'nice')} covered, "
        f"{coverage.count('partial', 'nice')} partial, {coverage.count('gap', 'nice')} gaps."
    )
    out.append("")
    for item in coverage.items:
        mark = {"covered": "[x]", "partial": "[~]", "gap": "[ ]"}[item.status]
        out.append(f"- {mark} **{item.kind} / {item.status}**: {item.text}")
        if item.line:
            out.append(f"  - covered by `{item.covered_by}`: {item.line}")
        if item.note:
            out.append(f"  - {item.note}")
    if extra:
        out += ["", "## Notes", "", *(f"- {line}" for line in extra)]
    return "\n".join(out) + "\n"
