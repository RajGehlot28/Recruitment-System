"""Rename campaigns to jobs and add applicant_snapshot to applications

Revision ID: 0003_rename_campaigns_to_jobs
Revises: 0002_drop_requirement_versions
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003_rename_campaigns_to_jobs"
down_revision: str | None = "0002_drop_requirement_versions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.rename_table("campaigns", "jobs")
    op.alter_column("job_descriptions", "campaign_id", new_column_name="job_id")
    op.alter_column("assistant_conversations", "campaign_id", new_column_name="job_id")
    op.alter_column("applications", "campaign_id", new_column_name="job_id")
    op.add_column(
        "applications",
        sa.Column("applicant_snapshot", sa.JSON(), nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("applications", "applicant_snapshot")
    op.alter_column("applications", "job_id", new_column_name="campaign_id")
    op.alter_column("assistant_conversations", "job_id", new_column_name="campaign_id")
    op.alter_column("job_descriptions", "job_id", new_column_name="campaign_id")
    op.rename_table("jobs", "campaigns")
