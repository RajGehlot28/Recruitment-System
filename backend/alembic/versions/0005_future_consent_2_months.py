"""State the 2 month period in the stored future-opportunity consent wording.

Revision ID: 0005_future_consent_2_months
Revises: 0004_remove_paused_jobs
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_future_consent_2_months"
down_revision: str | None = "0004_remove_paused_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KEY = "consent_future_recruitment_text"
OLD = (
    "I explicitly consent to my profile and resume being retained for "
    "future recruitment opportunities at this organization."
)
NEW = (
    "Optional: I consent to my profile and resume being considered for future job "
    "opportunities at this organization for the next 2 months."
)

settings = sa.table(
    "organization_settings",
    sa.column("organization_id", sa.Uuid()),
    sa.column("templates", sa.JSON()),
)


def _replace(old: str, new: str) -> None:
    """Only the default wording is replaced; custom wording is left alone."""
    bind = op.get_bind()
    rows = bind.execute(sa.select(settings.c.organization_id, settings.c.templates)).all()
    for organization_id, templates in rows:
        if templates and templates.get(KEY) == old:
            bind.execute(
                settings.update()
                .where(settings.c.organization_id == organization_id)
                .values(templates={**templates, KEY: new})
            )


def upgrade() -> None:
    _replace(OLD, NEW)


def downgrade() -> None:
    _replace(NEW, OLD)
