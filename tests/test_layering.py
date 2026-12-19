"""Import rules between packages.

Shared packages (``SHARED`` below) are used by every component, so they import
none of them. Components don't import each other: what two of them need goes in a shared package.
``cli`` sits on top: it may import everything, nothing imports it, and it's the only user of Typer.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
COMPONENTS = {"finder", "tailor", "scorer", "tracker", "applier"}
SHARED = {"db", "schemas", "llm", "web", "common", "candidate", "offers"}
OURS = COMPONENTS | SHARED | {"cli"}

# Package -> the packages of ours it may import (besides itself).
ALLOWED: dict[str, set[str]] = {
    "common": set(),
    "schemas": set(),
    "candidate": {"common", "schemas"},
    "llm": set(),
    # The database records LLM calls, so it knows their shape (llm.base.CallRecord).
    "db": {"schemas", "llm"},
    # The fetcher remembers hosts in the database; the last extractor asks the LLM.
    "web": {"db", "schemas", "llm"},
    # A posting can come from a URL (web) and is analyzed by the LLM, with a cache (db).
    "offers": {"common", "db", "schemas", "llm", "web"},
    # Planned components (scorer, tracker, applier) are covered from their first file.
    **dict.fromkeys(COMPONENTS, SHARED),
    "cli": COMPONENTS | SHARED,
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
            found += [(path.relative_to(ROOT).as_posix(), m.split(".")[0]) for m in modules]
    return found


@pytest.mark.parametrize("package", sorted(ALLOWED))
def test_package_imports_only_what_it_may(package: str) -> None:
    forbidden = OURS - ALLOWED[package] - {package}
    assert [f"{name}: {top}" for name, top in _imports(package) if top in forbidden] == []


@pytest.mark.parametrize("package", sorted(set(ALLOWED) - {"cli"}))
def test_only_the_cli_parses_command_lines(package: str) -> None:
    assert [name for name, top in _imports(package) if top in {"typer", "click"}] == []
