"""Load the master profile, check it, and index it (tailor/CLAUDE.md §5).

Error messages name IDs and fields, never the profile's text: they may end up in a terminal
transcript or a log.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import ValidationError

from common.text import Quantity, fold, quantities, words
from schemas.profile import (
    ID_PATTERN,
    Experience,
    Fact,
    MasterProfile,
    Project,
    Skill,
    parse_year_month,
)


class ProfileError(Exception):
    """The profile can't be loaded. ``problems`` lists what is wrong, one line each."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def load_profile(path: Path) -> MasterProfile:
    if not path.is_file():
        raise ProfileError([f"no profile at {path} (start from examples/master.example.yaml)"])
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark is not None else ""
        raise ProfileError([f"{path} is not valid YAML{where}"]) from exc
    try:
        return MasterProfile.model_validate(data)
    except ValidationError as exc:
        # Location and reason only: the offending value is profile text.
        problems = [
            f"{'.'.join(str(p) for p in err['loc']) or '(root)'}: {err['msg']}"
            for err in exc.errors(include_input=False, include_url=False)
        ]
        raise ProfileError(problems) from exc


def profile_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- Index ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class FactRef:
    fact: Fact
    owner_kind: Literal["experience", "project"]
    owner_id: str


@dataclass
class ProfileIndex:
    """Lookups over one profile. Build with ``build_index``."""

    profile: MasterProfile
    skills: dict[str, Skill] = field(default_factory=dict)
    facts: dict[str, FactRef] = field(default_factory=dict)
    experience: dict[str, Experience] = field(default_factory=dict)
    projects: dict[str, Project] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)  # fold(name or alias) -> skill id
    ids: set[str] = field(default_factory=set)
    vocabulary: set[str] = field(default_factory=set)  # every folded word in the profile
    text: str = ""  # every string in the profile, joined

    def skill_for(self, term: str) -> str | None:
        """The skill a term names (its name or an alias, any case or accents), if any."""
        return self.aliases.get(fold(term).strip())

    def recency(self, experience_id: str) -> tuple[int, int]:
        """(year, month) the role ended; current roles sort first."""
        role = self.experience[experience_id]
        return (9999, 12) if role.end is None else parse_year_month(role.end)

    def roles_by_recency(self) -> list[Experience]:
        return sorted(
            self.profile.experience,
            key=lambda r: (self.recency(r.id), parse_year_month(r.start)),
            reverse=True,
        )


def build_index(profile: MasterProfile) -> ProfileIndex:
    index = ProfileIndex(profile=profile)
    for skill in profile.skills:
        index.skills.setdefault(skill.id, skill)
        for term in (skill.name, *skill.aliases):
            index.aliases.setdefault(fold(term).strip(), skill.id)
    for role in profile.experience:
        index.experience.setdefault(role.id, role)
        for fact in role.facts:
            index.facts.setdefault(fact.id, FactRef(fact, "experience", role.id))
    for project in profile.projects:
        index.projects.setdefault(project.id, project)
        for fact in project.facts:
            index.facts.setdefault(fact.id, FactRef(fact, "project", project.id))
    index.ids = set(_all_ids(profile))
    index.text = _all_text(profile)
    index.vocabulary = set(words(index.text))
    return index


def without_management(index: ProfileIndex) -> ProfileIndex:
    """The profile as a non-management offer should see it.

    Roles with ``folds_into`` are left out with all their facts, and the role they name runs to
    their end date. Management summaries are left out too. Applying it twice changes nothing.
    """
    profile = index.profile
    folded = {r.folds_into: r for r in profile.experience if r.folds_into is not None}
    experience = [
        r.model_copy(update={"end": folded[r.id].end}) if r.id in folded else r
        for r in profile.experience
        if r.folds_into is None
    ]
    summaries = [s for s in profile.summaries if not s.management]
    return build_index(
        profile.model_copy(update={"experience": experience, "summaries": summaries})
    )


def _all_ids(profile: MasterProfile) -> list[str]:
    ids = [s.id for s in profile.summaries] + [s.id for s in profile.skills]
    for role in profile.experience:
        ids += [role.id, *(f.id for f in role.facts)]
    for project in profile.projects:
        ids += [project.id, *(f.id for f in project.facts)]
    ids += [e.id for e in profile.education] + [c.id for c in profile.certifications]
    return ids


def _all_text(profile: MasterProfile) -> str:
    """Every string in the profile, joined: what a CV line may name."""
    out: list[str] = []

    def walk(value: object) -> None:
        if isinstance(value, str):
            out.append(value)
        elif isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    walk(profile.model_dump())
    return "\n".join(out)


# --- Checks ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Issue:
    level: Literal["error", "warning"]
    where: str
    message: str


def check_profile(profile: MasterProfile, today: date) -> list[Issue]:
    """Everything wrong with the profile, errors first. Pure: ``today`` is passed in."""
    index = build_index(profile)
    issues: list[Issue] = []
    issues += _check_ids(profile)
    issues += _check_skill_refs(profile, index)
    issues += _check_dates(profile, today)
    issues += _check_folds(profile, index)
    for ref in index.facts.values():
        issues += _check_metrics(ref.fact)
    issues += _check_aliases(profile)
    issues += _check_usage(profile, index)
    return sorted(issues, key=lambda i: i.level != "error")


def _check_ids(profile: MasterProfile) -> list[Issue]:
    issues = [
        Issue("error", ident, "ID must match ^[a-z0-9-]+$")
        for ident in _all_ids(profile)
        if not ID_PATTERN.match(ident)
    ]
    issues += [
        Issue("error", ident, f"ID used {count} times")
        for ident, count in Counter(_all_ids(profile)).items()
        if count > 1
    ]
    return issues


def _fact_owners(profile: MasterProfile) -> list[tuple[str, list[Fact]]]:
    return [(r.id, r.facts) for r in profile.experience] + [
        (p.id, p.facts) for p in profile.projects
    ]


def _check_skill_refs(profile: MasterProfile, index: ProfileIndex) -> list[Issue]:
    return [
        Issue("error", fact.id, f"unknown skill ID {skill!r}")
        for _, facts in _fact_owners(profile)
        for fact in facts
        for skill in fact.skills
        if skill not in index.skills
    ]


def _check_dates(profile: MasterProfile, today: date) -> list[Issue]:
    issues: list[Issue] = []
    now = (today.year, today.month)
    spans: list[tuple[str, str, str | None]] = [(r.id, r.start, r.end) for r in profile.experience]
    spans += [(e.id, e.start, e.end) for e in profile.education]
    spans += [(c.id, c.date, None) for c in profile.certifications]
    for ident, start_raw, end_raw in spans:
        try:
            start = parse_year_month(start_raw)
            end = parse_year_month(end_raw) if end_raw else None
        except ValueError as exc:
            issues.append(Issue("error", ident, str(exc)))
            continue
        if end is not None and start > end:
            issues.append(Issue("error", ident, "start is after end"))
        if start > now:
            issues.append(Issue("error", ident, "starts in the future"))
    return issues


def _check_folds(profile: MasterProfile, index: ProfileIndex) -> list[Issue]:
    """``folds_into`` may only join back-to-back roles at one company: no invented time."""
    issues: list[Issue] = []
    targets = Counter(r.folds_into for r in profile.experience if r.folds_into is not None)
    for role in profile.experience:
        if role.folds_into is None:
            continue
        target = index.experience.get(role.folds_into)
        if target is None or target.id == role.id or target.folds_into is not None:
            issues.append(Issue("error", role.id, "folds_into must name another, unfolded role"))
            continue
        if targets[target.id] > 1:
            issues.append(Issue("error", role.id, f"several roles fold into {target.id!r}"))
        if fold(target.company) != fold(role.company):
            issues.append(Issue("error", role.id, "folds_into names a role at another company"))
        try:
            contiguous = target.end is not None and _months(role.start) - _months(target.end) <= 1
        except ValueError:
            continue  # reported by the date checks
        if not contiguous:
            issues.append(Issue("error", role.id, f"doesn't follow {target.id!r} directly"))
    return issues


def _months(value: str) -> int:
    year, month = parse_year_month(value)
    return year * 12 + month


def _check_metrics(fact: Fact) -> list[Issue]:
    """Every number in the text is a metric, and every metric is in the text (§5)."""
    issues: list[Issue] = []
    in_text = set(quantities(fact.text))
    in_metrics: set[Quantity] = set()
    for metric in fact.metrics:
        found = quantities(metric)
        if not found:
            issues.append(Issue("error", fact.id, f"metric {metric!r} has no number"))
        elif not set(found) & in_text:
            issues.append(Issue("error", fact.id, f"metric {metric!r} is not in the text"))
        in_metrics |= set(found)
    issues += [
        Issue("error", fact.id, f"number {q} in the text is not in metrics")
        for q in sorted(in_text - in_metrics)
    ]
    return issues


def _check_aliases(profile: MasterProfile) -> list[Issue]:
    owners: dict[str, set[str]] = {}
    for skill in profile.skills:
        for term in (skill.name, *skill.aliases):
            owners.setdefault(fold(term).strip(), set()).add(skill.id)
    return [
        Issue("error", ", ".join(sorted(ids)), f"name or alias {term!r} names several skills")
        for term, ids in sorted(owners.items())
        if len(ids) > 1
    ]


def _check_usage(profile: MasterProfile, index: ProfileIndex) -> list[Issue]:
    issues: list[Issue] = []
    used: set[str] = set()
    for ref in index.facts.values():
        used |= set(ref.fact.skills)
        if not ref.fact.skills:
            issues.append(Issue("warning", ref.fact.id, "fact has no skills"))
    issues += [
        Issue("warning", skill.id, "no fact uses this skill")
        for skill in profile.skills
        if skill.id not in used
    ]
    return issues


# --- Stats ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class ProfileStats:
    roles: int
    facts: int
    projects: int
    skills: int
    aliases: int
    summaries: int
    education: int
    certifications: int
    facts_per_role: dict[str, int]
    skills_per_category: dict[str, int]
    facts_per_scope: dict[str, int]


def profile_stats(profile: MasterProfile) -> ProfileStats:
    index = build_index(profile)
    return ProfileStats(
        roles=len(profile.experience),
        facts=len(index.facts),
        projects=len(profile.projects),
        skills=len(profile.skills),
        aliases=sum(len(s.aliases) for s in profile.skills),
        summaries=len(profile.summaries),
        education=len(profile.education),
        certifications=len(profile.certifications),
        facts_per_role={r.id: len(r.facts) for r in profile.experience},
        skills_per_category=dict(Counter(s.category for s in profile.skills)),
        facts_per_scope=dict(Counter(ref.fact.scope for ref in index.facts.values())),
    )
