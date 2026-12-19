"""Fixtures for the tailor tests: the example profile is the fixture (tailor/CLAUDE.md §10)."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from tailor_support import make_draft

from candidate.profile import ProfileIndex
from tailor.config import get_settings
from tailor.draft import Draft
from tailor.validate import Vocabulary, build_vocabulary


@pytest.fixture(autouse=True)
def _isolated_tailor_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("TAILOR_"):
            monkeypatch.delenv(key)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def vocab(index: ProfileIndex) -> Vocabulary:
    return build_vocabulary(index)


@pytest.fixture
def draft(index: ProfileIndex) -> Draft:
    return make_draft(index)
