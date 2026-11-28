from __future__ import annotations

import pytest
from typer.testing import CliRunner

from finder.cli import EXIT_NOT_IMPLEMENTED, app

runner = CliRunner()


def test_help_lists_all_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in ("poll-ats", "crawl", "seed", "show", "stats", "explain"):
        assert cmd in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["poll-ats"],
        ["poll-ats", "--slug", "acme", "--ats", "greenhouse"],
        ["crawl", "--domain", "example.com", "--max-pages", "5", "--max-depth", "1"],
        ["seed", "add", "greenhouse:acme"],
        ["show", "--all", "--since", "7d", "--format", "json"],
        ["stats"],
        ["explain", "abc123"],
    ],
)
def test_stubs_exit_not_implemented(args: list[str]) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == EXIT_NOT_IMPLEMENTED, result.output
    assert "not implemented yet" in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["poll-ats", "--slug", "acme"],  # --ats missing
        ["poll-ats", "--ats", "workday", "--slug", "x"],  # unsupported ATS
        ["crawl", "--max-pages", "0"],
        ["show", "--format", "xml"],
    ],
)
def test_bad_arguments_are_usage_errors(args: list[str]) -> None:
    assert runner.invoke(app, args).exit_code == 2  # click usage error
