"""Audit log: indexes for reading it, and no changing or deleting entries.

Revision ID: 0010_audit_append_only
Revises: 0009_recruitment_operations
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010_audit_append_only"
down_revision: str | None = "0009_recruitment_operations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_audit_org_created", "audit_logs", ["organization_id", "created_at"])
    op.create_index(
        "ix_audit_org_action_created", "audit_logs", ["organization_id", "action", "created_at"]
    )
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        """
        CREATE FUNCTION audit_logs_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'audit_logs is append-only';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER audit_logs_no_change BEFORE UPDATE OR DELETE ON audit_logs "
        "FOR EACH ROW EXECUTE FUNCTION audit_logs_append_only()"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER audit_logs_no_change ON audit_logs")
        op.execute("DROP FUNCTION audit_logs_append_only()")
    op.drop_index("ix_audit_org_action_created", "audit_logs")
    op.drop_index("ix_audit_org_created", "audit_logs")
