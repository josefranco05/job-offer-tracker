"""Deterministic draft validation (tailor/CLAUDE.md §6.4). It decides; nothing overrides it.

Errors block rendering. Runs on the writer's output and again after every manual edit. Messages
name the offending number, term or ID, never the line's text.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from difflib import SequenceMatcher
from functools import cache
from importlib.resources import files
from typing import Literal

import yaml

from candidate.profile import FactRef, ProfileIndex
from common.text import Quantity, TermMatcher, fold, quantities, squash, tokens, words
from schemas.profile import SCOPE_RANK
from tailor.draft import CVContent, Draft, LineRef, RoleBlock, iter_lines

MAX_BULLET_CHARS = 220
MAX_PAGES = 2
COVER_WORDS = (120, 180)
RECENT_ROLES = 3
COPIED = "copied"
COPIED_SHARE = 0.8  # of a line's words, in runs taken from the cited facts
COPIED_RUN = 4  # shorter runs are names and fixed phrases, not copying
COPIED_MIN_WORDS = 8  # a very short fact leaves little to reword
PADDED = "padded"
PADDED_RATIO = 1.4  # room for a translation to Spanish, which runs longer
PADDED_SLACK = 2
TECH = "tech:"  # key prefix for listed technologies that aren't profile skills

# DECISION: capitalized words a line may use without the profile containing them. Kept to months,
# weekdays and generic acronyms: anything else capitalized must come from the profile, which is
# how an invented employer, school or certification gets caught without a list of every company.
_ALLOWED_NAMES = frozenset(
    [
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
        "jan",
        "feb",
        "mar",
        "apr",
        "jun",
        "jul",
        "aug",
        "sep",
        "sept",
        "oct",
        "nov",
        "dec",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "enero",
        "febrero",
        "marzo",
        "abril",
        "mayo",
        "junio",
        "julio",
        "agosto",
        "septiembre",
        "octubre",
        "noviembre",
        "diciembre",
        "api",
        "apis",
        "ui",
        "ux",
        "sdk",
        "sdks",
        "cli",
        "ci",
        "cd",
        "etl",
        "elt",
        "saas",
        "b2b",
        "b2c",
        "sla",
        "slas",
        "slo",
        "slos",
        "kpi",
        "kpis",
        "okr",
        "okrs",
        "mvp",
        "poc",
        "qa",
        "sre",
        "devops",
        "mlops",
        "finops",
        "sql",
        "nosql",
        "json",
        "yaml",
        "csv",
        "http",
        "https",
        "url",
        "urls",
        "us",
        "usa",
        "eu",
        "uk",
        "latam",
        "emea",
        "apac",
    ]
)


@dataclass(frozen=True)
class Finding:
    level: Literal["error", "warning"]
    path: str  # "roles[0].bullets[2]", "skills", ...
    code: str
    message: str


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "error"]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def error_paths(self) -> set[str]:
        return {f.path for f in self.errors}

    def error(self, path: str, code: str, message: str) -> None:
        self.findings.append(Finding("error", path, code, message))

    def warn(self, path: str, code: str, message: str) -> None:
        self.findings.append(Finding("warning", path, code, message))


@dataclass(frozen=True)
class Vocabulary:
    terms: TermMatcher  # profile skill names/aliases → skill ID; other technologies → "tech:..."
    verbs: dict[str, int]  # folded verb → scope rank it needs
    names: frozenset[str]  # folded words a capitalized word may be
    profile_text: str  # the whole profile, squashed


@cache
def _tech_terms() -> tuple[str, ...]:
    text = (files("tailor") / "data" / "tech_terms.txt").read_text(encoding="utf-8")
    return tuple(t for line in text.splitlines() if (t := line.strip()) and not t.startswith("#"))


@cache
def _verbs() -> dict[str, int]:
    data = yaml.safe_load((files("tailor") / "data" / "verbs.yaml").read_text(encoding="utf-8"))
    return {
        fold(verb): SCOPE_RANK[scope]
        for scope, by_lang in data.items()
        for verbs in by_lang.values()
        for verb in verbs
    }


def build_vocabulary(index: ProfileIndex) -> Vocabulary:
    pairs = [(t, sid) for sid, s in index.skills.items() for t in (s.name, *s.aliases)]
    pairs += [(t, TECH + t) for t in _tech_terms()]  # after the skills: a skill's name wins
    names = set(index.vocabulary) | set(_ALLOWED_NAMES)
    for term in _tech_terms():
        names |= set(words(term))
    return Vocabulary(TermMatcher(pairs), _verbs(), frozenset(names), squash(index.text))


# --- Validation -----------------------------------------------------------------------------


def validate_draft(
    draft: CVContent | Draft,
    index: ProfileIndex,
    vocab: Vocabulary | None = None,
    *,
    pages: int | None = None,
) -> Report:
    vocab = vocab or build_vocabulary(index)
    report = Report()
    _check_structure(draft, index, report)
    for ref in iter_lines(draft):
        check_line(ref, index, vocab, report)
    _check_style(draft, report)
    if pages is not None and pages > MAX_PAGES:
        report.warn("pages", "too_long", f"{pages} pages, more than {MAX_PAGES}")
    if isinstance(draft, Draft) and draft.cover_note:
        count = sum(len(line.text.split()) for line in draft.cover_note)
        low, high = COVER_WORDS
        if not low <= count <= high:
            report.warn("cover_note", "cover_length", f"{count} words, aim for {low}-{high}")
    return report


def _check_structure(draft: CVContent, index: ProfileIndex, report: Report) -> None:
    seen: set[str] = set()
    for i, block in enumerate(draft.roles):
        path = f"roles[{i}]"
        role = index.experience.get(block.experience_id)
        if role is None:
            report.error(path, "unknown_role", f"unknown experience ID {block.experience_id!r}")
            continue
        if block.experience_id in seen:
            report.error(path, "duplicate_role", f"{block.experience_id!r} appears twice")
        seen.add(block.experience_id)
        allowed = {squash(t) for t in (role.title, *role.titles_alt)}
        if squash(block.title) not in allowed:
            report.error(
                f"{path}.title",
                "bad_title",
                f"title is not the profile's title or a titles_alt of {role.id!r}",
            )
    for missing in [r.id for r in index.roles_by_recency()[:RECENT_ROLES] if r.id not in seen]:
        report.warn("roles", "recent_role_missing", f"recent role {missing!r} is not in the CV")
    for name, ids, known in (
        ("skills", draft.skills, index.skills),
        ("education", draft.education, {e.id for e in index.profile.education}),
        ("certifications", draft.certifications, {c.id for c in index.profile.certifications}),
    ):
        for ident in ids:
            if ident not in known:
                report.error(name, "unknown_id", f"unknown {name} ID {ident!r}")


def check_line(ref: LineRef, index: ProfileIndex, vocab: Vocabulary, report: Report) -> None:
    """Every per-line rule of §6.4, for one line."""
    line = ref.line
    if not line.sources:
        report.error(ref.path, "missing_source", "line has no sources")
        return
    unknown = [s for s in line.sources if s not in index.ids]
    for source in unknown:
        report.error(ref.path, "unknown_source", f"unknown source ID {source!r}")
    cited = [index.facts[s] for s in line.sources if s in index.facts]
    _check_ownership(ref, cited, report)
    _check_numbers(ref, cited, index, report)
    _check_technologies(ref, cited, vocab, report)
    _check_verbs(ref, cited, vocab, report)
    _check_names(ref, vocab, report)
    _check_rewording(ref, cited, report)


def _check_rewording(ref: LineRef, cited: list[FactRef], report: Report) -> None:
    """Lines copied from their facts, or longer than them. Warnings: the writer gets a retry."""
    if ref.kind not in ("bullet", "project") or not cited:
        return
    line = words(ref.line.text)
    source = words(" ".join(f.fact.text for f in cited))
    if len(line) > PADDED_RATIO * len(source) + PADDED_SLACK:
        report.warn(
            ref.path, PADDED, "longer than its sources: remove anything they don't say, or drop it"
        )
    if len(line) < COPIED_MIN_WORDS:
        return
    blocks = SequenceMatcher(None, line, source, autojunk=False).get_matching_blocks()
    if sum(b.size for b in blocks if b.size >= COPIED_RUN) >= COPIED_SHARE * len(line):
        report.warn(ref.path, COPIED, "copied from the profile, not written for this offer")


def _check_ownership(ref: LineRef, cited: list[FactRef], report: Report) -> None:
    """A bullet cites facts of its own role; a project line, project facts."""
    sources = ref.line.sources
    if ref.kind == "bullet":
        if not cited:
            report.error(ref.path, "bullet_without_facts", "a bullet must cite facts of its role")
        for fact in cited:
            if fact.owner_id != ref.experience_id:
                owner, role = fact.owner_id, ref.experience_id
                report.error(
                    ref.path,
                    "wrong_role",
                    f"source {fact.fact.id!r} belongs to {owner!r}, not {role!r}",
                )
    elif ref.kind == "project" and (not cited or any(f.owner_kind != "project" for f in cited)):
        report.error(
            ref.path, "project_source", f"a project line must cite project facts: {sources}"
        )


def _allowed_quantities(cited: list[FactRef], ref: LineRef, index: ProfileIndex) -> set[Quantity]:
    allowed: set[Quantity] = set()
    for fact in cited:
        for metric in fact.fact.metrics:
            allowed |= set(quantities(metric))
    summaries = {s.id: s for s in index.profile.summaries}
    for source in ref.line.sources:
        if source in summaries:
            allowed |= set(quantities(summaries[source].text))
        skill = index.skills.get(source)
        if skill is not None and skill.years is not None:
            allowed.add(Quantity(Decimal(str(skill.years)).normalize(), ""))
    return allowed


def _check_numbers(ref: LineRef, cited: list[FactRef], index: ProfileIndex, report: Report) -> None:
    allowed = _allowed_quantities(cited, ref, index)
    for quantity in sorted(set(quantities(ref.line.text))):
        if quantity not in allowed:
            report.error(
                ref.path, "invented_number", f"number {quantity} is not in the cited facts' metrics"
            )


def _check_technologies(
    ref: LineRef, cited: list[FactRef], vocab: Vocabulary, report: Report
) -> None:
    cited_skills = {s for fact in cited for s in fact.fact.skills}
    # A technology the profile names in passing ("files from S3") without listing it as a skill:
    # fine in a line citing that text (a bullet), or anywhere in the profile (other lines).
    named = (
        squash(" ".join(f.fact.text for f in cited)) if ref.kind in ("bullet", "project") else None
    )
    for mention in vocab.terms.find(ref.line.text):
        if mention.key.startswith(TECH):
            term = squash(mention.term)
            if (named is not None and _has_term(named, term)) or (
                named is None and _has_term(vocab.profile_text, term)
            ):
                continue
            report.error(ref.path, "unknown_tech", f"{mention.term!r} is not in the profile")
        elif ref.kind in ("bullet", "project") and mention.key not in cited_skills:
            report.error(
                ref.path,
                "tech_not_in_sources",
                f"{mention.term!r} ({mention.key}) is not a skill of the cited facts",
            )


def _has_term(text: str, term: str) -> bool:
    return re.search(rf"(?<![0-9a-z]){re.escape(term)}(?![0-9a-z])", text) is not None


def _check_verbs(ref: LineRef, cited: list[FactRef], vocab: Vocabulary, report: Report) -> None:
    if not cited:
        return  # summaries cite the owner's own summary text, which has no scope
    strongest = max(SCOPE_RANK[f.fact.scope] for f in cited)
    names = {rank: scope for scope, rank in SCOPE_RANK.items()}
    for token in tokens(ref.line.text):
        needed = vocab.verbs.get(fold(token.text))
        if needed is not None and needed > strongest:
            report.error(
                ref.path,
                "verb_too_strong",
                f"{token.text!r} claims '{names[needed]}', the cited facts only support "
                f"'{names[strongest]}'",
            )


def _check_names(ref: LineRef, vocab: Vocabulary, report: Report) -> None:
    """A capitalized word that isn't opening a sentence must come from the profile."""
    spans = [(m.start, m.end) for m in vocab.terms.find(ref.line.text)]
    for token in tokens(ref.line.text):
        if token.sentence_start or not token.text[0].isupper():
            continue
        if any(start <= token.start < end for start, end in spans):
            continue  # a technology: checked above
        if not _known_word(token.text, vocab.names):
            report.error(
                ref.path,
                "unknown_name",
                f"{token.text!r} is not in the profile (company, school, certification or name?)",
            )


def _known_word(word: str, names: frozenset[str]) -> bool:
    folded = fold(word)  # also turns curly apostrophes straight
    parts = [folded, *folded.replace("'s", "").split("-")]
    for raw in parts:
        part = raw.strip("'")
        candidates = {part, part.removesuffix("s"), part.removesuffix("es")}
        if candidates & names:
            return True
    return False


def _check_style(draft: CVContent, report: Report) -> None:
    openings: Counter[str] = Counter()
    for r, block in enumerate(draft.roles):
        in_role: Counter[str] = Counter()
        for b, bullet in enumerate(block.bullets):
            path = f"roles[{r}].bullets[{b}]"
            if len(bullet.text) > MAX_BULLET_CHARS:
                report.warn(
                    path,
                    "long_bullet",
                    f"{len(bullet.text)} characters, aim for under {MAX_BULLET_CHARS}",
                )
            first = next(iter(tokens(bullet.text)), None)
            if first is None:
                continue
            verb = fold(first.text)
            in_role[verb] += 1
            openings[verb] += 1
            if in_role[verb] == 2:  # noqa: PLR2004
                report.warn(
                    path, "repeated_verb", f"{first.text!r} already opens a bullet in this role"
                )
    for verb, count in openings.items():
        if count > 2:  # noqa: PLR2004
            report.warn("roles", "repeated_verb", f"{verb!r} opens {count} bullets")


def drop_invalid(
    content: CVContent, report: Report, index: ProfileIndex
) -> tuple[CVContent, list[str]]:
    """Remove what still fails after the retry (§6.4): lines are dropped, never re-sourced.

    A wrong role title is replaced by the profile's own title; unknown roles and IDs are removed.
    Returns the cleaned content and the paths that were dropped or replaced.
    """
    bad = report.error_paths()
    dropped: list[str] = []
    fixed = content.model_copy(deep=True)
    if "headline" in bad:
        newest = index.roles_by_recency()[0]
        fixed.headline = type(fixed.headline)(text=newest.title, sources=[newest.id])
        dropped.append("headline (replaced by the current role's title)")
    fixed.summary = _keep(fixed.summary, "summary", bad, dropped)
    fixed.projects = _keep(fixed.projects, "projects", bad, dropped)
    roles: list[RoleBlock] = []
    for r, block in enumerate(fixed.roles):
        role = index.experience.get(block.experience_id)
        if role is None or any(b.experience_id == block.experience_id for b in roles):
            dropped.append(f"roles[{r}]")
            continue
        if f"roles[{r}].title" in bad:
            block.title = role.title
            dropped.append(f"roles[{r}].title (replaced by the profile's title)")
        block.bullets = _keep(block.bullets, f"roles[{r}].bullets", bad, dropped)
        roles.append(block)
    fixed.roles = roles
    fixed.skills = [s for s in dict.fromkeys(fixed.skills) if s in index.skills]
    fixed.education = [e for e in fixed.education if e in {x.id for x in index.profile.education}]
    fixed.certifications = [
        c for c in fixed.certifications if c in {x.id for x in index.profile.certifications}
    ]
    return fixed, dropped


def _keep[T](lines: list[T], prefix: str, bad: set[str], dropped: list[str]) -> list[T]:
    kept: list[T] = []
    for i, line in enumerate(lines):
        if f"{prefix}[{i}]" in bad:
            dropped.append(f"{prefix}[{i}]")
        else:
            kept.append(line)
    return kept
