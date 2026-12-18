"""Runtime settings, loaded from environment variables prefixed ``FINDER_`` (and ``.env``)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from db.config import DatabaseSettings
from llm.config import LLMSettings
from web.config import FetchSettings

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class FinderSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FINDER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Loaded on their own from ``FINDER_DATABASE_URL``: the database is shared with the other
    # components.
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)

    # Loaded on its own from ``FINDER_LLM_*``: the LLM layer is shared with the other components.
    llm: LLMSettings = Field(default_factory=LLMSettings)

    # Loaded on its own from ``FINDER_CONTACT_EMAIL``, ``FINDER_USER_AGENT``,
    # ``FINDER_RATE_LIMIT_PER_SECOND``, ...: the fetcher is shared with the other components.
    fetch: FetchSettings = Field(default_factory=FetchSettings)

    # Crawl defaults from CLAUDE.md §3. Per-domain overrides live in config/domains.yaml.
    # Also the cap on connections and on LLM calls in flight.
    max_concurrency: int = Field(default=10, ge=1)
    max_depth: int = Field(default=3, ge=0)
    max_pages_per_domain: int = Field(default=200, ge=1)
    deprioritize_after_runs: int = Field(default=5, ge=1)

    # Company sites crawled per run, and the page cap for those from the directory. A few pages are
    # enough to find the careers page and its ATS; favorites get max_pages_per_domain.
    max_sites_per_run: int = Field(default=60, ge=0)
    directory_max_pages: int = Field(default=40, ge=1)
    # Render pages that need JavaScript (requires `playwright install chromium`).
    browser: bool = True

    # Discovered ATS boards polled per run. Each ATS gets 1 request/second, so 900 take ~5 minutes.
    max_boards_per_run: int = Field(default=900, ge=0)

    # DECISION: FetchSettings reads FINDER_CONFIG_DIR too (for blocklist.txt and domains.yaml).
    # Both default to config/, so one variable moves every config file, as before.
    config_dir: Path = PROJECT_ROOT / "config"
    log_level: str = "INFO"


@lru_cache(maxsize=1)
def get_settings() -> FinderSettings:
    return FinderSettings()
