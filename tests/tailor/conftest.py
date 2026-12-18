"""Fixtures for the tailor tests: the example profile is the fixture (tailor/CLAUDE.md §10)."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from tailor_support import EXAMPLE, FIXTURES, make_draft

from tailor.config import get_settings
from tailor.draft import Draft
from tailor.offer import Posting
from tailor.profile import ProfileIndex, build_index, load_profile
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
def index() -> ProfileIndex:
    return build_index(load_profile(EXAMPLE))


@pytest.fixture(scope="session")
def vocab(index: ProfileIndex) -> Vocabulary:
    return build_vocabulary(index)


@pytest.fixture
def draft(index: ProfileIndex) -> Draft:
    return make_draft(index)


@pytest.fixture
def posting() -> Posting:
    text = (FIXTURES / "posting_backend.txt").read_text(encoding="utf-8")
    title, _, description = text.partition("\n")
    return Posting(
        offer_id=None, company="Acme Pagos", title=title.strip(), description=description
    )
