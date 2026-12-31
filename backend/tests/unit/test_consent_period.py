from datetime import UTC, datetime, timedelta

from app.modules.applications.consent import is_consent_active


def test_consent_lasts_two_months() -> None:
    now = datetime.now(UTC)
    assert is_consent_active(True, now - timedelta(days=59), None)
    assert not is_consent_active(True, now - timedelta(days=61), None)
    assert not is_consent_active(False, now, None)
    assert not is_consent_active(True, now, now)
