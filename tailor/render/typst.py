"""Draft + profile → PDF through Typst, within the page limit (tailor/CLAUDE.md §7).

The draft reaches Typst as JSON in ``sys_inputs``; it's never interpolated into Typst source.
Contact details are added here, at render time, and nowhere earlier (§2 rule 5).
"""

from __future__ import annotations

import io
import json
import logging
from dataclasses import dataclass, field
from importlib.resources import as_file, files
from typing import Any

import pypdf
import typst

from candidate.profile import ProfileIndex
from common.text import fold
from schemas.analysis import Language
from schemas.profile import parse_year_month
from tailor.draft import Draft

log = logging.getLogger(__name__)

TEMPLATE = files("tailor") / "templates" / "cv.typ"
# Sans fonts that extract cleanly; Typst takes the first one installed.
FONTS = ["Arial", "Helvetica", "Liberation Sans", "Arimo", "DejaVu Sans", "Noto Sans"]
SIZE_PT = 10.5
MARGIN_CM = 1.7
# Hard floors from §7: page fitting drops content, it never shrinks below these.
MIN_SIZE_PT = 10.0
MIN_MARGIN_CM = 1.5
RECENT_ROLES = 3  # always shown with their bullets (§6.2)

HEADINGS: dict[Language, dict[str, str]] = {
    "en": {
        "summary": "Summary",
        "skills": "Skills",
        "experience": "Experience",
        "projects": "Projects",
        "education": "Education",
        "certifications": "Certifications",
        "languages": "Languages",
    },
    "es": {
        "summary": "Perfil profesional",
        "skills": "Habilidades",
        "experience": "Experiencia",
        "projects": "Proyectos",
        "education": "Educación",
        "certifications": "Certificaciones",
        "languages": "Idiomas",
    },
}
CATEGORIES: dict[Language, dict[str, str]] = {
    "en": {
        "language": "Programming languages",
        "framework": "Frameworks",
        "data": "Data",
        "cloud": "Cloud",
        "devops": "DevOps",
        "ai": "AI",
        "practice": "Practices",
        "tool": "Tools",
    },
    "es": {
        "language": "Lenguajes de programación",
        "framework": "Frameworks",
        "data": "Datos",
        "cloud": "Nube",
        "devops": "DevOps",
        "ai": "IA",
        "practice": "Prácticas",
        "tool": "Herramientas",
    },
}
MONTHS: dict[Language, list[str]] = {
    "en": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    "es": [
        "ene.",
        "feb.",
        "mar.",
        "abr.",
        "may.",
        "jun.",
        "jul.",
        "ago.",
        "sept.",
        "oct.",
        "nov.",
        "dic.",
    ],
}
EN_DASH = "\u2013"
PRESENT: dict[Language, str] = {"en": "Present", "es": "actualidad"}
LEVELS_ES = {"native": "nativo", "fluent": "fluido", "basic": "básico"}


def format_month(value: str, lang: Language) -> str:
    year, month = parse_year_month(value)
    return str(year) if len(value) == 4 else f"{MONTHS[lang][month - 1]} {year}"  # noqa: PLR2004


def format_span(start: str, end: str | None, lang: Language) -> str:
    """``Mar 2022 - Present`` / ``mar. 2022 - actualidad``, with an en dash."""
    return (
        f"{format_month(start, lang)} {EN_DASH} {format_month(end, lang) if end else PRESENT[lang]}"
    )


def skill_label(name: str, aliases: list[str], keywords: list[str]) -> str:
    """The profile's name, plus the offer's wording when that wording is an alias (§2 rule 3)."""
    wanted = {fold(k).strip() for k in keywords}
    used = [a for a in aliases if fold(a).strip() in wanted and fold(a) != fold(name)]
    return f"{name} ({used[0]})" if used else name


def build_document(draft: Draft, index: ProfileIndex) -> dict[str, Any]:
    """The JSON the template reads. Unknown IDs are skipped (the validator reports them)."""
    lang = draft.language
    person = index.profile.person
    contact = [" | ".join(p for p in (person.location, person.email, person.phone) if p)]
    contact += [f"{link.label}: {link.url}" for link in person.links]

    groups: dict[str, list[str]] = {}
    for skill_id in draft.skills:
        skill = index.skills.get(skill_id)
        if skill is not None:
            label = skill_label(skill.name, skill.aliases, draft.keywords)
            groups.setdefault(skill.category, []).append(label)

    roles = []
    for block in _roles_in_order(draft, index):
        role = index.experience[block.experience_id]
        roles.append(
            {
                "title": block.title,
                "company": role.company,
                "location": role.location,
                "dates": format_span(role.start, role.end, lang),
                "bullets": [b.text for b in block.bullets],
            }
        )

    projects: dict[str, dict[str, Any]] = {}
    for line in draft.projects:
        owner = next((index.facts[s].owner_id for s in line.sources if s in index.facts), None)
        if owner is None or owner not in index.projects:
            continue
        project = index.projects[owner]
        entry = projects.setdefault(owner, {"name": project.name, "url": project.url, "lines": []})
        entry["lines"].append(line.text)

    education = [e for e in index.profile.education if e.id in set(draft.education)]
    certs = [c for c in index.profile.certifications if c.id in set(draft.certifications)]
    languages = " | ".join(
        f"{lng.name} ({LEVELS_ES.get(lng.level.lower(), lng.level) if lang == 'es' else lng.level})"
        for lng in person.languages
    )
    return {
        "lang": lang,
        "paper": "a4",
        "fonts": FONTS,
        "size_pt": SIZE_PT,
        "margin_cm": MARGIN_CM,
        "name": person.name,
        "headline": draft.headline.text,
        "contact": contact,
        "headings": HEADINGS[lang],
        "summary": [line.text for line in draft.summary],
        "skills": [
            {"label": CATEGORIES[lang][category], "items": ", ".join(items)}
            for category, items in groups.items()
        ],
        "roles": roles,
        "projects": list(projects.values()),
        "education": [
            {
                "degree": e.degree,
                "school": e.school,
                "dates": format_span(e.start, e.end, lang)
                if e.end
                else format_month(e.start, lang),
            }
            for e in education
        ],
        "certifications": [
            {"name": c.name, "issuer": c.issuer, "date": format_month(c.date, lang)} for c in certs
        ],
        "languages": languages,
    }


def _roles_in_order(draft: Draft, index: ProfileIndex) -> list[Any]:
    """Known roles, most recent first: ATS parsers expect reverse-chronological order."""
    order = {r.id: i for i, r in enumerate(index.roles_by_recency())}
    known = [b for b in draft.roles if b.experience_id in index.experience]
    return sorted(known, key=lambda b: order[b.experience_id])


def compile_pdf(document: dict[str, Any]) -> bytes:
    if document["size_pt"] < MIN_SIZE_PT or document["margin_cm"] < MIN_MARGIN_CM:
        raise ValueError("font size or margins below the §7 minimum")
    with as_file(TEMPLATE) as path:
        pdf, warnings = typst.compile_with_warnings(
            str(path), sys_inputs={"data": json.dumps(document, ensure_ascii=False)}
        )
    for warning in warnings:
        if "unknown font family" not in str(warning):  # the font list has fallbacks on purpose
            log.warning("typst warning", extra={"warning": str(warning)[:200]})
    return bytes(pdf)


def page_count(pdf: bytes) -> int:
    return len(pypdf.PdfReader(io.BytesIO(pdf)).pages)


@dataclass
class Rendered:
    pdf: bytes
    pages: int
    draft: Draft  # what was printed, after page fitting
    dropped: list[str] = field(default_factory=list)  # paths of what page fitting removed


def render(draft: Draft, index: ProfileIndex) -> Rendered:
    """Compile; while over ``draft.pages``, drop content in the §7 order and compile again."""
    fitted = draft.model_copy(deep=True)
    dropped: list[str] = []
    while True:
        pdf = compile_pdf(build_document(fitted, index))
        pages = page_count(pdf)
        if pages <= draft.pages:
            return Rendered(pdf, pages, fitted, dropped)
        step = _drop_one(fitted, index)
        if step is None:  # nothing left to drop: the ATS check reports the page count
            return Rendered(pdf, pages, fitted, dropped)
        dropped.append(step)


def _drop_one(draft: Draft, index: ProfileIndex) -> str | None:
    """Remove one item: projects first, then older roles' bullets, then the lowest-ranked bullets.

    Bullets are ranked by position: the writer puts the most relevant first (§6.3).
    """
    if draft.projects:
        draft.projects.pop()
        return f"projects[{len(draft.projects)}]"
    recent = {r.id for r in index.roles_by_recency()[:RECENT_ROLES]}
    blocks = _roles_in_order(draft, index)
    for block in reversed(blocks):  # oldest first
        if block.experience_id not in recent and block.bullets:
            block.bullets.pop()
            return f"{block.experience_id}.bullets[{len(block.bullets)}]"
    longest = max(
        (b for b in blocks if len(b.bullets) > 1), key=lambda b: len(b.bullets), default=None
    )
    if longest is None:
        return None
    longest.bullets.pop()
    return f"{longest.experience_id}.bullets[{len(longest.bullets)}]"
