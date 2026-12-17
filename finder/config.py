"""Runtime settings, loaded from environment variables prefixed ``FINDER_`` (and ``.env``)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# A normal browser-like UA. The contact token is appended in ``Settings.effective_user_agent``.
DEFAULT_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# DECISION: the default DB URL points at the docker-compose dev database so the tool works out of
# the box locally. These credentials are local-only dev values, not secrets; any real deployment
# must set FINDER_DATABASE_URL.
DEFAULT_DATABASE_URL = "postgresql+psycopg://finder:finder@localhost:5433/finder"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FINDER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = DEFAULT_DATABASE_URL

    llm_base_url: str = "https://api.deepseek.com/beta"
    llm_api_key: SecretStr | None = None
    llm_model: str | None = None
    llm_strict: bool = True
    llm_max_calls_per_run: int = Field(default=500, ge=0)
    # USD per million tokens, only used for the cost estimate in llm_calls. Defaults are
    # deepseek-flash peak prices (2026-12); off-peak is half. Set them for other models.
    llm_price_cache_hit: float = Field(default=0.006, ge=0)
    llm_price_cache_miss: float = Field(default=0.3, ge=0)
    llm_price_output: float = Field(default=1.2, ge=0)

    contact_email: str | None = None
    user_agent: str | None = None

    # Crawl defaults from CLAUDE.md §3. Per-domain overrides live in config/domains.yaml.
    rate_limit_per_second: float = Field(default=1.0, gt=0)
    max_concurrency: int = Field(default=10, ge=1)
    max_depth: int = Field(default=3, ge=0)
    max_pages_per_domain: int = Field(default=200, ge=1)
    block_after_failed_runs: int = Field(default=3, ge=1)
    deprioritize_after_runs: int = Field(default=5, ge=1)

    # Company sites crawled per run, and the page cap for those from the directory. A few pages are
    # enough to find the careers page and its ATS; favorites get max_pages_per_domain.
    max_sites_per_run: int = Field(default=60, ge=0)
    directory_max_pages: int = Field(default=40, ge=1)
    # Render pages that need JavaScript (requires `playwright install chromium`).
    browser: bool = True

    # Discovered ATS boards polled per run. Each ATS gets 1 request/second, so 900 take ~5 minutes.
    max_boards_per_run: int = Field(default=900, ge=0)

    config_dir: Path = PROJECT_ROOT / "config"
    log_level: str = "INFO"

    @property
    def effective_user_agent(self) -> str:
        """The User-Agent sent on every request: the override if set, else browser UA + contact."""
        if self.user_agent:
            return self.user_agent
        if self.contact_email:
            return f"{DEFAULT_BROWSER_UA} (+contact: {self.contact_email})"
        return DEFAULT_BROWSER_UA


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
