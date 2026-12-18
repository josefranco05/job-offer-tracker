"""The shared packages are used by every component, so they must not depend on any of them."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
COMPONENTS = {"finder", "tailor", "scorer"}

# Shared package -> the other shared packages it may import.
ALLOWED = {
    "schemas": set[str](),
    "llm": set[str](),
    "db": {"schemas"},
}


def _imports(package: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for path in (ROOT / package).rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            match node:
                case ast.Import(names=aliases):
                    modules = [a.name for a in aliases]
                case ast.ImportFrom(module=str(module), level=0):
                    modules = [module]
                case _:
                    continue
            found += [(path.name, m.split(".")[0]) for m in modules]
    return found


@pytest.mark.parametrize("package", sorted(ALLOWED))
def test_shared_package_imports_no_component(package: str) -> None:
    forbidden = COMPONENTS | (set(ALLOWED) - ALLOWED[package] - {package})
    assert [f"{name}: {top}" for name, top in _imports(package) if top in forbidden] == []
