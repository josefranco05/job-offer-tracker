"""Target-role filter on titles."""

from __future__ import annotations

from pathlib import Path

import pytest

from offers.roles import RoleConfig, RoleFilter

SHIPPED = RoleFilter.load(Path(__file__).resolve().parent.parent / "config/roles.yaml")


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Senior Python Developer", True),
        ("Back-End Engineer", True),
        ("Backend Engineer (Go)", True),
        ("Full Stack Engineer", True),
        ("Staff Data Engineer, Platform", True),
        ("DevSecOps Engineer", True),
        ("Senior Java Engineer", False),
        ("Senior Software & Systems Engineer", True),
        ("Software Engineers", True),
        ("Ingeniero/a de Datos", True),
        ("Ingeniera de Software", True),
        ("Líder Técnico", False),
        ("Desarrollador(a) Python", True),
        ("Account Executive", False),
        ("Frontend Engineer", False),
        ("Engineering Manager, Data Platform", False),
        ("Junior Python Developer", True),
        ("Junior Developer", True),
        ("Mid-Level Engineer", True),
        ("Sr. Developer", True),
        ("Senior Accountant", False),  # a level alone isn't a role
        ("Account Executive, Mid-Market", False),
        ("Software Engineer Intern", False),
        ("International Software Engineer", True),  # "intern" is a whole word
        ("JavaScript Developer", False),
        ("Desarrollador Salesforce", False),
    ],
)
def test_shipped_roles(title: str, expected: bool) -> None:
    assert SHIPPED.matches(title) is expected


def test_empty_include_accepts_what_is_not_excluded(tmp_path: Path) -> None:
    assert RoleFilter.load(tmp_path / "missing.yaml").matches("Anything")
    roles = RoleFilter(RoleConfig(exclude=["sales*"]))
    assert roles.matches("Gardener") and not roles.matches("Salesperson")
