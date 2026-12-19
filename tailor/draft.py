"""The draft CV: what the writer produces and the owner edits (tailor/CLAUDE.md §6.3).

After ``tailor make``, ``draft.yaml`` is the source of truth. Every line carries the IDs of the
profile facts it comes from; ``tailor.validate`` checks them.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from candidate.profile import ProfileIndex, without_management
from schemas.analysis import Language

LineKind = Literal["headline", "summary", "bullet", "project", "cover"]


class Line(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    # IDs of the profile entries this line comes from. At least one: the validator enforces it,
    # so that a sourceless line is reported instead of failing to load.
    sources: list[str] = Field(default_factory=list)


class RoleBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experience_id: str
    title: str  # the role's title or one of its titles_alt
    bullets: list[Line] = Field(default_factory=list)


class CVContent(BaseModel):
    """The part the writer produces. Companies, dates and contact details come from the profile."""

    model_config = ConfigDict(extra="forbid")

    headline: Line
    summary: list[Line] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list, description="Skill IDs, most relevant first.")
    roles: list[RoleBlock] = Field(default_factory=list)
    projects: list[Line] = Field(default_factory=list)
    education: list[str] = Field(default_factory=list, description="Education IDs.")
    certifications: list[str] = Field(default_factory=list, description="Certification IDs.")


class Draft(CVContent):
    offer_id: str | None = None
    language: Language = "en"
    company: str  # the employer the CV is for, used in file names
    title: str  # the job title applied for
    pages: Literal[1, 2] = 2
    management: bool = True  # false: management roles are folded (candidate.without_management)
    keywords: list[str] = Field(default_factory=list)  # from the offer, for the ATS report
    cover_note: list[Line] = Field(default_factory=list)

    def content(self) -> CVContent:
        return CVContent.model_validate(self.model_dump(include=set(CVContent.model_fields)))


def index_for(draft: Draft, index: ProfileIndex) -> ProfileIndex:
    """The profile this draft was written from, and must be checked and rendered against."""
    return index if draft.management else without_management(index)


class DraftError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class LineRef:
    path: str  # "roles[0].bullets[2]"
    line: Line
    kind: LineKind
    experience_id: str | None = None  # for bullets


def iter_lines(draft: CVContent | Draft) -> Iterator[LineRef]:
    yield LineRef("headline", draft.headline, "headline")
    for i, line in enumerate(draft.summary):
        yield LineRef(f"summary[{i}]", line, "summary")
    for r, role in enumerate(draft.roles):
        for b, line in enumerate(role.bullets):
            yield LineRef(f"roles[{r}].bullets[{b}]", line, "bullet", role.experience_id)
    for i, line in enumerate(draft.projects):
        yield LineRef(f"projects[{i}]", line, "project")
    if isinstance(draft, Draft):
        for i, line in enumerate(draft.cover_note):
            yield LineRef(f"cover_note[{i}]", line, "cover")


# --- YAML -----------------------------------------------------------------------------------

_HEADER = """\
# Draft CV. Edit freely, then run `tailor check` and `tailor render` on this file.
# Every line lists the profile IDs it comes from in `sources`; keep them true when you edit.
# Skills, education and certifications are profile IDs; companies and dates come from the profile.
"""


class _Dumper(yaml.SafeDumper):
    pass


def _represent_list(dumper: yaml.SafeDumper, data: list[Any]) -> yaml.SequenceNode:
    # Lists of plain values (sources, skill IDs) on one line keep the file short and readable.
    flow = all(isinstance(v, str | int | float) for v in data) and len(data) > 0
    return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=flow)


_Dumper.add_representer(list, _represent_list)


def dump_draft(draft: Draft) -> str:
    body = yaml.dump(
        draft.model_dump(mode="json"),
        Dumper=_Dumper,
        sort_keys=False,
        allow_unicode=True,
        width=100,
    )
    return _HEADER + body


def save_draft(draft: Draft, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_draft(draft), encoding="utf-8", newline="\n")


def parse_draft(text: str) -> Draft:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark is not None else ""
        raise DraftError([f"not valid YAML{where}"]) from exc
    try:
        return Draft.model_validate(data)
    except ValidationError as exc:
        raise DraftError(
            [
                f"{'.'.join(str(p) for p in err['loc']) or '(root)'}: {err['msg']}"
                for err in exc.errors(include_input=False, include_url=False)
            ]
        ) from exc


def load_draft(path: Path) -> Draft:
    if not path.is_file():
        raise DraftError([f"no draft at {path}"])
    return parse_draft(path.read_text(encoding="utf-8"))


def draft_hash(draft: Draft) -> str:
    """Hash of the content, ignoring YAML formatting and comments."""
    canonical = json.dumps(draft.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()
