"""Jobs can no longer be paused; paused jobs become closed and can be reopened.

Revision ID: 0004_remove_paused_jobs
Revises: 0003_rename_campaigns_to_jobs
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004_remove_paused_jobs"
down_revision: str | None = "0003_rename_campaigns_to_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("UPDATE jobs SET status = 'closed' WHERE status = 'paused'")


def downgrade() -> None:
    # Which closed jobs had been paused is not recorded.
    pass
