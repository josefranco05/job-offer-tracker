"""Fetch settings, loaded from ``FINDER_*`` environment variables (and ``.env``)."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# A normal browser-like UA. ``FetchSettings.effective_user_agent`` appends the contact token.
DEFAULT_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class FetchSettings(BaseSettings):
    # DECISION: the variables keep their ``FINDER_`` names (``FINDER_CONTACT_EMAIL``,
    # ``FINDER_RATE_LIMIT_PER_SECOND``, ...). ``FINDER_`` is the system-wide prefix, and renaming
    # them would break every existing ``.env``.
    model_config = SettingsConfigDict(
        env_prefix="FINDER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    contact_email: str | None = None
    user_agent: str | None = None
    # Per-domain overrides live in config/domains.yaml.
    rate_limit_per_second: float = Field(default=1.0, gt=0)
    # A host that fails this many runs in a row is blocked.
    block_after_failed_runs: int = Field(default=3, ge=1)
    # Holds blocklist.txt and domains.yaml. The finder reads its own files from the same folder.
    config_dir: Path = PROJECT_ROOT / "config"

    @property
    def effective_user_agent(self) -> str:
        """The User-Agent sent on every request: the override if set, else browser UA + contact."""
        if self.user_agent:
            return self.user_agent
        if self.contact_email:
            return f"{DEFAULT_BROWSER_UA} (+contact: {self.contact_email})"
        return DEFAULT_BROWSER_UA

    @property
    def blocklist_path(self) -> Path:
        return self.config_dir / "blocklist.txt"

    @property
    def domains_path(self) -> Path:
        return self.config_dir / "domains.yaml"
