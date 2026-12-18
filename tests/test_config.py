from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from finder.config import FinderSettings, get_settings
from web.config import DEFAULT_BROWSER_UA, FetchSettings


def test_defaults_match_claude_md() -> None:
    s = FinderSettings()
    assert s.llm.base_url == "https://api.deepseek.com/beta"
    assert s.llm.strict is True
    assert s.llm.max_calls_per_run == 500
    assert s.llm.api_key is None
    assert s.fetch.rate_limit_per_second == 1.0
    assert s.max_concurrency == 10
    assert s.max_depth == 3
    assert s.max_pages_per_domain == 200
    assert s.fetch.block_after_failed_runs == 3
    assert s.deprioritize_after_runs == 5


def test_env_vars_with_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINDER_DATABASE_URL", "postgresql+psycopg://u:p@db:5432/x")
    monkeypatch.setenv("FINDER_LLM_STRICT", "false")
    monkeypatch.setenv("FINDER_LLM_MAX_CALLS_PER_RUN", "7")
    monkeypatch.setenv("FINDER_LLM_API_KEY", "sk-test")
    s = get_settings()
    assert s.database.url == "postgresql+psycopg://u:p@db:5432/x"
    assert s.llm.strict is False
    assert s.llm.max_calls_per_run == 7
    assert s.llm.api_key is not None
    assert s.llm.api_key.get_secret_value() == "sk-test"
    assert "sk-test" not in repr(s)


def test_negative_budget_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINDER_LLM_MAX_CALLS_PER_RUN", "-1")
    with pytest.raises(ValidationError):
        FinderSettings()


def test_user_agent_browser_like_with_contact() -> None:
    assert FetchSettings().effective_user_agent == DEFAULT_BROWSER_UA
    ua = FetchSettings(contact_email="me@example.com").effective_user_agent
    assert ua.startswith("Mozilla/5.0")
    assert ua.endswith("(+contact: me@example.com)")


def test_user_agent_override_wins() -> None:
    s = FetchSettings(contact_email="me@example.com", user_agent="custom/1.0")
    assert s.effective_user_agent == "custom/1.0"


def test_fetch_settings_keep_their_finder_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("FINDER_CONTACT_EMAIL", "me@example.com")
    monkeypatch.setenv("FINDER_RATE_LIMIT_PER_SECOND", "0.5")
    monkeypatch.setenv("FINDER_BLOCK_AFTER_FAILED_RUNS", "4")
    monkeypatch.setenv("FINDER_CONFIG_DIR", str(tmp_path))
    s = FinderSettings()
    assert s.fetch.effective_user_agent.endswith("(+contact: me@example.com)")
    assert s.fetch.rate_limit_per_second == 0.5
    assert s.fetch.block_after_failed_runs == 4
    # One variable moves the finder's files and the fetcher's alike.
    assert s.config_dir == tmp_path
    assert s.fetch.blocklist_path == tmp_path / "blocklist.txt"
    assert s.fetch.domains_path == tmp_path / "domains.yaml"
