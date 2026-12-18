"""``config/seeds.yaml``: ATS boards and company domains to watch.

Format::

    ats:
      greenhouse:
        - acme                      # bare slug
        - slug: globex              # or a mapping with optional company name / domain
          company: Globex Corp
          domain: globex.com
      lever: [initech]
      ashby: []
    domains:
      - example.com

Lever and Ashby feeds don't include the company name, so ``company`` (and ``domain``, which the
feeds never include) improve the stored records; without them the slug is used.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from schemas.normalize import normalize_domain

AtsName = Literal["greenhouse", "lever", "ashby"]
ATS_NAMES: tuple[AtsName, ...] = ("greenhouse", "lever", "ashby")

_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")
_DOMAIN = re.compile(r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class SeedError(ValueError):
    pass


class BoardSeed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str
    company: str | None = None
    domain: str | None = None

    @field_validator("slug")
    @classmethod
    def _valid_slug(cls, v: str) -> str:
        if not _SLUG.match(v):
            raise ValueError(f"invalid board slug {v!r}")
        return v

    @field_validator("domain")
    @classmethod
    def _valid_domain(cls, v: str | None) -> str | None:
        return validate_domain(v) if v else None


def _coerce_board(value: object) -> object:
    return {"slug": value} if isinstance(value, str) else value


Board = Annotated[BoardSeed, BeforeValidator(_coerce_board)]


def _none_to_empty(value: object) -> object:
    return [] if value is None else value


class Seeds(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ats: dict[AtsName, Annotated[list[Board], BeforeValidator(_none_to_empty)]] = Field(
        default_factory=dict
    )
    domains: Annotated[list[str], BeforeValidator(_none_to_empty)] = Field(default_factory=list)

    @field_validator("domains")
    @classmethod
    def _valid_domains(cls, v: list[str]) -> list[str]:
        return [validate_domain(d) for d in v]

    def boards(self) -> list[tuple[AtsName, BoardSeed]]:
        return [(ats, board) for ats in ATS_NAMES for board in self.ats.get(ats, [])]

    def find_board(self, ats: AtsName, slug: str) -> BoardSeed | None:
        for board in self.ats.get(ats, []):
            if board.slug.lower() == slug.lower():
                return board
        return None


def validate_domain(value: str) -> str:
    domain = normalize_domain(value)
    if domain is None or not _DOMAIN.match(domain):
        raise SeedError(f"invalid domain {value!r}")
    return domain


def load_seeds(path: Path) -> Seeds:
    if not path.exists():
        return Seeds()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return Seeds.model_validate(data)


def _header_comments(path: Path) -> str:
    if not path.exists():
        return ""
    lines: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("#"):
            break
        lines.append(line)
    return "\n".join(lines) + "\n" if lines else ""


def save_seeds(path: Path, seeds: Seeds) -> None:
    """Write seeds back, keeping the file's leading comment block."""
    ats: dict[str, list[object]] = {}
    for name in ATS_NAMES:
        boards = seeds.ats.get(name)
        if boards:
            ats[name] = [
                b.slug
                if b.company is None and b.domain is None
                else b.model_dump(exclude_none=True)
                for b in boards
            ]
    body = yaml.safe_dump(
        {"ats": ats, "domains": seeds.domains}, sort_keys=False, allow_unicode=True
    )
    path.write_text(_header_comments(path) + body, encoding="utf-8")


def parse_target(target: str) -> tuple[AtsName, str] | str:
    """``greenhouse:acme`` → ``("greenhouse", "acme")``; ``acme.com`` → ``"acme.com"``."""
    target = target.strip()
    if ":" in target and "://" not in target:
        ats, _, slug = target.partition(":")
        ats = ats.strip().lower()
        if ats not in ATS_NAMES:
            raise SeedError(f"unknown ATS {ats!r}; expected one of {', '.join(ATS_NAMES)}")
        slug = slug.strip()
        if not _SLUG.match(slug):
            raise SeedError(f"invalid board slug {slug!r}")
        return ats, slug
    return validate_domain(target)


def add_seed(path: Path, target: str) -> tuple[str, bool]:
    """Add a seed. Returns ``(normalized_target, added)``; ``added`` is False if already there."""
    seeds = load_seeds(path)
    parsed = parse_target(target)
    if isinstance(parsed, str):
        if parsed in seeds.domains:
            return parsed, False
        seeds.domains.append(parsed)
        label = parsed
    else:
        ats, slug = parsed
        label = f"{ats}:{slug}"
        if seeds.find_board(ats, slug) is not None:
            return label, False
        seeds.ats.setdefault(ats, []).append(BoardSeed(slug=slug))
    save_seeds(path, seeds)
    return label, True
