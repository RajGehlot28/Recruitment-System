"""Requirement-wise match assessments.

Revision ID: 0006_match_assessments
Revises: 0005_future_consent_2_months
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006_match_assessments"
down_revision: str | None = "0005_future_consent_2_months"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "match_assessments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "application_id",
            sa.Uuid(),
            sa.ForeignKey("applications.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("results", JSON_TYPE, nullable=False),
        sa.Column("flags", JSON_TYPE, nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("prompt_version", sa.String(40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "organization_id", "application_id", name="uq_match_org_application"
        ),
    )
    op.create_index(
        "ix_match_assessments_organization_id", "match_assessments", ["organization_id"]
    )
    op.create_index(
        "ix_match_assessments_application_id", "match_assessments", ["application_id"]
    )


def downgrade() -> None:
    op.drop_table("match_assessments")
