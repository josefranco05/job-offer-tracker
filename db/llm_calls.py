"""Recording LLM calls in ``llm_calls``, for every component."""

from __future__ import annotations

from dataclasses import asdict

from sqlalchemy.ext.asyncio import AsyncSession

from db.models import LlmCall
from llm.base import CallRecord


async def record_llm_call(
    session: AsyncSession, call: CallRecord, *, run_id: int | None = None
) -> None:
    """``run_id`` is the finder's crawl run; calls made outside one have none."""
    session.add(LlmCall(crawl_run_id=run_id, **asdict(call)))
