from __future__ import annotations

import pytest
from pydantic import ValidationError

from finder.config import DEFAULT_BROWSER_UA, Settings, get_settings


def test_defaults_match_claude_md() -> None:
    s = Settings()
    assert s.llm_base_url == "https://api.deepseek.com/beta"
    assert s.llm_strict is True
    assert s.llm_max_calls_per_run == 500
    assert s.llm_api_key is None
    assert s.rate_limit_per_second == 1.0
    assert s.max_concurrency == 10
    assert s.max_depth == 3
    assert s.max_pages_per_domain == 200
    assert s.block_after_failed_runs == 3
    assert s.deprioritize_after_runs == 5


def test_env_vars_with_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINDER_DATABASE_URL", "postgresql+psycopg://u:p@db:5432/x")
    monkeypatch.setenv("FINDER_LLM_STRICT", "false")
    monkeypatch.setenv("FINDER_LLM_MAX_CALLS_PER_RUN", "7")
    monkeypatch.setenv("FINDER_LLM_API_KEY", "sk-test")
    s = get_settings()
    assert s.database_url == "postgresql+psycopg://u:p@db:5432/x"
    assert s.llm_strict is False
    assert s.llm_max_calls_per_run == 7
    assert s.llm_api_key is not None
    assert s.llm_api_key.get_secret_value() == "sk-test"
    assert "sk-test" not in repr(s)


def test_negative_budget_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINDER_LLM_MAX_CALLS_PER_RUN", "-1")
    with pytest.raises(ValidationError):
        Settings()


def test_user_agent_browser_like_with_contact() -> None:
    assert Settings().effective_user_agent == DEFAULT_BROWSER_UA
    ua = Settings(contact_email="me@example.com").effective_user_agent
    assert ua.startswith("Mozilla/5.0")
    assert ua.endswith("(+contact: me@example.com)")


def test_user_agent_override_wins() -> None:
    s = Settings(contact_email="me@example.com", user_agent="custom/1.0")
    assert s.effective_user_agent == "custom/1.0"
