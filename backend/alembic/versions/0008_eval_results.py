"""Golden-set evaluation results.

Revision ID: 0008_eval_results
Revises: 0007_drafts_and_eval_runs
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0008_eval_results"
down_revision: str | None = "0007_drafts_and_eval_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "eval_results",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("run_id", sa.String(40), nullable=False),
        sa.Column("item_id", sa.String(20), nullable=False),
        sa.Column(
            "record", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False
        ),
        sa.UniqueConstraint("organization_id", "run_id", "item_id", name="uq_eval_results_item"),
    )
    op.create_index("ix_eval_results_organization_id", "eval_results", ["organization_id"])


def downgrade() -> None:
    op.drop_table("eval_results")
