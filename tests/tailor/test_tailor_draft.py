"""Draft model and YAML round-trip (tailor/CLAUDE.md §6.3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tailor.draft import (
    Draft,
    DraftError,
    draft_hash,
    dump_draft,
    load_draft,
    parse_draft,
    save_draft,
)


def test_yaml_round_trip_keeps_everything(draft: Draft, tmp_path: Path) -> None:
    draft.roles[0].bullets[0].text = 'Línea con acentos, #hash, *star* y "comillas": 40%'
    path = tmp_path / "draft.yaml"
    save_draft(draft, path)
    assert load_draft(path) == draft
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Draft CV.")
    assert "Línea con acentos" in text  # unicode kept readable, not escaped
    assert "sources: [norte-ledger]" in text  # short lists on one line


def test_hash_ignores_comments_and_formatting(draft: Draft) -> None:
    text = dump_draft(draft)
    edited = text.replace("# Draft CV.", "# my own note\n# Draft CV.")
    assert draft_hash(parse_draft(edited)) == draft_hash(draft)
    draft.summary[0].text += " Changed."
    assert draft_hash(draft) != draft_hash(parse_draft(text))


def test_invalid_drafts_report_where(tmp_path: Path) -> None:
    with pytest.raises(DraftError, match="line"):
        parse_draft("headline: [oops\n")
    with pytest.raises(DraftError) as err:
        parse_draft("headline: {text: hi, sources: [a]}\ncompany: X\ntitle: Y\npages: 3\n")
    assert any(p.startswith("pages") for p in err.value.problems)
    with pytest.raises(DraftError, match="no draft"):
        load_draft(tmp_path / "missing.yaml")


def test_empty_sources_load_so_the_validator_can_report_them() -> None:
    draft = parse_draft("headline: {text: hi, sources: []}\ncompany: X\ntitle: Y\n")
    assert draft.headline.sources == []
