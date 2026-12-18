"""Tailor: cached offer analyses, and the ``tailor_*`` LLM purposes.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FINDER_PURPOSES = "'extract', 'classify', 'eligibility'"
TAILOR_PURPOSES = "'tailor_analyze', 'tailor_write', 'tailor_check'"


def _purposes(values: str) -> None:
    name = op.f("ck_llm_calls_purpose")
    op.drop_constraint(name, "llm_calls", type_="check")
    op.create_check_constraint(name, "llm_calls", f"purpose IN ({values})")


def upgrade() -> None:
    _purposes(f"{FINDER_PURPOSES}, {TAILOR_PURPOSES}")
    op.create_table(
        "offer_analyses",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("offer_id", sa.String(length=64), nullable=True),
        sa.Column("prompt_version", sa.String(length=16), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("analysis", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["offer_id"],
            ["offers.id"],
            name=op.f("fk_offer_analyses_offer_id_offers"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_offer_analyses")),
    )
    op.create_index(op.f("ix_offer_analyses_offer_id"), "offer_analyses", ["offer_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_offer_analyses_offer_id"), table_name="offer_analyses")
    op.drop_table("offer_analyses")
    op.execute(f"DELETE FROM llm_calls WHERE purpose IN ({TAILOR_PURPOSES})")
    _purposes(FINDER_PURPOSES)
