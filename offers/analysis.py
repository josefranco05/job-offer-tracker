"""What does the offer ask for? One ``tailor_analyze`` call, cached by content."""

from __future__ import annotations

import hashlib

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from common.text import squash
from db.engine import session_scope
from db.models import OfferAnalysisRow
from llm.base import LLMProvider, Prompt
from offers.posting import Posting
from schemas.analysis import OfferAnalysis

# Bump when SYSTEM_PROMPT changes: cached analyses from the old prompt are then not reused.
PROMPT_VERSION = "a1"
MAX_POSTING_CHARS = 12_000
_BULLETS = "-*>\u2022\u00b7\u2013\u2014"  # list markers and dashes

SYSTEM_PROMPT = """\
You read a job posting and list what it asks of candidates.

Return:
- title: the job title as the posting states it.
- seniority: junior, mid, senior, staff, principal, lead or null if not stated.
- language: "en" if the posting is written in English, "es" if in Spanish.
- domain: the business domain in one or two words (fintech, logistics, healthcare...) or null.
- requirements: every requirement or qualification, one per item.
  - id: r1, r2, r3... in order.
  - text: the requirement copied VERBATIM from the posting: same words, no paraphrase, no
    summary. A requirement that isn't a verbatim quote is discarded.
  - kind: "must" for required, "nice" for preferred / bonus / nice to have. When the posting
    doesn't say, use "must".
  - skills: the technologies, tools or practices the requirement names, written exactly as the
    posting writes them. Empty if it names none.
- keywords: up to 25 terms an applicant tracking system would match on (technologies, methods,
  domain terms), written exactly as in the posting.

Never add a requirement the posting doesn't state. Responsibilities ("you will build...") count as
requirements only if they name a skill or technology.
"""


def analysis_key(posting: Posting) -> str:
    raw = f"{posting.title}\n{posting.description}\n{PROMPT_VERSION}"
    return hashlib.sha256(raw.encode()).hexdigest()


def analysis_prompt(posting: Posting) -> Prompt:
    description = posting.description[:MAX_POSTING_CHARS]
    user = f"Company: {posting.company}\nTitle: {posting.title}\n\nPosting:\n{description}"
    return Prompt(
        system=SYSTEM_PROMPT, user=user, purpose="tailor_analyze", offer_id=posting.offer_id
    )


def keep_verbatim(analysis: OfferAnalysis, posting: Posting) -> OfferAnalysis:
    """Drop requirements that aren't quotes, and keywords the posting doesn't contain.

    Comparison ignores whitespace, case, accents, list markers and trailing punctuation.
    """
    text = squash(posting.text)
    requirements = [r for r in analysis.requirements if (q := _quote(r.text)) and q in text]
    # DECISION: keywords get the same treatment as requirements: they feed the skill labels and
    # the ATS report, so an invented keyword would put the offer's words where they don't belong.
    keywords = list(dict.fromkeys(k for k in analysis.keywords if k.strip() and squash(k) in text))
    return analysis.model_copy(update={"requirements": requirements, "keywords": keywords})


def _quote(text: str) -> str:
    return squash(text).strip(_BULLETS + " ").rstrip(".;:, ")


async def analyze(posting: Posting, llm: LLMProvider) -> OfferAnalysis:
    analysis = await llm.structured(analysis_prompt(posting), OfferAnalysis)
    return keep_verbatim(analysis, posting)


# --- cache ----------------------------------------------------------------------------------


async def load_analysis(session: AsyncSession, key: str) -> OfferAnalysis | None:
    row = await session.get(OfferAnalysisRow, key)
    return None if row is None else OfferAnalysis.model_validate(row.analysis)


async def save_analysis(
    session: AsyncSession,
    *,
    key: str,
    offer_id: str | None,
    prompt_version: str,
    model: str,
    analysis: OfferAnalysis,
) -> None:
    await session.merge(
        OfferAnalysisRow(
            key=key,
            offer_id=offer_id,
            prompt_version=prompt_version,
            model=model,
            analysis=analysis.model_dump(mode="json"),
        )
    )


async def get_analysis(
    engine: AsyncEngine, posting: Posting, llm: LLMProvider, model: str
) -> tuple[OfferAnalysis, bool]:
    """The cached analysis of this exact posting, or a new one (then cached)."""
    key = analysis_key(posting)
    async with session_scope(engine) as session:
        cached = await load_analysis(session, key)
    if cached is not None:
        return cached, True
    analysis = await analyze(posting, llm)
    async with session_scope(engine) as session:
        await save_analysis(
            session,
            key=key,
            offer_id=posting.offer_id,
            prompt_version=PROMPT_VERSION,
            model=model,
            analysis=analysis,
        )
    return analysis, False
