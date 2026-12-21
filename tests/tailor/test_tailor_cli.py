"""The ``tailor`` CLI (tailor/CLAUDE.md §8)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from fakes import EXAMPLE, FIXTURES, ScriptedLLM, fixture_analysis
from tailor_support import make_draft, valid_content
from typer.testing import CliRunner

from candidate.profile import ProfileIndex
from cli.tailor import app
from schemas.analysis import OfferAnalysis
from tailor import make as make_module
from tailor.draft import CVContent, load_draft, save_draft
from tailor.review import ReviewAnswer

runner = CliRunner()


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("TAILOR_PROFILE_PATH", str(EXAMPLE))
    monkeypatch.setenv("TAILOR_OUTPUT_DIR", str(tmp_path / "out"))
    return tmp_path


def test_profile_validate_and_stats(env: Path) -> None:
    result = runner.invoke(app, ["profile", "validate"])
    assert result.exit_code == 0, result.output
    assert "0 errors, 0 warnings" in result.output
    result = runner.invoke(app, ["profile", "stats"])
    assert result.exit_code == 0
    assert "4 roles, 27 facts" in result.output


def test_profile_validate_fails_on_errors(env: Path) -> None:
    data = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    data["experience"][0]["facts"][0]["metrics"] = []
    broken = env / "broken.yaml"
    broken.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    result = runner.invoke(app, ["profile", "validate", "--path", str(broken)])
    assert result.exit_code == 1
    assert "number 70% in the text is not in metrics" in result.output


def test_missing_profile_is_explained(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAILOR_PROFILE_PATH", str(env / "none.yaml"))
    result = runner.invoke(app, ["profile", "stats"])
    assert result.exit_code == 1
    assert "examples/master.example.yaml" in result.output


def test_check(env: Path, index: ProfileIndex) -> None:
    path = env / "draft.yaml"
    save_draft(make_draft(index), path)
    assert runner.invoke(app, ["check", str(path)]).exit_code == 0
    draft = load_draft(path)
    draft.roles[0].bullets[0].text = "Led the payments ledger redesign at Initech, saving 99%."
    save_draft(draft, path)
    result = runner.invoke(app, ["check", str(path)])
    assert result.exit_code == 1
    assert "invented_number" not in result.output  # codes stay internal; messages are shown
    assert "number 99% is not in the cited facts' metrics" in result.output
    assert "'Initech' is not in the profile" in result.output


def test_make_requires_one_source(env: Path) -> None:
    assert runner.invoke(app, ["make"]).exit_code != 0
    assert runner.invoke(app, ["make", "x", "--file", "y.txt"]).exit_code != 0
    assert runner.invoke(app, ["make", "x", "--url", "https://acme.com/jobs/1"]).exit_code != 0
    both = ["make", "--file", "y.txt", "--url", "https://acme.com/jobs/1"]
    assert runner.invoke(app, both).exit_code != 0
    result = runner.invoke(app, ["make", "--file", str(FIXTURES / "posting_backend.txt")])
    assert result.exit_code != 0 and "--company" in result.output


@pytest.mark.db
def test_make_render_approve_list_open(
    env: Path,
    migrated_database_url: str,
    index: ProfileIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = ScriptedLLM(
        {
            OfferAnalysis: [fixture_analysis()],
            CVContent: [valid_content(index)] * 2,  # copied facts: one retry
            ReviewAnswer: [ReviewAnswer()],
        }
    )
    monkeypatch.setattr(make_module, "open_providers", lambda *_: make_module.Providers(llm, llm))
    posting = FIXTURES / "posting_backend.txt"
    result = runner.invoke(app, ["make", "--file", str(posting), "--company", "Acme Pagos"])
    assert result.exit_code == 0, result.output
    assert "Coverage:" in result.output and "PDF:" in result.output
    draft_path = Path(result.output.split("Draft: ")[1].splitlines()[0])
    assert draft_path.is_file()

    listed = runner.invoke(app, ["list", "--status", "draft"])
    assert "Acme Pagos" in listed.output and "Senior Python Engineer" in listed.output

    # Editing after rendering: approve refuses until the PDF matches the draft again.
    draft = load_draft(draft_path)
    draft.summary = draft.summary[:1]
    save_draft(draft, draft_path)
    refused = runner.invoke(app, ["approve", str(draft_path)])
    assert refused.exit_code == 1 and "render" in refused.output

    rendered = runner.invoke(app, ["render", str(draft_path)])
    assert rendered.exit_code == 0, rendered.output
    approved = runner.invoke(app, ["approve", str(draft_path)])
    assert approved.exit_code == 0, approved.output
    assert "Acme Pagos" in runner.invoke(app, ["list", "--status", "approved"]).output
    assert "No CVs yet." in runner.invoke(app, ["list", "--status", "draft"]).output


@pytest.mark.db
def test_render_hand_made_draft(env: Path, migrated_database_url: str, index: ProfileIndex) -> None:
    path = env / "base" / "draft.yaml"
    save_draft(make_draft(index), path)
    result = runner.invoke(app, ["render", str(path)])
    assert result.exit_code == 0, result.output
    assert "hand-made draft" in result.output
    assert (path.parent / "cv.pdf").is_file()
    assert runner.invoke(app, ["approve", str(path)]).exit_code == 1


@pytest.mark.db
def test_open_unknown_offer(env: Path, migrated_database_url: str) -> None:
    result = runner.invoke(app, ["open", "nope", "--no-launch"])
    assert result.exit_code == 1 and "No CV for offer" in result.output
