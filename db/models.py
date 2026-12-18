"""SQLAlchemy 2.x tables for the whole system (finder/CLAUDE.md §6). Engine and sessions are in
``db.engine``.

Columns beyond the ``offers`` fields in §6 are derived from the rest of the plan:
- ``domains``: robots cache with TTL (§3.1), block status and the consecutive-failed-runs counter
  (§3 retries), JS-required flag (§7.3), yield stats used for prioritization (§7.8).
- ``frontier_urls``: SKIP LOCKED queue (§5), depth caps (§3), sitemap ``lastmod`` (§7.2),
  conditional GET + content hash (§7.3), page type (§7.4).
- ``companies``: ATS + Colombia eligibility memory (§7.6) and yield stats (§7.8).
- ``offers``: §6 flattened, plus the dedupe fingerprint (§7.7) and freshness counters (§7.8).
- ``crawl_runs``: one row per ``poll-ats`` / ``crawl`` invocation; feeds freshness and stats.
- ``llm_calls``: purpose, tokens, cache hits/misses, cost estimate (§7.9).
- ``offer_analyses``: the tailor's cached offer analyses (tailor/CLAUDE.md §6.1).
- ``tailored_cvs``: one row per CV the tailor made, and where it stands (tailor/CLAUDE.md §9.5).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from typing import Any, get_args

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from schemas.offer import (
    EligibilityMethod,
    ExtractionMethod,
    OfferStatus,
    RemoteType,
    SalaryPeriod,
    SourceType,
    Verdict,
)

# Stable constraint names so Alembic autogenerate/diffs are deterministic.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Enumerated values that only exist in the DB layer (the rest come from schemas.offer).
DOMAIN_STATUSES = ("active", "blocked")
COLOMBIA_ELIGIBILITY = ("confirmed_yes", "confirmed_no", "unknown")
FRONTIER_STATUSES = ("pending", "in_progress", "done", "skipped", "failed")
PAGE_TYPES = ("posting", "listing", "other")
RUN_KINDS = ("poll_ats", "poll_feeds", "crawl", "discover", "freshness")
BOARD_STATUSES = ("candidate", "active", "missing")
BOARD_SOURCES = ("seed", "offer_link", "crawl", "feed_company", "directory")
SITE_SOURCES = ("seed", "directory")
RUN_STATUSES = ("running", "completed", "failed", "aborted")
LLM_PURPOSES = (
    "extract",
    "classify",
    "eligibility",
    "tailor_analyze",
    "tailor_write",
    "tailor_check",
)
LLM_MODES = ("strict", "json")
CV_STATUSES = ("draft", "approved")


def _values(literal: Any) -> tuple[str, ...]:
    return tuple(get_args(literal))


def one_of(
    column: str, values: Iterable[str], name: str, *, nullable: bool = False
) -> CheckConstraint:
    """CHECK constraint restricting ``column`` to ``values``.

    DECISION: enumerations are TEXT + CHECK instead of native Postgres ENUM types, because adding a
    value later (e.g. a new ATS or region) is then a plain constraint swap in a migration instead of
    ALTER TYPE gymnastics.
    """
    quoted = ", ".join(f"'{v}'" for v in values)
    expr = f"{column} IN ({quoted})"
    if nullable:
        expr = f"{column} IS NULL OR {expr}"
    return CheckConstraint(expr, name=name)


def _now() -> Any:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Domain(Base):
    __tablename__ = "domains"
    __table_args__ = (
        one_of("status", DOMAIN_STATUSES, "status"),
        one_of("source", SITE_SOURCES, "source", nullable=True),
    )

    domain: Mapped[str] = mapped_column(String(255), primary_key=True)  # lowercased host
    status: Mapped[str] = mapped_column(String(16), server_default="active")
    block_reason: Mapped[str | None] = mapped_column(Text)
    blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consecutive_failed_runs: Mapped[int] = mapped_column(Integer, server_default="0")

    robots_txt: Mapped[str | None] = mapped_column(Text)
    robots_status_code: Mapped[int | None] = mapped_column(Integer)
    robots_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    robots_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    crawl_delay_seconds: Mapped[float | None] = mapped_column(Float)

    js_required: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))

    # Company sites to crawl have a source; other rows only hold robots.txt and block state.
    source: Mapped[str | None] = mapped_column(String(16))
    company: Mapped[str | None] = mapped_column(Text)
    careers_url: Mapped[str | None] = mapped_column(Text)
    next_crawl_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    offers_found: Mapped[int] = mapped_column(Integer, server_default="0")
    eligible_count: Mapped[int] = mapped_column(Integer, server_default="0")
    last_eligible_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    runs_without_eligible: Mapped[int] = mapped_column(Integer, server_default="0")
    last_crawled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class Company(Base):
    __tablename__ = "companies"
    __table_args__ = (
        one_of("colombia_eligibility", COLOMBIA_ELIGIBILITY, "colombia_eligibility"),
        Index(None, "ats", "ats_slug", unique=True, postgresql_where=text("ats_slug IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text)
    name_normalized: Mapped[str] = mapped_column(Text, index=True)
    domain: Mapped[str | None] = mapped_column(String(255), unique=True)
    ats: Mapped[str | None] = mapped_column(String(32))
    ats_slug: Mapped[str | None] = mapped_column(String(255))

    colombia_eligibility: Mapped[str] = mapped_column(String(16), server_default="unknown")
    colombia_eligibility_evidence: Mapped[str | None] = mapped_column(Text)
    colombia_eligibility_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    offers_found: Mapped[int] = mapped_column(Integer, server_default="0")
    eligible_count: Mapped[int] = mapped_column(Integer, server_default="0")
    last_eligible_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class AtsBoard(Base):
    """A known ATS board, its yield and when to poll it next (§7.0)."""

    __tablename__ = "ats_boards"
    __table_args__ = (
        one_of("status", BOARD_STATUSES, "status"),
        one_of("source", BOARD_SOURCES, "source"),
        UniqueConstraint("ats", "slug"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ats: Mapped[str] = mapped_column(String(32))
    slug: Mapped[str] = mapped_column(String(255))
    company: Mapped[str | None] = mapped_column(Text)
    # candidate: a guess nobody has checked; missing: the board answered 404.
    status: Mapped[str] = mapped_column(String(16), server_default="candidate")
    source: Mapped[str] = mapped_column(String(16))
    found_in: Mapped[str | None] = mapped_column(Text)  # URL or company it came from

    offers_found: Mapped[int] = mapped_column(Integer, server_default="0")  # target roles
    eligible_count: Mapped[int] = mapped_column(Integer, server_default="0")
    last_eligible_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    polls: Mapped[int] = mapped_column(Integer, server_default="0")
    empty_polls: Mapped[int] = mapped_column(Integer, server_default="0")  # in a row
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_poll_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    created_at: Mapped[datetime] = _now()


class CrawlRun(Base):
    __tablename__ = "crawl_runs"
    __table_args__ = (
        one_of("kind", RUN_KINDS, "kind"),
        one_of("status", RUN_STATUSES, "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), server_default="running")
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    started_at: Mapped[datetime] = _now()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    pages_fetched: Mapped[int] = mapped_column(Integer, server_default="0")
    pages_skipped: Mapped[int] = mapped_column(Integer, server_default="0")
    offers_found: Mapped[int] = mapped_column(Integer, server_default="0")
    offers_new: Mapped[int] = mapped_column(Integer, server_default="0")
    offers_eligible: Mapped[int] = mapped_column(Integer, server_default="0")
    offers_closed: Mapped[int] = mapped_column(Integer, server_default="0")
    llm_calls_count: Mapped[int] = mapped_column(Integer, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)


class FrontierUrl(Base):
    __tablename__ = "frontier_urls"
    __table_args__ = (
        one_of("status", FRONTIER_STATUSES, "status"),
        one_of("page_type", PAGE_TYPES, "page_type", nullable=True),
        # Serves: WHERE status='pending' AND next_fetch_at <= now() ORDER BY priority DESC
        #         FOR UPDATE SKIP LOCKED
        Index("ix_frontier_urls_dequeue", "status", "next_fetch_at", text("priority DESC")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    url: Mapped[str] = mapped_column(Text, unique=True)
    domain: Mapped[str] = mapped_column(ForeignKey("domains.domain"), index=True)
    depth: Mapped[int] = mapped_column(Integer, server_default="0")
    priority: Mapped[float] = mapped_column(Float, server_default="0")
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    page_type: Mapped[str | None] = mapped_column(String(16))
    discovered_from: Mapped[str | None] = mapped_column(Text)
    sitemap_lastmod: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    etag: Mapped[str | None] = mapped_column(Text)
    last_modified: Mapped[str | None] = mapped_column(Text)  # raw Last-Modified header value
    content_hash: Mapped[str | None] = mapped_column(String(64))
    http_status: Mapped[int | None] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    skip_reason: Mapped[str | None] = mapped_column(Text)
    next_fetch_at: Mapped[datetime] = _now()
    last_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_id: Mapped[int | None] = mapped_column(ForeignKey("crawl_runs.id"))

    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class OfferRow(Base):
    __tablename__ = "offers"
    __table_args__ = (
        one_of("source_type", _values(SourceType), "source_type"),
        one_of("remote_type", _values(RemoteType), "remote_type"),
        one_of("status", _values(OfferStatus), "status"),
        one_of("extraction_method", _values(ExtractionMethod), "extraction_method"),
        one_of("salary_period", _values(SalaryPeriod), "salary_period", nullable=True),
        one_of("eligibility_verdict", _values(Verdict), "eligibility_verdict"),
        one_of("eligibility_method", _values(EligibilityMethod), "eligibility_method"),
        CheckConstraint(
            "eligibility_confidence >= 0 AND eligibility_confidence <= 1",
            name="eligibility_confidence_range",
        ),
        # Default `finder show` query: open + eligible, in its exact sort order
        # (store.query_offers: date_posted DESC NULLS LAST, first_seen DESC, id).
        Index(
            "ix_offers_show",
            "status",
            "eligibility_verdict",
            text("date_posted DESC NULLS LAST"),
            text("first_seen DESC"),
            "id",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_url: Mapped[str] = mapped_column(Text)
    canonical_url: Mapped[str] = mapped_column(Text, unique=True)
    apply_url: Mapped[str | None] = mapped_column(Text)
    source_type: Mapped[str] = mapped_column(String(16))
    ats: Mapped[str | None] = mapped_column(String(32))
    feed: Mapped[str | None] = mapped_column(String(32))
    company: Mapped[str] = mapped_column(Text)
    company_domain: Mapped[str | None] = mapped_column(String(255))
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"), index=True)
    title: Mapped[str] = mapped_column(Text)
    title_normalized: Mapped[str] = mapped_column(Text)
    seniority: Mapped[str | None] = mapped_column(String(32))
    description_text: Mapped[str] = mapped_column(Text)
    description_html: Mapped[str | None] = mapped_column(Text)
    location_raw: Mapped[str | None] = mapped_column(Text)
    remote_type: Mapped[str] = mapped_column(String(16))
    employment_type: Mapped[str | None] = mapped_column(String(32))

    salary_min: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    salary_max: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    salary_currency: Mapped[str | None] = mapped_column(String(3))
    salary_period: Mapped[str | None] = mapped_column(String(8))

    date_posted: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(8), server_default="open")
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    missing_runs: Mapped[int] = mapped_column(Integer, server_default="0")  # §7.8: 2 → closed
    last_seen_run_id: Mapped[int | None] = mapped_column(ForeignKey("crawl_runs.id"))
    extraction_method: Mapped[str] = mapped_column(String(16))
    # What lists this offer and so can tell when it's gone: "lever:acme", or a crawled site.
    source_key: Mapped[str | None] = mapped_column(String(300), index=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    eligibility_verdict: Mapped[str] = mapped_column(String(16))
    eligibility_confidence: Mapped[float] = mapped_column(Float)
    eligibility_regions: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]")
    )
    eligibility_evidence: Mapped[str | None] = mapped_column(Text)
    eligibility_method: Mapped[str] = mapped_column(String(16))

    dedupe_fingerprint: Mapped[str] = mapped_column(String(64), index=True)  # §7.7 secondary key
    content_hash: Mapped[str | None] = mapped_column(String(64))

    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class LlmCall(Base):
    __tablename__ = "llm_calls"
    __table_args__ = (
        one_of("purpose", LLM_PURPOSES, "purpose"),
        one_of("mode", LLM_MODES, "mode"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    crawl_run_id: Mapped[int | None] = mapped_column(ForeignKey("crawl_runs.id"), index=True)
    purpose: Mapped[str] = mapped_column(String(16))
    model: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(8))
    subject_url: Mapped[str | None] = mapped_column(Text)
    offer_id: Mapped[str | None] = mapped_column(String(64))
    prompt_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    completion_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    cache_hit_tokens: Mapped[int | None] = mapped_column(Integer)
    cache_miss_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_estimate_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default="0")
    attempts: Mapped[int] = mapped_column(Integer, server_default="1")
    success: Mapped[bool] = mapped_column(Boolean)
    error: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _now()


class OfferAnalysisRow(Base):
    """An offer analysis, keyed by what produced it, so tailoring the same posting again is free."""

    __tablename__ = "offer_analyses"

    # sha256 of title + description + the analysis prompt version.
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    offer_id: Mapped[str | None] = mapped_column(
        ForeignKey("offers.id", ondelete="SET NULL"), index=True
    )
    prompt_version: Mapped[str] = mapped_column(String(16))
    model: Mapped[str] = mapped_column(String(64))
    analysis: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _now()


class TailoredCv(Base):
    """A CV made for one offer: its draft, coverage, PDF and whether the owner approved it."""

    __tablename__ = "tailored_cvs"
    __table_args__ = (one_of("status", CV_STATUSES, "status"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    offer_id: Mapped[str | None] = mapped_column(
        ForeignKey("offers.id", ondelete="SET NULL"), index=True
    )
    company: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    language: Mapped[str] = mapped_column(String(2))
    out_dir: Mapped[str] = mapped_column(Text, unique=True)  # absolute path of the draft's folder
    profile_hash: Mapped[str] = mapped_column(String(64))
    analysis: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    draft: Mapped[dict[str, Any]] = mapped_column(JSONB)
    coverage: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    pdf_path: Mapped[str | None] = mapped_column(Text)
    # Hash of the draft the PDF was rendered from: approving needs the two to match.
    rendered_draft_hash: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), server_default="draft")
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default="0")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()
