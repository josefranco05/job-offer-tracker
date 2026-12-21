"""Write the CV from the selected facts: one ``tailor_write`` call, validated (§6.3, §6.4).

The writer sees the analysis, the selected facts and the summaries; never contact details. If its
answer has errors, or lines copied from their facts or longer than them, it gets one retry with the
list; whatever still has errors is dropped and reported, never fixed by inventing a source.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from candidate.profile import ProfileIndex
from llm.base import LLMProvider, Prompt
from schemas.analysis import Language, OfferAnalysis
from tailor.draft import CVContent, Line, LineRef, RoleBlock, iter_lines
from tailor.select import RECENT_ROLES, Selection
from tailor.validate import (
    COPIED,
    PADDED,
    Report,
    Vocabulary,
    check_line,
    drop_invalid,
    validate_draft,
)

MAX_PROBLEMS_IN_RETRY = 40

SYSTEM_PROMPT = """\
You write the content of a CV for one job offer from a database of facts about the candidate.
The facts are the candidate's raw notes, not CV text: your job is to turn them into a CV written
for this offer. Copying a fact's sentences is a failure, and so is claiming more than it says.

How to tailor:
- First work out what this offer cares about most: its must-have requirements, its domain, the
  kind of work. Let that decide what you pick, what comes first and what each line stresses.
- Rewrite every bullet and project line in new words and a new sentence structure. Open with the
  part of the fact that matters to this offer, and cut details that don't help here.
- Say what was done, how, and what came of it. When a fact has a result or a metric, keep it:
  cut background before you cut a result.
- Merge facts of the same role when together they make one stronger line, and cite them all.
- Change the wording, never the content. Don't add a purpose, benefit, user or quality the fact
  doesn't state. A short fact stays a short line: "Built APIs with FastAPI" must not become
  "Built APIs with FastAPI to connect internal systems".
- Keep words that limit the candidate's part: "helped", "contributed to", "with the team".
- The offer tells you what to stress, not what the candidate did. Never turn a requirement into
  a claim ("troubleshoots existing codebases") unless a cited fact says it.
- Two different offers should get visibly different CVs from the same facts.

Example. Fact: "Built a tool in Python that checks invoices against purchase orders. It runs every
night and replaced 3 hours of manual work by the finance team."
Copied (wrong): "Built a tool in Python that checks invoices against purchase orders."
For a backend offer: "Automated invoice checks against purchase orders with a nightly Python job,
replacing 3 hours of manual work."
For a finance systems offer: "Saved the finance team 3 hours of manual work by automating the
matching of invoices to purchase orders in Python."

Hard rules (a deterministic validator rejects any line that breaks them):
1. Every line has `sources`: the IDs of the facts or summaries it comes from, taken only from the
   input. A bullet cites facts of its own role only; a project line cites that project's facts.
2. Never add an employer, school, certification, title, date, metric, technology or
   responsibility that the cited facts don't contain. Don't mention the company you apply to.
3. Numbers appear exactly as in the cited facts' `metrics`. Never round, combine or estimate.
4. Technologies: use the names in the input. Use the offer's wording for a technology only when
   it is one of that skill's `aliases`. A technology may appear in a bullet only if one of the
   cited facts lists it in `skills` or names it in its text.
5. A verb may not claim more than the cited facts' `scope`:
   contributed -> contributed, collaborated, helped, supported;
   built -> built, developed, designed, implemented, migrated, automated (and weaker);
   owned -> owned, drove, architected, established (and weaker);
   led -> led, managed, directed (and weaker).
6. A role's `title` is exactly that role's `title` or one of its `titles_alt`.
7. Requirements the facts don't support stay out of the CV. Never hint at them.

Style:
- Strong, accurate verbs. In each role, the facts most relevant to the offer come first.
- No filler ("passionate", "rockstar", "results-driven", "dynamic"), no first person.
- Past tense for past roles; past tense is also fine for the current role.
- Each bullet one or two lines (under 200 characters). Don't open two bullets of a role with the
  same verb.
- headline: a short professional headline for this offer, cited (a role ID or a summary ID).
- summary: 2 or 3 short lines for this offer, rewritten from the summaries and the strongest
  relevant facts. Don't paste a summary.
- skills: skill IDs from the input, most relevant to the offer first, at most 20.
- roles: include every role given, most recent first. The three most recent get 3 to 6 bullets;
  older roles get 1 or 2, or none if irrelevant.
- projects: only if relevant; one line each.
- education and certifications: their IDs.

Language: write in the language given in `language`. For "es": natural, professional Colombian
Spanish; technology names stay in English (Python, Kubernetes); bullets open with a past-tense
verb in third person, without pronouns ("Diseñó", "Lideró", "Migró"), consistently.
"""

COVER_PROMPT = """\
You write a short cover note (120 to 180 words, 2 or 3 paragraphs) for one job offer, from a
database of facts about the candidate. First person is fine here.

Every paragraph has `sources`: the IDs of the facts or summaries it uses, from the input only.
Never add an employer, title, date, metric, technology or responsibility the cited facts don't
contain; numbers exactly as in their `metrics`; verbs no stronger than their `scope`. Don't claim
skills for requirements the facts don't support. Write in the language given in `language`
(Colombian professional Spanish for "es", technology names in English). No contact details, no
greeting line, no signature.
"""


class CoverNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paragraphs: list[Line] = Field(default_factory=list)


@dataclass
class WriteResult:
    content: CVContent
    report: Report
    dropped: list[str] = field(default_factory=list)
    attempts: int = 1
    added: list[str] = field(default_factory=list)  # deterministic fill-ins, for the owner to see


def writer_input(
    analysis: OfferAnalysis,
    selection: Selection,
    index: ProfileIndex,
    *,
    language: Language,
    pages: int,
) -> dict[str, Any]:
    """Everything the writer may use, and nothing else (no contact details: §2 rule 5)."""
    profile = index.profile
    skills = selection.skill_ids
    return {
        "language": language,
        "pages": pages,
        "offer": analysis.model_dump(mode="json"),
        "roles": [
            {
                "id": role.id,
                "company": role.company,
                "title": role.title,
                "titles_alt": role.titles_alt,
                "start": role.start,
                "end": role.end,
                "industry": role.industry,
                "context": role.context,
            }
            for role in index.roles_by_recency()
            if role.id in selection.roles
        ],
        "facts": [
            {
                "id": f.ref.fact.id,
                "of": f.ref.owner_id,
                "text": f.ref.fact.text,
                "skills": f.ref.fact.skills,
                "metrics": f.ref.fact.metrics,
                "scope": f.ref.fact.scope,
            }
            for f in selection.facts
        ],
        "projects": [
            {"id": p.id, "name": p.name}
            for p in profile.projects
            if any(f.ref.owner_id == p.id for f in selection.facts)
        ],
        "summaries": [{"id": s.id, "text": s.text} for s in selection.summaries],
        "skills": [
            {"id": s.id, "name": s.name, "aliases": s.aliases, "category": s.category}
            for s in profile.skills
            if s.id in skills
        ],
        "education": [
            {"id": e.id, "degree": e.degree, "school": e.school} for e in profile.education
        ],
        "certifications": [{"id": c.id, "name": c.name} for c in profile.certifications],
    }


def writer_prompt(
    data: dict[str, Any],
    *,
    offer_id: str | None,
    previous: CVContent | None = None,
    problems: list[str] | None = None,
) -> Prompt:
    user = json.dumps(data, ensure_ascii=False, indent=1)
    if previous is not None and problems:
        # After the unchanged input, so the retry still hits the provider's prefix cache.
        listing = "\n".join(f"- {p}" for p in problems[:MAX_PROBLEMS_IN_RETRY])
        user += (
            f"\n\nYour previous answer:\n{previous.model_dump_json()}\n\n"
            f"Problems in it, by path (counting from 0):\n{listing}\n"
            "Write the whole CV again, fixing these lines and keeping the rest. Reword a copied "
            "line for this offer. Drop a line rather than cite a source that doesn't support it."
        )
    return Prompt(system=SYSTEM_PROMPT, user=user, purpose="tailor_write", offer_id=offer_id)


def check_given(content: CVContent, data: dict[str, Any], report: Report) -> None:
    """The writer may only cite the IDs it was given (§6.2)."""
    _check_sources_given(list(iter_lines(content)), data, report)
    for skill in content.skills:
        if skill not in {s["id"] for s in data["skills"]}:
            report.error("skills", "not_given", f"skill {skill!r} was not in the input")


def _given_ids(data: dict[str, Any]) -> set[str]:
    given = {f["id"] for f in data["facts"]} | {s["id"] for s in data["summaries"]}
    return given | {r["id"] for r in data["roles"]} | {s["id"] for s in data["skills"]}


def _check_sources_given(refs: list[LineRef], data: dict[str, Any], report: Report) -> None:
    given = _given_ids(data)
    for ref in refs:
        for source in ref.line.sources:
            if source not in given:
                report.error(ref.path, "not_given", f"source {source!r} was not in the input")


def _validate(
    content: CVContent, data: dict[str, Any], index: ProfileIndex, vocab: Vocabulary
) -> Report:
    report = validate_draft(content, index, vocab)
    check_given(content, data, report)
    return report


async def write_content(
    llm: LLMProvider,
    data: dict[str, Any],
    index: ProfileIndex,
    vocab: Vocabulary,
    *,
    offer_id: str | None,
) -> WriteResult:
    content = await llm.structured(writer_prompt(data, offer_id=offer_id), CVContent)
    report = _validate(content, data, index, vocab)
    attempts = 1
    problems = [f for f in report.findings if f.level == "error" or f.code in (COPIED, PADDED)]
    if problems:
        listing = [f"{f.path}: {f.message}" for f in problems]
        content = await llm.structured(
            writer_prompt(data, offer_id=offer_id, previous=content, problems=listing), CVContent
        )
        report = _validate(content, data, index, vocab)
        attempts = 2
    dropped: list[str] = []
    if not report.ok:
        content, dropped = drop_invalid(content, report, index)
        # Lines citing IDs outside the input were dropped by path; skills by membership.
        given_skills = {s["id"] for s in data["skills"]}
        content.skills = [s for s in content.skills if s in given_skills]
    added = complete(content, data, index)
    return WriteResult(content, validate_draft(content, index, vocab), dropped, attempts, added)


def complete(content: CVContent, data: dict[str, Any], index: ProfileIndex) -> list[str]:
    """Deterministic fill-ins, all straight from the profile:

    - a recent role the writer left out gets its best selected facts, verbatim;
    - an empty skills list gets the selected skills; empty education gets all of it.
    """
    added: list[str] = []
    present = {b.experience_id for b in content.roles}
    facts_by_role: dict[str, list[dict[str, Any]]] = {}
    for fact in data["facts"]:
        facts_by_role.setdefault(fact["of"], []).append(fact)
    for role in index.roles_by_recency()[:RECENT_ROLES]:
        if role.id in present:
            continue
        bullets = [
            Line(text=f["text"], sources=[f["id"]]) for f in facts_by_role.get(role.id, [])[:3]
        ]
        content.roles.append(RoleBlock(experience_id=role.id, title=role.title, bullets=bullets))
        added.append(f"role {role.id} (its facts, verbatim)")
    order = {r.id: i for i, r in enumerate(index.roles_by_recency())}
    content.roles.sort(key=lambda b: order.get(b.experience_id, len(order)))
    if not content.skills:
        content.skills = [s["id"] for s in data["skills"]][:20]
        added.append("skills (all selected)")
    if not content.education and index.profile.education:
        content.education = [e.id for e in index.profile.education]
        added.append("education (all)")
    return added


async def write_cover_note(
    llm: LLMProvider,
    data: dict[str, Any],
    index: ProfileIndex,
    vocab: Vocabulary,
    *,
    offer_id: str | None,
) -> tuple[list[Line], list[str]]:
    """The optional cover note, under the CV's sourcing rules. Returns (paragraphs, dropped)."""
    prompt = Prompt(
        system=COVER_PROMPT,
        user=json.dumps(data, ensure_ascii=False, indent=1),
        purpose="tailor_write",
        offer_id=offer_id,
    )
    note = await llm.structured(prompt, CoverNote)
    refs = [LineRef(f"cover_note[{i}]", p, "cover") for i, p in enumerate(note.paragraphs)]
    report = Report()
    for ref in refs:
        check_line(ref, index, vocab, report)
    _check_sources_given(refs, data, report)
    bad = report.error_paths()
    return [r.line for r in refs if r.path not in bad], [r.path for r in refs if r.path in bad]
