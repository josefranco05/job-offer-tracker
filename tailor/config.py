"""Tailor settings, loaded from environment variables prefixed ``TAILOR_`` (and ``.env``)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from db.config import DatabaseSettings
from llm.config import LLMSettings
from web.config import FetchSettings


class TailorSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TAILOR_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Shared with the other components: loaded on their own from FINDER_DATABASE_URL, FINDER_LLM_*
    # and the fetch variables (FINDER_CONTACT_EMAIL, FINDER_RATE_LIMIT_PER_SECOND, ...).
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    fetch: FetchSettings = Field(default_factory=FetchSettings)

    profile_path: Path = Path("profile/master.yaml")
    output_dir: Path = Path("out")
    # Optional stronger model for the writing step only; the other steps use FINDER_LLM_MODEL.
    write_model: str | None = None
    # Requests per command, retries included.
    max_llm_calls: int = Field(default=20, ge=0)
    log_level: str = "WARNING"


@lru_cache(maxsize=1)
def get_settings() -> TailorSettings:
    return TailorSettings()
