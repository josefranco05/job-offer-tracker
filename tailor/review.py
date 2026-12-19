"""``tailor_check``: an LLM reads each line next to its sources and flags overstatements.

Warnings only (§2 rule 2): it can never clear a validator error, and nothing is auto-fixed. The
owner decides.
"""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field

from candidate.profile import ProfileIndex
from llm.base import LLMProvider, Prompt
from tailor.draft import Draft, iter_lines
from tailor.validate import Finding

SYSTEM_PROMPT = """\
You review a CV for truthfulness. Each line comes with the source texts it claims to be based on.
Flag a line when it says more than its sources: a stronger role or responsibility, a bigger
scope or impact, a result the sources don't state, a technology or domain they don't mention, or
a vaguer claim that suggests more than they say. Rephrasing and reordering are fine; so is
leaving things out. Don't flag style.

Return only the flagged lines: their `path` exactly as given, and a short `reason` (one sentence).
Return an empty list when every line is supported.
"""


class Flag(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    reason: str


class ReviewAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flags: list[Flag] = Field(default_factory=list)


def review_input(draft: Draft, index: ProfileIndex) -> list[dict[str, object]]:
    summaries = {s.id: s.text for s in index.profile.summaries}
    items: list[dict[str, object]] = []
    for ref in iter_lines(draft):
        sources = [
            index.facts[s].fact.text if s in index.facts else summaries.get(s, s)
            for s in ref.line.sources
        ]
        items.append({"path": ref.path, "line": ref.line.text, "sources": sources})
    return items


async def review(draft: Draft, index: ProfileIndex, llm: LLMProvider) -> list[Finding]:
    items = review_input(draft, index)
    prompt = Prompt(
        system=SYSTEM_PROMPT,
        user=json.dumps(items, ensure_ascii=False, indent=1),
        purpose="tailor_check",
        offer_id=draft.offer_id,
    )
    answer = await llm.structured(prompt, ReviewAnswer)
    paths = {str(i["path"]) for i in items}
    return [
        Finding("warning", flag.path, "may_overstate", flag.reason.strip()[:300])
        for flag in answer.flags
        if flag.path in paths  # anything else is noise from the model
    ]
