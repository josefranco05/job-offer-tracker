"""Deterministic validation, table-driven and adversarial (tailor/CLAUDE.md §6.4, §10)."""

from __future__ import annotations

import pytest
from tailor_support import line, valid_content

from candidate.profile import ProfileIndex
from tailor.draft import CVContent, Draft, Line, RoleBlock
from tailor.validate import Vocabulary, drop_invalid, validate_draft

# (case, bullet text, sources, expected error code or None). The bullet goes into the role that
# owns its first source fact, or into the Cafetal role (exp-cafetal) when told so below.
CASES: list[tuple[str, str, list[str], str | None]] = [
    # numbers
    ("verbatim fact", "Added Redis caching to the tracking API, lowering median latency by 60%.",
     ["cafetal-redis"], None),
    ("invented metric", "Added Redis caching to the tracking API, lowering median latency by 75%.",
     ["cafetal-redis"], "invented_number"),
    ("metric in words", "Added Redis caching, lowering median latency by sixty percent.",
     ["cafetal-redis"], None),
    ("percent with a space", "Added Redis caching, lowering median latency by 60 %.",
     ["cafetal-redis"], None),
    ("invented number in words", "Built the route assignment service in Django and Celery for five cities.",
     ["cafetal-routing"], "invented_number"),
    ("multiplier not in metrics", "Added Redis caching, making the tracking API 2x faster.",
     ["cafetal-redis"], "invented_number"),
    ("multiplier in words", "Added Redis caching, making the tracking API two times faster.",
     ["cafetal-redis"], "invented_number"),
    # verbs vs scope
    ("led over contributed", "Led the GraphQL resolvers of the merchant dashboard backend.",
     ["cafetal-graphql"], "verb_too_strong"),
    ("built over contributed", "Built GraphQL resolvers for the merchant dashboard backend.",
     ["cafetal-graphql"], "verb_too_strong"),
    ("contributed verb on contributed fact", "Contributed GraphQL resolvers to the merchant dashboard.",
     ["cafetal-graphql"], None),
    ("weaker verb is fine", "Developed the shipment search on Elasticsearch for support.",
     ["cafetal-search"], None),
    ("led in Spanish over built", "Lideró el servicio de asignación de rutas en Django y Celery.",
     ["cafetal-routing"], "verb_too_strong"),
    # technologies
    ("technology the profile lacks", "Built the route assignment service in Rust for 3 cities.",
     ["cafetal-routing"], "unknown_tech"),
    ("profile skill not in the cited facts", "Built the route assignment service on Kubernetes.",
     ["cafetal-routing"], "tech_not_in_sources"),
    ("valid alias", "Split the monolith into 6 microservices in Docker containers behind REST.",
     ["cafetal-microservices"], None),
    ("alias of a skill not cited", "Added Redis caching to the tracking API on K8s.",
     ["cafetal-redis"], "tech_not_in_sources"),
    ("tech named in the cited fact's text", "Built AWS Lambda functions ingesting files from S3.",
     ["andes-lambda"], None),
    ("Spanish line, English technology", "Construyó el servicio de asignación de rutas en Django y Celery para 3 ciudades.",
     ["cafetal-routing"], None),
    # names
    ("fake employer", "Built the route assignment service for Rappi in Django.",
     ["cafetal-routing"], "unknown_name"),
    ("real employer from the profile", "Built the route assignment service at Cafetal Logística in Django.",
     ["cafetal-routing"], None),
    ("fake school", "Built the route assignment service in Django, trained at Stanford.",
     ["cafetal-routing"], "unknown_name"),
    # sources
    ("no sources", "Built the route assignment service in Django.", [], "missing_source"),
    ("unknown source", "Built the route assignment service in Django.", ["made-up"], "unknown_source"),
    ("fact of another role", "Led the redesign of the payments ledger on PostgreSQL.",
     ["norte-ledger"], "wrong_role"),
    ("bullet citing only a summary", "Backend engineer focused on Python services.",
     ["sum-backend"], "bullet_without_facts"),
]  # fmt: skip


IN_CAFETAL = {"fact of another role"}


def _with_bullet(
    index: ProfileIndex, text: str, sources: list[str], role: str | None = None
) -> CVContent:
    content = valid_content(index)
    owner = index.facts[sources[0]].owner_id if sources and sources[0] in index.facts else None
    target = role or owner or "exp-cafetal"
    block = next(b for b in content.roles if b.experience_id == target)
    block.bullets = [Line(text=text, sources=sources)]
    return content


@pytest.mark.parametrize(("case", "text", "sources", "code"), CASES, ids=[c[0] for c in CASES])
def test_bullet(
    case: str,
    text: str,
    sources: list[str],
    code: str | None,
    *,
    index: ProfileIndex,
    vocab: Vocabulary,
) -> None:
    role = "exp-cafetal" if case in IN_CAFETAL else None
    report = validate_draft(_with_bullet(index, text, sources, role), index, vocab)
    codes = {f.code for f in report.errors}
    if code is None:
        assert report.ok, report.errors
    else:
        assert code in codes, report.errors
        assert all(f.path.endswith("bullets[0]") for f in report.errors)


def test_valid_content_is_clean(index: ProfileIndex, vocab: Vocabulary) -> None:
    report = validate_draft(valid_content(index), index, vocab)
    assert report.ok, report.errors


def test_messages_never_quote_the_line(index: ProfileIndex, vocab: Vocabulary) -> None:
    text = "Built the secret route service for Rappi in Rust for 9 cities."
    report = validate_draft(_with_bullet(index, text, ["cafetal-routing"]), index, vocab)
    assert report.errors
    assert all("secret route service" not in f.message for f in report.findings)


@pytest.mark.parametrize(
    ("title", "ok"),
    [("Backend Engineer", True), ("Software Engineer II", True), ("Staff Backend Engineer", False)],
)
def test_role_titles(title: str, ok: bool, index: ProfileIndex, vocab: Vocabulary) -> None:
    content = valid_content(index)
    content.roles[1].title = title
    report = validate_draft(content, index, vocab)
    assert report.ok is ok
    if not ok:
        assert [f.code for f in report.errors] == ["bad_title"]


def test_structure_errors(index: ProfileIndex, vocab: Vocabulary) -> None:
    content = valid_content(index)
    content.roles.append(RoleBlock(experience_id="exp-invented", title="CTO"))
    content.roles.append(content.roles[0].model_copy(deep=True))
    content.skills.append("cobol")
    content.education.append("edu-harvard")
    content.certifications.append("cert-fake")
    codes = sorted(f.code for f in validate_draft(content, index, vocab).errors)
    assert codes == ["duplicate_role", "unknown_id", "unknown_id", "unknown_id", "unknown_role"]


def test_project_lines_must_cite_project_facts(index: ProfileIndex, vocab: Vocabulary) -> None:
    content = valid_content(index)
    content.projects = [line("Built a FastAPI service for card authorizations.", "norte-api")]
    assert {f.code for f in validate_draft(content, index, vocab).errors} == {"project_source"}


def test_summary_may_name_any_profile_skill(index: ProfileIndex, vocab: Vocabulary) -> None:
    content = valid_content(index)
    content.summary = [
        line("Backend engineer working with Python, Kafka and Kubernetes.", "sum-backend")
    ]
    assert validate_draft(content, index, vocab).ok
    content.summary = [line("Backend engineer working with Python and Elixir.", "sum-backend")]
    assert {f.code for f in validate_draft(content, index, vocab).errors} == {"unknown_tech"}


def test_skill_years_back_a_summary_number(index: ProfileIndex, vocab: Vocabulary) -> None:
    content = valid_content(index)
    content.summary = [line("Python engineer with 9 years of experience.", "python", "sum-backend")]
    assert validate_draft(content, index, vocab).ok
    content.summary = [line("Python engineer with 12 years of experience.", "python")]
    assert {f.code for f in validate_draft(content, index, vocab).errors} == {"invented_number"}


def test_warnings(index: ProfileIndex, vocab: Vocabulary) -> None:
    content = valid_content(index)
    long_text = "Added Redis caching to the tracking API, lowering median latency by 60%. " * 4
    content.roles[1].bullets = [
        line(long_text.strip(), "cafetal-redis"),
        line(
            "Built the route assignment service in Django and Celery for 3 cities.",
            "cafetal-routing",
        ),
        line("Built a Go gRPC service for driver location updates.", "cafetal-grpc"),
    ]
    content.roles = content.roles[:2]  # the third most recent role is missing
    report = validate_draft(content, index, vocab, pages=3)
    codes = {f.code for f in report.warnings}
    assert {"long_bullet", "repeated_verb", "recent_role_missing", "too_long"} <= codes
    assert report.ok  # warnings never block


def test_cover_note_length_warning(index: ProfileIndex, vocab: Vocabulary) -> None:
    draft = Draft(
        **valid_content(index).model_dump(),
        company="Acme",
        title="Engineer",
        cover_note=[line("Backend engineer focused on Python services.", "sum-backend")],
    )
    report = validate_draft(draft, index, vocab)
    assert [f.code for f in report.warnings if f.path == "cover_note"] == ["cover_length"]


def test_drop_invalid_removes_lines_and_fixes_titles(
    index: ProfileIndex, vocab: Vocabulary
) -> None:
    content = _with_bullet(index, "Built the route service in Rust.", ["cafetal-routing"])
    content.roles[1].bullets.append(
        line("Built a Go gRPC service for driver location updates.", "cafetal-grpc")
    )
    content.roles[0].title = "Chief Engineer"
    content.headline = line("Headline", "nope")
    content.skills.append("cobol")
    report = validate_draft(content, index, vocab)
    fixed, dropped = drop_invalid(content, report, index)
    assert validate_draft(fixed, index, vocab).ok
    assert fixed.roles[0].title == "Senior Backend Engineer"
    assert [b.sources for b in fixed.roles[1].bullets] == [["cafetal-grpc"]]
    assert fixed.headline.sources == ["exp-norte"]
    assert "cobol" not in fixed.skills
    assert "roles[1].bullets[0]" in dropped


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("{fact}", "copied"),
        (
            "{fact} " + "and gave every other team in the company a better way to work " * 4,
            "padded",
        ),
        ("Cut latency on the tracking API with a cache.", None),
    ],
)
def test_copied_and_padded_lines_are_warnings(
    index: ProfileIndex, vocab: Vocabulary, text: str, code: str | None
) -> None:
    content = valid_content(index, per_role=0)
    content.projects = []
    fact = index.facts["cafetal-redis"].fact.text
    content.roles[1].bullets = [Line(text=text.format(fact=fact), sources=["cafetal-redis"])]
    report = validate_draft(content, index, vocab)
    found = {f.code for f in report.warnings} & {"copied", "padded"}
    assert (code in found) if code else not found
