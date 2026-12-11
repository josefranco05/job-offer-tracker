"""Index the offers ``show`` query by its actual sort order.

The baseline index was on ``last_seen``, but ``finder show`` sorts by
``date_posted DESC NULLS LAST, first_seen DESC, id``.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_INDEX = "ix_offers_status_eligibility_verdict_last_seen"


def upgrade() -> None:
    op.drop_index(OLD_INDEX, table_name="offers")
    op.create_index(
        "ix_offers_show",
        "offers",
        [
            "status",
            "eligibility_verdict",
            sa.literal_column("date_posted DESC NULLS LAST"),
            sa.literal_column("first_seen DESC"),
            "id",
        ],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_offers_show", table_name="offers")
    op.create_index(
        OLD_INDEX, "offers", ["status", "eligibility_verdict", "last_seen"], unique=False
    )
