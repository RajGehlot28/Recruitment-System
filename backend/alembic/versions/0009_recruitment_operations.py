"""Interviews, offers, interview kits, notes, sheet syncs and message delivery.

Revision ID: 0009_recruitment_operations
Revises: 0008_eval_results
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.db.base import JSONType

revision: str = "0009_recruitment_operations"
down_revision: str | None = "0008_eval_results"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _common() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def _ref(name: str, target: str, ondelete: str, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name, sa.Uuid(), sa.ForeignKey(target, ondelete=ondelete), nullable=nullable
    )


def upgrade() -> None:
    op.add_column(
        "candidates",
        sa.Column("email_opt_out", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    with op.batch_alter_table("communication_drafts") as batch:
        batch.add_column(sa.Column("recipient", sa.String(255)))
        batch.add_column(sa.Column("calendar_invite", sa.Text()))
        batch.add_column(sa.Column("dedupe_key", sa.String(160)))
        batch.add_column(sa.Column("attempts", sa.Integer(), server_default="0", nullable=False))
        batch.add_column(sa.Column("last_error", sa.String(300)))
        batch.add_column(sa.Column("sent_at", sa.DateTime(timezone=True)))
        batch.create_unique_constraint("uq_drafts_org_dedupe", ["organization_id", "dedupe_key"])

    op.create_table(
        "interviews",
        *_common(),
        _ref("application_id", "applications.id", "CASCADE"),
        _ref("interviewer_id", "users.id", "RESTRICT"),
        sa.Column("round_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True)),
        sa.Column("duration_minutes", sa.Integer(), nullable=False),
        sa.Column("offered_slots", JSONType, nullable=False),
        sa.Column("meeting_url", sa.String(500)),
        sa.Column("meeting_id", sa.String(120)),
        sa.Column("calendar_event_id", sa.String(200)),
        sa.Column("feedback_rating", sa.Integer()),
        sa.Column("feedback_recommendation", sa.String(20)),
        sa.Column("feedback_notes", sa.Text()),
        sa.Column("feedback_summary", sa.Text()),
        sa.Column("feedback_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "offers",
        *_common(),
        _ref("application_id", "applications.id", "CASCADE"),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("salary", sa.String(120), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("expires_on", sa.Date(), nullable=False),
        sa.Column("letter", sa.Text(), nullable=False),
        _ref("approved_by", "users.id", "SET NULL", nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("responded_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("organization_id", "application_id", name="uq_offers_org_application"),
    )
    op.create_table(
        "interview_kits",
        *_common(),
        _ref("job_id", "jobs.id", "CASCADE"),
        sa.Column("content", JSONType, nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.UniqueConstraint("organization_id", "job_id", name="uq_kit_org_job"),
    )
    op.create_table(
        "recruiter_notes",
        *_common(),
        sa.Column("text", sa.String(500), nullable=False),
        _ref("created_by", "users.id", "SET NULL", nullable=True),
    )
    op.create_table(
        "sheet_syncs",
        *_common(),
        sa.Column("rows", JSONType, nullable=False),
        sa.Column("changes", JSONType, nullable=False),
    )
    for table, column in (
        ("interviews", "organization_id"),
        ("interviews", "application_id"),
        ("interviews", "interviewer_id"),
        ("offers", "organization_id"),
        ("offers", "application_id"),
        ("interview_kits", "organization_id"),
        ("interview_kits", "job_id"),
        ("recruiter_notes", "organization_id"),
        ("sheet_syncs", "organization_id"),
    ):
        op.create_index(f"ix_{table}_{column}", table, [column])


def downgrade() -> None:
    for table in ("sheet_syncs", "recruiter_notes", "interview_kits", "offers", "interviews"):
        op.drop_table(table)
    with op.batch_alter_table("communication_drafts") as batch:
        batch.drop_constraint("uq_drafts_org_dedupe", type_="unique")
        for column in (
            "sent_at",
            "last_error",
            "attempts",
            "dedupe_key",
            "calendar_invite",
            "recipient",
        ):
            batch.drop_column(column)
    op.drop_column("candidates", "email_opt_out")
