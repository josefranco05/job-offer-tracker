"""Database settings, loaded from ``FINDER_DATABASE_URL`` (and ``.env``)."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict

# DECISION: the default DB URL points at the docker-compose dev database so the tool works out of
# the box locally. These credentials are local-only dev values, not secrets; any real deployment
# must set FINDER_DATABASE_URL.
DEFAULT_DATABASE_URL = "postgresql+psycopg://finder:finder@localhost:5433/finder"


class DatabaseSettings(BaseSettings):
    # DECISION: the variable keeps its ``FINDER_DATABASE_URL`` name. ``FINDER_`` is the system-wide
    # prefix, and renaming it would break every existing ``.env``.
    model_config = SettingsConfigDict(
        env_prefix="FINDER_DATABASE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    url: str = DEFAULT_DATABASE_URL
