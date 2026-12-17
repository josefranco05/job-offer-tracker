"""Target-role filter on job titles (``config/roles.yaml``).

This is a coarse "is it my kind of job at all" check, not scoring: ranking offers against the
owner's profile belongs to the scorer component.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from finder.eligibility.geo import fold

# "Desarrollador/a", "Ingeniero(a)" → the masculine base form.
_GENDER = re.compile(r"[/(](?:a|o|as|os)\)?(?![\w])")


class RoleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)


def _compile(phrases: list[str]) -> re.Pattern[str] | None:
    """Whole-word phrases. A space also matches a hyphen or nothing ("back end" = "backend"); a
    trailing ``*`` on a word matches any ending."""
    patterns = []
    for phrase in phrases:
        words = [re.escape(w).replace(r"\*", r"\w*") for w in fold(phrase).split()]
        if words:
            patterns.append(r"[\s-]?".join(words))
    return re.compile(rf"(?<!\w)(?:{'|'.join(patterns)})(?!\w)") if patterns else None


class RoleFilter:
    def __init__(self, config: RoleConfig | None = None) -> None:
        config = config or RoleConfig()
        self._include = _compile(config.include)
        self._exclude = _compile(config.exclude)

    @classmethod
    def load(cls, path: Path) -> RoleFilter:
        """No file, or an empty ``include`` list, accepts every title not excluded."""
        if not path.exists():
            return cls()
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls(RoleConfig.model_validate(data))

    def matches(self, title: str) -> bool:
        text = _GENDER.sub("", fold(title))
        if self._exclude and self._exclude.search(text):
            return False
        return self._include is None or self._include.search(text) is not None
