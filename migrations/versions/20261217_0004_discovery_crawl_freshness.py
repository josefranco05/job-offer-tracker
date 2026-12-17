"""Board discovery, crawler scheduling and freshness.

- ``ats_boards``: every known board, where it came from, its yield and when to poll it next.
- ``domains``: company sites to crawl (``source``), their careers page and next crawl.
- ``offers``: ``source_key`` (the board or site that lists the offer) and ``last_checked_at``.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RUN_KINDS = op.f("ck_crawl_runs_kind")


def upgrade() -> None:
    op.create_table(
        "ats_boards",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("ats", sa.String(length=32), nullable=False),
        sa.Column("slug", sa.String(length=255), nullable=False),
        sa.Column("company", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="candidate", nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("found_in", sa.Text(), nullable=True),
        sa.Column("offers_found", sa.Integer(), server_default="0", nullable=False),
        sa.Column("eligible_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_eligible_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("polls", sa.Integer(), server_default="0", nullable=False),
        sa.Column("empty_polls", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "next_poll_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('candidate', 'active', 'missing')", name=op.f("ck_ats_boards_status")
        ),
        sa.CheckConstraint(
            "source IN ('seed', 'offer_link', 'crawl', 'feed_company', 'directory')",
            name=op.f("ck_ats_boards_source"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ats_boards")),
        sa.UniqueConstraint("ats", "slug", name=op.f("uq_ats_boards_ats_slug")),
    )
    op.create_index(op.f("ix_ats_boards_next_poll_at"), "ats_boards", ["next_poll_at"])

    op.add_column("domains", sa.Column("source", sa.String(length=16), nullable=True))
    op.add_column("domains", sa.Column("company", sa.Text(), nullable=True))
    op.add_column("domains", sa.Column("careers_url", sa.Text(), nullable=True))
    op.add_column("domains", sa.Column("next_crawl_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        op.f("ck_domains_source"), "domains", "source IS NULL OR source IN ('seed', 'directory')"
    )

    op.add_column("offers", sa.Column("source_key", sa.String(length=300), nullable=True))
    op.add_column("offers", sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(op.f("ix_offers_source_key"), "offers", ["source_key"])

    op.drop_constraint(RUN_KINDS, "crawl_runs", type_="check")
    op.create_check_constraint(
        RUN_KINDS,
        "crawl_runs",
        "kind IN ('poll_ats', 'poll_feeds', 'crawl', 'discover', 'freshness')",
    )


def downgrade() -> None:
    op.execute("UPDATE crawl_runs SET kind = 'crawl' WHERE kind IN ('discover', 'freshness')")
    op.drop_constraint(RUN_KINDS, "crawl_runs", type_="check")
    op.create_check_constraint(
        RUN_KINDS, "crawl_runs", "kind IN ('poll_ats', 'poll_feeds', 'crawl')"
    )
    op.drop_index(op.f("ix_offers_source_key"), table_name="offers")
    op.drop_column("offers", "last_checked_at")
    op.drop_column("offers", "source_key")
    op.drop_constraint(op.f("ck_domains_source"), "domains", type_="check")
    for column in ("next_crawl_at", "careers_url", "company", "source"):
        op.drop_column("domains", column)
    op.drop_index(op.f("ix_ats_boards_next_poll_at"), table_name="ats_boards")
    op.drop_table("ats_boards")
