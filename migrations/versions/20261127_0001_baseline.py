"""Baseline schema: offers, frontier_urls, domains, companies, crawl_runs, llm_calls.

Revision ID: 0001
Revises:
Create Date: 2026-11-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "companies",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_normalized", sa.Text(), nullable=False),
        sa.Column("domain", sa.String(length=255), nullable=True),
        sa.Column("ats", sa.String(length=32), nullable=True),
        sa.Column("ats_slug", sa.String(length=255), nullable=True),
        sa.Column(
            "colombia_eligibility", sa.String(length=16), server_default="unknown", nullable=False
        ),
        sa.Column("colombia_eligibility_evidence", sa.Text(), nullable=True),
        sa.Column("colombia_eligibility_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("offers_found", sa.Integer(), server_default="0", nullable=False),
        sa.Column("eligible_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_eligible_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "colombia_eligibility IN ('confirmed_yes', 'confirmed_no', 'unknown')",
            name=op.f("ck_companies_colombia_eligibility"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_companies")),
        sa.UniqueConstraint("domain", name=op.f("uq_companies_domain")),
    )
    op.create_index(
        op.f("ix_companies_ats_ats_slug"),
        "companies",
        ["ats", "ats_slug"],
        unique=True,
        postgresql_where=sa.text("ats_slug IS NOT NULL"),
    )
    op.create_index(
        op.f("ix_companies_name_normalized"), "companies", ["name_normalized"], unique=False
    )
    op.create_table(
        "crawl_runs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="running", nullable=False),
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pages_fetched", sa.Integer(), server_default="0", nullable=False),
        sa.Column("pages_skipped", sa.Integer(), server_default="0", nullable=False),
        sa.Column("offers_found", sa.Integer(), server_default="0", nullable=False),
        sa.Column("offers_new", sa.Integer(), server_default="0", nullable=False),
        sa.Column("offers_eligible", sa.Integer(), server_default="0", nullable=False),
        sa.Column("offers_closed", sa.Integer(), server_default="0", nullable=False),
        sa.Column("llm_calls_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint("kind IN ('poll_ats', 'crawl')", name=op.f("ck_crawl_runs_kind")),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'failed', 'aborted')",
            name=op.f("ck_crawl_runs_status"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_crawl_runs")),
    )
    op.create_table(
        "domains",
        sa.Column("domain", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.Column("block_reason", sa.Text(), nullable=True),
        sa.Column("blocked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consecutive_failed_runs", sa.Integer(), server_default="0", nullable=False),
        sa.Column("robots_txt", sa.Text(), nullable=True),
        sa.Column("robots_status_code", sa.Integer(), nullable=True),
        sa.Column("robots_fetched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("robots_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("crawl_delay_seconds", sa.Float(), nullable=True),
        sa.Column("js_required", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("offers_found", sa.Integer(), server_default="0", nullable=False),
        sa.Column("eligible_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_eligible_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("runs_without_eligible", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_crawled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("status IN ('active', 'blocked')", name=op.f("ck_domains_status")),
        sa.PrimaryKeyConstraint("domain", name=op.f("pk_domains")),
    )
    op.create_table(
        "frontier_urls",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("domain", sa.String(length=255), nullable=False),
        sa.Column("depth", sa.Integer(), server_default="0", nullable=False),
        sa.Column("priority", sa.Float(), server_default="0", nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("page_type", sa.String(length=16), nullable=True),
        sa.Column("discovered_from", sa.Text(), nullable=True),
        sa.Column("sitemap_lastmod", sa.DateTime(timezone=True), nullable=True),
        sa.Column("etag", sa.Text(), nullable=True),
        sa.Column("last_modified", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("skip_reason", sa.Text(), nullable=True),
        sa.Column(
            "next_fetch_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_fetched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "page_type IS NULL OR page_type IN ('posting', 'listing', 'other')",
            name=op.f("ck_frontier_urls_page_type"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'in_progress', 'done', 'skipped', 'failed')",
            name=op.f("ck_frontier_urls_status"),
        ),
        sa.ForeignKeyConstraint(
            ["domain"], ["domains.domain"], name=op.f("fk_frontier_urls_domain_domains")
        ),
        sa.ForeignKeyConstraint(
            ["last_run_id"], ["crawl_runs.id"], name=op.f("fk_frontier_urls_last_run_id_crawl_runs")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_frontier_urls")),
        sa.UniqueConstraint("url", name=op.f("uq_frontier_urls_url")),
    )
    op.create_index(
        "ix_frontier_urls_dequeue",
        "frontier_urls",
        ["status", "next_fetch_at", sa.literal_column("priority DESC")],
        unique=False,
    )
    op.create_index(op.f("ix_frontier_urls_domain"), "frontier_urls", ["domain"], unique=False)
    op.create_table(
        "llm_calls",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("crawl_run_id", sa.BigInteger(), nullable=True),
        sa.Column("purpose", sa.String(length=16), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("subject_url", sa.Text(), nullable=True),
        sa.Column("offer_id", sa.String(length=64), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completion_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cache_hit_tokens", sa.Integer(), nullable=True),
        sa.Column("cache_miss_tokens", sa.Integer(), nullable=True),
        sa.Column(
            "cost_estimate_usd",
            sa.Numeric(precision=12, scale=6),
            server_default="0",
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="1", nullable=False),
        sa.Column("success", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("mode IN ('strict', 'json')", name=op.f("ck_llm_calls_mode")),
        sa.CheckConstraint(
            "purpose IN ('extract', 'classify', 'eligibility')", name=op.f("ck_llm_calls_purpose")
        ),
        sa.ForeignKeyConstraint(
            ["crawl_run_id"], ["crawl_runs.id"], name=op.f("fk_llm_calls_crawl_run_id_crawl_runs")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_calls")),
    )
    op.create_index(op.f("ix_llm_calls_crawl_run_id"), "llm_calls", ["crawl_run_id"], unique=False)
    op.create_table(
        "offers",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("canonical_url", sa.Text(), nullable=False),
        sa.Column("apply_url", sa.Text(), nullable=True),
        sa.Column("source_type", sa.String(length=16), nullable=False),
        sa.Column("ats", sa.String(length=32), nullable=True),
        sa.Column("company", sa.Text(), nullable=False),
        sa.Column("company_domain", sa.String(length=255), nullable=True),
        sa.Column("company_id", sa.BigInteger(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("title_normalized", sa.Text(), nullable=False),
        sa.Column("seniority", sa.String(length=32), nullable=True),
        sa.Column("description_text", sa.Text(), nullable=False),
        sa.Column("description_html", sa.Text(), nullable=True),
        sa.Column("location_raw", sa.Text(), nullable=True),
        sa.Column("remote_type", sa.String(length=16), nullable=False),
        sa.Column("employment_type", sa.String(length=32), nullable=True),
        sa.Column("salary_min", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("salary_max", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("salary_currency", sa.String(length=3), nullable=True),
        sa.Column("salary_period", sa.String(length=8), nullable=True),
        sa.Column("date_posted", sa.DateTime(timezone=True), nullable=True),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=8), server_default="open", nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("missing_runs", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_seen_run_id", sa.BigInteger(), nullable=True),
        sa.Column("extraction_method", sa.String(length=16), nullable=False),
        sa.Column("eligibility_verdict", sa.String(length=16), nullable=False),
        sa.Column("eligibility_confidence", sa.Float(), nullable=False),
        sa.Column(
            "eligibility_regions",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("eligibility_evidence", sa.Text(), nullable=True),
        sa.Column("eligibility_method", sa.String(length=16), nullable=False),
        sa.Column("dedupe_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "eligibility_method IN ('structured', 'ats', 'rules', 'llm')",
            name=op.f("ck_offers_eligibility_method"),
        ),
        sa.CheckConstraint(
            "eligibility_verdict IN ('eligible', 'ineligible', 'unknown')",
            name=op.f("ck_offers_eligibility_verdict"),
        ),
        sa.CheckConstraint(
            "extraction_method IN ('ats', 'jsonld', 'microdata', 'llm')",
            name=op.f("ck_offers_extraction_method"),
        ),
        sa.CheckConstraint(
            "remote_type IN ('remote', 'hybrid', 'onsite', 'unknown')",
            name=op.f("ck_offers_remote_type"),
        ),
        sa.CheckConstraint(
            "salary_period IS NULL OR salary_period IN ('hour', 'month', 'year')",
            name=op.f("ck_offers_salary_period"),
        ),
        sa.CheckConstraint(
            "source_type IN ('ats_api', 'crawl')", name=op.f("ck_offers_source_type")
        ),
        sa.CheckConstraint("status IN ('open', 'closed')", name=op.f("ck_offers_status")),
        sa.CheckConstraint(
            "eligibility_confidence >= 0 AND eligibility_confidence <= 1",
            name=op.f("ck_offers_eligibility_confidence_range"),
        ),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_offers_company_id_companies")
        ),
        sa.ForeignKeyConstraint(
            ["last_seen_run_id"],
            ["crawl_runs.id"],
            name=op.f("fk_offers_last_seen_run_id_crawl_runs"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_offers")),
        sa.UniqueConstraint("canonical_url", name=op.f("uq_offers_canonical_url")),
    )
    op.create_index(op.f("ix_offers_company_id"), "offers", ["company_id"], unique=False)
    op.create_index(
        op.f("ix_offers_dedupe_fingerprint"), "offers", ["dedupe_fingerprint"], unique=False
    )
    op.create_index(
        op.f("ix_offers_status_eligibility_verdict_last_seen"),
        "offers",
        ["status", "eligibility_verdict", "last_seen"],
        unique=False,
    )


def downgrade() -> None:
    # Reverse dependency order; indexes are dropped with their tables.
    for table in ("offers", "llm_calls", "frontier_urls", "domains", "crawl_runs", "companies"):
        op.drop_table(table)
