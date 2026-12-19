from __future__ import annotations

import functools
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import respx
from alembic import command
from alembic.config import Config
from fakes import load_fixture
from typer.testing import CliRunner

from cli import finder as finder_cli
from cli.errors import EXIT_FAILURE
from cli.finder import app
from db.engine import create_engine
from finder.seeds import load_seeds

runner = CliRunner()


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "seeds.yaml").write_text("# My seeds\nats: {}\ndomains: []\n", encoding="utf-8")
    (tmp_path / "blocklist.txt").write_text("linkedin.com\n", encoding="utf-8")
    monkeypatch.setenv("FINDER_CONFIG_DIR", str(tmp_path))
    return tmp_path


def test_help_lists_all_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in (
        "run",
        "poll-feeds",
        "discover-boards",
        "poll-ats",
        "crawl",
        "seed",
        "show",
        "stats",
        "explain",
    ):
        assert cmd in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["poll-ats", "--slug", "acme"],  # --ats missing
        ["poll-ats", "--ats", "workday", "--slug", "x"],  # unsupported ATS
        ["crawl", "--max-pages", "0"],
        ["show", "--format", "xml"],
        ["show", "--since", "yesterday"],
        ["seed", "add", "workday:acme"],
        ["seed", "add", "not a domain"],
    ],
)
def test_bad_arguments_are_usage_errors(args: list[str], config_dir: Path) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == 2, result.output  # click usage error


def test_seed_add(config_dir: Path) -> None:
    for target in ("greenhouse:acme", "https://jobs.lever.co/globex/123", "www.Initech.com"):
        result = runner.invoke(app, ["seed", "add", target])
        assert result.exit_code == 0, result.output
        assert "Added" in result.output
    again = runner.invoke(app, ["seed", "add", "greenhouse:acme"])
    assert again.exit_code == 0 and "already seeded" in again.output

    seeds = load_seeds(config_dir / "seeds.yaml")
    assert [(a, b.slug) for a, b in seeds.boards()] == [("greenhouse", "acme"), ("lever", "globex")]
    assert seeds.domains == ["initech.com"]
    assert (config_dir / "seeds.yaml").read_text(encoding="utf-8").startswith("# My seeds\n")


def test_seed_add_refuses_blocklisted_domain(config_dir: Path) -> None:
    result = runner.invoke(app, ["seed", "add", "uk.linkedin.com"])
    assert result.exit_code == EXIT_FAILURE
    assert "blocklist" in result.output
    assert load_seeds(config_dir / "seeds.yaml").domains == []


@pytest.mark.db
def test_poll_ats_without_boards_fails_clearly(
    config_dir: Path, migrated_database_url: str
) -> None:
    result = runner.invoke(app, ["poll-ats"])
    assert result.exit_code == EXIT_FAILURE
    assert "No ATS boards" in result.output


@pytest.mark.db
def test_unmigrated_database_is_explained(
    config_dir: Path, migrated_database_url: str, alembic_config: Config
) -> None:
    command.downgrade(alembic_config, "0003")
    result = runner.invoke(app, ["poll-ats"])
    assert result.exit_code == EXIT_FAILURE
    assert "alembic upgrade head" in result.output


def test_show_reports_unreachable_database(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FINDER_DATABASE_URL", "postgresql+asyncpg://x:y@127.0.0.1:1/none")
    # Windows retries refused connections until the timeout; keep the test fast.
    monkeypatch.setattr(
        finder_cli, "create_engine", functools.partial(create_engine, connect_timeout=1)
    )
    result = runner.invoke(app, ["show"])
    assert result.exit_code == EXIT_FAILURE
    assert "Database unavailable" in result.output


# --- against the test database ------------------------------------------------------------


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as r:
        r.get(url__regex=r"^https://[^/]+/robots\.txt$").respond(404)
        r.get("https://api.lever.co/v0/postings/globex").respond(
            200, json=load_fixture("ats/lever_postings.json")
        )
        r.get("https://boards-api.greenhouse.io/v1/boards/nope/jobs").respond(404)
        yield r


@pytest.mark.db
def test_poll_ats_then_show(
    migrated_database_url: str,
    config_dir: Path,
    router: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FINDER_DATABASE_URL", migrated_database_url)
    monkeypatch.setenv("FINDER_RATE_LIMIT_PER_SECOND", "1000")
    assert runner.invoke(app, ["seed", "add", "lever:globex"]).exit_code == 0

    result = runner.invoke(app, ["poll-ats"])
    assert result.exit_code == 0, result.output
    assert "lever:globex" in result.output

    single = runner.invoke(app, ["poll-ats", "--ats", "greenhouse", "--slug", "nope"])
    assert single.exit_code == EXIT_FAILURE
    assert "board_not_found" in single.output

    default = runner.invoke(app, ["show"])
    assert default.exit_code == 0
    assert "Sr. Platform Engineer" in default.output  # Remote - Americas | Bogotá
    assert "Account Executive" not in default.output  # on-site in Austin

    listing = runner.invoke(app, ["show", "--all"])
    assert listing.exit_code == 0
    assert "Sr. Platform Engineer" in listing.output and "Account Executive" in listing.output

    as_json = runner.invoke(app, ["show", "--all", "--format", "json"])
    offers = json.loads(as_json.stdout)
    assert {o["title"] for o in offers} == {"Sr. Platform Engineer", "Account Executive"}
