"""Job feeds: ``offers.feed``, and ``feed`` / ``poll_feeds`` as allowed values.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _replace_check(table: str, column: str, values: str) -> None:
    name = op.f(f"ck_{table}_{column}")
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, f"{column} IN ({values})")


def upgrade() -> None:
    op.add_column("offers", sa.Column("feed", sa.String(length=32), nullable=True))
    _replace_check("offers", "source_type", "'ats_api', 'feed', 'crawl'")
    _replace_check("offers", "extraction_method", "'ats', 'jsonld', 'feed', 'microdata', 'llm'")
    _replace_check("crawl_runs", "kind", "'poll_ats', 'poll_feeds', 'crawl'")


def downgrade() -> None:
    # The old schema can't represent feed offers, so they go; polling the feeds restores them.
    op.execute("DELETE FROM offers WHERE source_type = 'feed' OR extraction_method = 'feed'")
    op.execute("UPDATE crawl_runs SET kind = 'poll_ats' WHERE kind = 'poll_feeds'")
    _replace_check("crawl_runs", "kind", "'poll_ats', 'crawl'")
    _replace_check("offers", "extraction_method", "'ats', 'jsonld', 'microdata', 'llm'")
    _replace_check("offers", "source_type", "'ats_api', 'crawl'")
    op.drop_column("offers", "feed")
