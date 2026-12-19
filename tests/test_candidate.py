"""Master profile: loading, checks, alias index, stats, matching an offer (tailor/CLAUDE.md §5)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from fakes import EXAMPLE, fixture_analysis

from candidate.match import match_requirements
from candidate.profile import (
    ProfileError,
    ProfileIndex,
    build_index,
    check_profile,
    load_profile,
    profile_stats,
    without_management,
)
from schemas.profile import MasterProfile

TODAY = date(2026, 12, 18)


def example_data() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    return data


def problems(data: dict[str, Any]) -> list[tuple[str, str, str]]:
    profile = MasterProfile.model_validate(data)
    return [(i.level, i.where, i.message) for i in check_profile(profile, TODAY)]


def test_example_profile_is_complete_and_clean() -> None:
    profile = load_profile(EXAMPLE)
    assert check_profile(profile, TODAY) == []
    stats = profile_stats(profile)
    assert stats.roles == 4
    assert stats.facts >= 25
    assert stats.skills >= 30
    assert stats.aliases >= 30


def test_missing_file_points_to_the_example(tmp_path: Path) -> None:
    with pytest.raises(ProfileError, match=r"examples/master\.example\.yaml"):
        load_profile(tmp_path / "nope.yaml")


def test_schema_errors_name_the_field_never_the_value(tmp_path: Path) -> None:
    data = example_data()
    data["person"]["email"] = "x"  # too short
    data["experience"][0]["facts"][0]["scope"] = "invented-secret-scope"
    path = tmp_path / "master.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ProfileError) as err:
        load_profile(path)
    text = "\n".join(err.value.problems)
    assert "person.email" in text
    assert "experience.0.facts.0.scope" in text
    assert "invented-secret-scope" not in text


def test_bad_yaml_reports_the_line(tmp_path: Path) -> None:
    path = tmp_path / "master.yaml"
    path.write_text("person: [unclosed\n", encoding="utf-8")
    with pytest.raises(ProfileError, match="line"):
        load_profile(path)


def test_ids_unique_and_well_formed() -> None:
    data = example_data()
    data["skills"][1]["id"] = "python"  # duplicate
    data["summaries"][0]["id"] = "Sum_Backend"  # bad pattern
    found = problems(data)
    assert ("error", "python", "ID used 2 times") in found
    assert ("error", "Sum_Backend", "ID must match ^[a-z0-9-]+$") in found


def test_unknown_skill_reference() -> None:
    data = example_data()
    data["experience"][0]["facts"][0]["skills"].append("cobol")
    assert ("error", "norte-ledger", "unknown skill ID 'cobol'") in problems(data)


@pytest.mark.parametrize(
    ("start", "end", "message"),
    [
        ("2022-03", "2021-01", "start is after end"),
        ("2027-05", None, "starts in the future"),
        ("2022-13", None, "month out of range: '2022-13'"),
    ],
)
def test_dates(start: str, end: str | None, message: str) -> None:
    data = example_data()
    data["experience"][0]["start"], data["experience"][0]["end"] = start, end
    assert ("error", "exp-norte", message) in problems(data)


def test_year_only_dates_are_fine() -> None:
    data = example_data()
    data["education"][0]["start"], data["education"][0]["end"] = 2010, 2014  # YAML ints
    assert problems(data) == []


def test_numbers_in_text_must_be_metrics() -> None:
    data = example_data()
    data["experience"][0]["facts"][0]["text"] += " Saved 3 weeks per quarter."
    assert ("error", "norte-ledger", "number 3 in the text is not in metrics") in problems(data)


def test_metrics_must_be_in_text() -> None:
    data = example_data()
    data["experience"][0]["facts"][0]["metrics"].append("90%")
    assert ("error", "norte-ledger", "metric '90%' is not in the text") in problems(data)


def test_metric_without_a_number() -> None:
    data = example_data()
    data["experience"][0]["facts"][0]["metrics"].append("a lot")
    assert ("error", "norte-ledger", "metric 'a lot' has no number") in problems(data)


def test_metric_written_differently_still_matches() -> None:
    data = example_data()
    fact = data["experience"][0]["facts"][0]
    fact["text"] = "Led the ledger redesign, cutting reconciliation time by seventy percent."
    fact["metrics"] = ["70%"]
    assert problems(data) == []


def test_alias_naming_two_skills() -> None:
    data = example_data()
    data["skills"][1]["aliases"].append("python")  # Go's alias "python"
    assert any("names several skills" in p[2] for p in problems(data))


def test_warnings_for_unused_skills_and_skill_less_facts() -> None:
    data = example_data()
    data["skills"].append(
        {"id": "cobol", "name": "COBOL", "category": "language", "level": "familiar"}
    )
    data["experience"][0]["facts"][0]["skills"] = []
    found = problems(data)
    assert ("warning", "cobol", "no fact uses this skill") in found
    assert ("warning", "norte-ledger", "fact has no skills") in found
    assert found[0][0] == "error" or all(p[0] == "warning" for p in found)  # errors first


def test_alias_index_ignores_case_and_accents(index: ProfileIndex) -> None:
    assert index.skill_for("postgres") == "postgresql"
    assert index.skill_for("  POSTGRESQL ") == "postgresql"
    assert index.skill_for("k8s") == "kubernetes"
    assert index.skill_for("Golang") == "go"
    assert index.skill_for("Rust") is None


def test_index_knows_owners_and_recency(index: ProfileIndex) -> None:
    assert index.facts["norte-ledger"].owner_id == "exp-norte"
    assert index.facts["ledgerkit-lib"].owner_kind == "project"
    assert [r.id for r in index.roles_by_recency()] == [
        "exp-norte",
        "exp-cafetal",
        "exp-andes",
        "exp-tropico",
    ]


def _with_fold(**role: object) -> dict[str, Any]:
    """The example, with its current role split in two: engineer, then manager."""
    data = example_data()
    current = data["experience"][0]
    manager = current | {
        "id": "exp-manager",
        "title": "Engineering Manager",
        "titles_alt": [],
        "start": "2025-01",
        "folds_into": current["id"],
        "facts": [
            {"id": "manager-team", "text": "Led the team.", "skills": ["mentoring"], "scope": "led"}
        ],
    }
    current["end"] = "2025-01"
    data["experience"].insert(0, manager | role)
    data["summaries"].append({"id": "sum-manager", "text": "Leads a team.", "management": True})
    return data


def test_without_management_folds_the_role_and_drops_its_facts() -> None:
    full = build_index(MasterProfile.model_validate(_with_fold()))
    assert check_profile(full.profile, TODAY) == []
    reduced = without_management(full)
    assert "exp-manager" not in reduced.experience
    assert "manager-team" not in reduced.ids and "sum-manager" not in reduced.ids
    assert "Engineering Manager" not in reduced.text
    assert reduced.experience["exp-norte"].end is None  # runs to the manager role's end
    assert full.experience["exp-norte"].end == "2025-01"  # the original is untouched
    assert without_management(reduced).profile == reduced.profile


@pytest.mark.parametrize(
    ("role", "message"),
    [
        ({"folds_into": "nope"}, "must name another"),
        ({"folds_into": "exp-manager"}, "must name another"),
        ({"company": "Other"}, "another company"),
        ({"start": "2025-06"}, "doesn't follow"),
    ],
)
def test_folds_into_cannot_invent_time(role: dict[str, object], message: str) -> None:
    assert any(message in p[2] for p in problems(_with_fold(**role)) if p[0] == "error")


def test_build_index_on_minimal_profile() -> None:
    profile = MasterProfile.model_validate(
        {"person": {"name": "A B", "headline": "h", "location": "l", "email": "a@b.co"}}
    )
    index = build_index(profile)
    assert index.facts == {}
    assert check_profile(profile, TODAY) == []


# --- matching an offer ----------------------------------------------------------------------


def test_requirements_map_through_aliases_only(index: ProfileIndex) -> None:
    mapped = match_requirements(fixture_analysis(), index)
    assert mapped["r1"] == {"python"}
    assert mapped["r2"] == {"postgresql"}  # "Postgres" is an alias
    assert mapped["r3"] == {"kubernetes", "aws"}
    assert mapped["r4"] == set()  # Rust: not in the profile, stays a gap
    assert mapped["r5"] == {"kafka"}
