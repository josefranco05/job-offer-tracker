"""``config/feeds.yaml``: which job feeds to poll and what to ask them."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

FeedName = Literal["himalayas", "getonbrd", "weworkremotely", "jobicy", "remoteok", "hackernews"]
FEED_NAMES: tuple[FeedName, ...] = (
    "himalayas",
    "getonbrd",
    "weworkremotely",
    "jobicy",
    "remoteok",
    "hackernews",
)


class _Feed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True


class HimalayasConfig(_Feed):
    country: str = "CO"
    queries: list[str] = Field(default_factory=lambda: ["python", "backend", "data engineer"])


class GetOnBoardConfig(_Feed):
    categories: list[str] = Field(
        default_factory=lambda: ["programming", "data-science-analytics", "sysadmin-devops-qa"]
    )
    max_pages: int = Field(default=5, ge=1)  # per category, 100 jobs each


class WeWorkRemotelyConfig(_Feed):
    categories: list[str] = Field(
        default_factory=lambda: ["remote-programming-jobs", "remote-devops-sysadmin-jobs"]
    )


class JobicySearch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    industry: str | None = None
    geo: str | None = None


class JobicyConfig(_Feed):
    searches: list[JobicySearch] = Field(
        default_factory=lambda: [JobicySearch(industry="engineering", geo="latam")]
    )


class FeedsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    himalayas: HimalayasConfig = Field(default_factory=HimalayasConfig)
    getonbrd: GetOnBoardConfig = Field(default_factory=GetOnBoardConfig)
    weworkremotely: WeWorkRemotelyConfig = Field(default_factory=WeWorkRemotelyConfig)
    jobicy: JobicyConfig = Field(default_factory=JobicyConfig)
    remoteok: _Feed = Field(default_factory=_Feed)
    hackernews: _Feed = Field(default_factory=_Feed)

    def enabled(self) -> list[FeedName]:
        return [name for name in FEED_NAMES if getattr(self, name).enabled]


def load_feeds(path: Path) -> FeedsConfig:
    if not path.exists():
        return FeedsConfig()
    return FeedsConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
