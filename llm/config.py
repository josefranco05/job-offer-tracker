"""LLM settings, loaded from environment variables prefixed ``FINDER_LLM_`` (and ``.env``)."""

from __future__ import annotations

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMSettings(BaseSettings):
    # DECISION: the variables keep their ``FINDER_LLM_`` names. ``FINDER_`` is already the
    # system-wide prefix (``FINDER_DATABASE_URL`` serves every component), and renaming them would
    # break every existing ``.env``.
    model_config = SettingsConfigDict(
        env_prefix="FINDER_LLM_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    base_url: str = "https://api.deepseek.com/beta"
    api_key: SecretStr | None = None
    model: str | None = None
    strict: bool = True
    max_calls_per_run: int = Field(default=500, ge=0)
    # USD per million tokens, only used for the cost estimate in llm_calls. Defaults are
    # deepseek-flash peak prices (2026-12); off-peak is half. Set them for other models.
    price_cache_hit: float = Field(default=0.006, ge=0)
    price_cache_miss: float = Field(default=0.3, ge=0)
    price_output: float = Field(default=1.2, ge=0)
