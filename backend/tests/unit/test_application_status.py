from app.modules.applications.status import (
    TRANSITIONS,
    WITHDRAWABLE,
    is_final,
    next_statuses,
)

MAIN_PATH = [
    "submitted",
    "under_review",
    "shortlisted",
    "interview_scheduled",
    "under_evaluation",
    "selected",
    "offered",
    "hired",
]


def test_main_path_is_allowed() -> None:
    for current, new in zip(MAIN_PATH, MAIN_PATH[1:], strict=False):
        assert new in next_statuses(current)


def test_exits() -> None:
    assert {s for s in TRANSITIONS if "revoked" in next_statuses(s)} == {"offered"}
    assert "rejected" not in next_statuses("submitted")
    assert "rejected" not in next_statuses("offered")
    for status in ("hired", "rejected", "revoked", "offer_declined", "withdrawn"):
        assert is_final(status)


def test_every_target_is_known() -> None:
    assert all(new in TRANSITIONS for targets in TRANSITIONS.values() for new in targets)


def test_recruiters_cannot_withdraw() -> None:
    assert not any("withdrawn" in targets for targets in TRANSITIONS.values())
    assert "offered" in WITHDRAWABLE
    assert "hired" not in WITHDRAWABLE
    assert not any("offer_declined" in targets for targets in TRANSITIONS.values())
    assert not any(is_final(status) for status in WITHDRAWABLE)
