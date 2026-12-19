"""LLM purpose ``tailor_analyze`` becomes ``analyze``: offer analysis is shared.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-18
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OTHERS = "'extract', 'classify', 'eligibility', 'tailor_write', 'tailor_check'"


def _rename(old: str, new: str) -> None:
    name = op.f("ck_llm_calls_purpose")
    op.drop_constraint(name, "llm_calls", type_="check")
    op.execute(f"UPDATE llm_calls SET purpose = '{new}' WHERE purpose = '{old}'")
    op.create_check_constraint(name, "llm_calls", f"purpose IN ({OTHERS}, '{new}')")


def upgrade() -> None:
    _rename("tailor_analyze", "analyze")


def downgrade() -> None:
    _rename("analyze", "tailor_analyze")
