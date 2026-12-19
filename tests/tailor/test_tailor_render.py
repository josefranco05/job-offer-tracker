"""Rendering: real PDFs through Typst, page fitting and the ATS read-back (tailor/CLAUDE.md §7)."""

from __future__ import annotations

import pytest
from tailor_support import line, make_draft

from candidate.profile import ProfileIndex
from common.text import squash
from tailor.draft import Draft, Line
from tailor.make import send_name
from tailor.render.ats_check import Expected, check_pdf, extract_text
from tailor.render.typst import (
    MIN_MARGIN_CM,
    build_document,
    compile_pdf,
    format_span,
    render,
    skill_label,
)

SPECIAL = "Typst chars stay text: #set page(width: 1cm) *bold* _it_ $x^2$ @ref <lbl> \\ `raw` ] ["


def _check(draft: Draft, index: ProfileIndex) -> tuple[str, object]:
    rendered = render(draft, index)
    expected = Expected.from_document(
        build_document(rendered.draft, index), draft.keywords, draft.pages
    )
    report = check_pdf(rendered.pdf, expected)
    text, _ = extract_text(rendered.pdf)
    return text, report


def test_pdf_passes_ats_check_with_special_characters(draft: Draft, index: ProfileIndex) -> None:
    draft.roles[0].bullets.append(Line(text=SPECIAL, sources=["norte-api"]))
    text, report = _check(draft, index)
    assert report.ok, report.problems  # type: ignore[attr-defined]
    assert squash(SPECIAL) in squash(text)  # printed literally, not interpreted
    assert "Valentina Ríos Moreno" in text
    assert "valentina.rios@example.com" in text
    assert "https://github.com/example-vrios" in text  # full URLs as plain text
    assert "Mar 2022 – Present" in text
    assert report.keywords_found == ["Python", "Postgres", "Kubernetes"]  # type: ignore[attr-defined]
    assert "PostgreSQL (Postgres)" in text  # the offer's wording, through an alias


def test_spanish_headings_and_dates(index: ProfileIndex) -> None:
    draft = make_draft(index, language="es")
    text, report = _check(draft, index)
    assert report.ok, report.problems  # type: ignore[attr-defined]
    for heading in ("Perfil profesional", "Experiencia", "Habilidades", "Educación", "Idiomas"):
        assert heading in text
    assert "mar. 2022 – actualidad" in text
    assert "Español" not in text  # language names come from the profile as written
    assert "Spanish (nativo)" in text


def test_page_fitting_drops_projects_first_then_older_bullets(index: ProfileIndex) -> None:
    draft = make_draft(index, pages=1)
    for role in draft.roles:
        role.bullets = [line(f.text, f.id) for f in index.experience[role.experience_id].facts]
    draft.projects = [line(f.text, f.id) for p in index.profile.projects for f in p.facts]
    rendered = render(draft, index)
    assert rendered.pages == 1
    assert rendered.dropped[:2] == ["projects[1]", "projects[0]"]
    older = [d for d in rendered.dropped if d.startswith("exp-tropico")]
    first_recent = next(
        i
        for i, d in enumerate(rendered.dropped)
        if d.startswith(("exp-norte", "exp-cafetal", "exp-andes"))
    )
    assert len(older) == 4  # every bullet of the oldest role went before any recent one
    assert max(rendered.dropped.index(d) for d in older) < first_recent
    assert all(b.bullets for b in rendered.draft.roles if b.experience_id != "exp-tropico")
    assert draft.projects  # the draft itself is untouched


def test_ats_check_catches_missing_content(draft: Draft, index: ProfileIndex) -> None:
    rendered = render(draft, index)
    document = build_document(rendered.draft, index)
    expected = Expected.from_document(document, ["Elixir"], max_pages=2)
    report = check_pdf(rendered.pdf, expected)
    assert report.ok and report.keywords_missing == ["Elixir"]

    broken = Expected(
        name="Someone Else",
        email="other@example.com",
        headings=["Publications"],
        companies=["Initech"],
        role_dates=[("Norte Pagos", "Jan 1999 – Feb 1999")],
        keywords=[],
        max_pages=0,
    )
    problems = check_pdf(rendered.pdf, broken).problems
    assert any("pages" in p for p in problems)
    assert "name not found in the extracted text" in problems
    assert "email not found in the extracted text" in problems
    assert any("Publications" in p for p in problems)
    assert any("Initech" in p for p in problems)
    assert any("not next to" in p for p in problems)


def test_ats_check_flags_garbled_glyphs(draft: Draft, index: ProfileIndex) -> None:
    draft.summary[0].text += " \ue000"  # private-use glyph: what broken fonts extract to
    rendered = render(draft, index)
    expected = Expected.from_document(build_document(rendered.draft, index), [], 2)
    assert any("garbled" in p for p in check_pdf(rendered.pdf, expected).problems)


def test_margins_and_size_have_floors(draft: Draft, index: ProfileIndex) -> None:
    document = build_document(draft, index) | {"margin_cm": MIN_MARGIN_CM - 0.1}
    with pytest.raises(ValueError, match="minimum"):
        compile_pdf(document)


def test_unknown_ids_are_skipped_not_rendered(draft: Draft, index: ProfileIndex) -> None:
    draft.skills.append("cobol")
    draft.roles[0].experience_id = "exp-nowhere"
    document = build_document(draft, index)
    assert all("cobol" not in g["items"].lower() for g in document["skills"])
    assert "exp-nowhere" not in str(document)


@pytest.mark.parametrize(
    ("start", "end", "lang", "expected"),
    [
        ("2022-03", None, "en", "Mar 2022 – Present"),
        ("2022-03", None, "es", "mar. 2022 – actualidad"),
        ("2019-06", "2022-02", "es", "jun. 2019 – feb. 2022"),
        ("2010", "2014", "en", "2010 – 2014"),
    ],
)
def test_format_span(start: str, end: str | None, lang: str, expected: str) -> None:
    assert format_span(start, end, lang) == expected  # type: ignore[arg-type]


def test_skill_label_uses_offer_wording_only_through_aliases() -> None:
    assert skill_label("PostgreSQL", ["Postgres"], ["postgres"]) == "PostgreSQL (Postgres)"
    assert skill_label("PostgreSQL", ["Postgres"], ["PostgreSQL"]) == "PostgreSQL"
    assert skill_label("PostgreSQL", [], ["Postgres"]) == "PostgreSQL"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Valentina Ríos Moreno", "Valentina_Rios_CV_Acme_Pagos.pdf"),
        ("María José Pérez Gómez", "Maria_Perez_CV_Acme_Pagos.pdf"),
        ("Ana Díaz", "Ana_Diaz_CV_Acme_Pagos.pdf"),
    ],
)
def test_send_name(name: str, expected: str) -> None:
    assert send_name(name, "Acme Pagos") == expected
