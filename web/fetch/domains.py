"""``config/domains.yaml``: per-domain overrides of the crawl defaults (finder/CLAUDE.md §3).

A key covers its subdomains too, unless they have their own entry.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field


class DomainOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rate_limit_per_second: float | None = Field(default=None, gt=0)
    max_depth: int | None = Field(default=None, ge=0)
    max_pages: int | None = Field(default=None, ge=1)
    js_required: bool | None = None


def load_domain_options(path: Path) -> dict[str, DomainOptions]:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("expected a mapping of domains")
    return {
        str(domain).lower(): DomainOptions.model_validate(options or {})
        for domain, options in data.items()
    }


def rate_overrides(options: dict[str, DomainOptions]) -> dict[str, float]:
    return {
        domain: o.rate_limit_per_second
        for domain, o in options.items()
        if o.rate_limit_per_second is not None
    }
