"""How long a candidate's consent to future opportunities lasts."""

from datetime import UTC, datetime, timedelta

FUTURE_CONSENT_DAYS = 60  # the "next 2 months" stated in the consent wording
FUTURE_CONSENT_TEXT = (
    "Optional: I consent to my profile and resume being considered for future job "
    "opportunities at this organization for the next 2 months."
)


def is_consent_active(granted: bool, captured_at: datetime, withdrawn_at: datetime | None) -> bool:
    if not granted or withdrawn_at is not None:
        return False
    if captured_at.tzinfo is None:  # SQLite drops the zone
        captured_at = captured_at.replace(tzinfo=UTC)
    return datetime.now(UTC) < captured_at + timedelta(days=FUTURE_CONSENT_DAYS)
