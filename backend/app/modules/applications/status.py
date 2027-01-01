"""The application hiring flow: which status may follow which.

submitted -> under_review -> shortlisted -> interview_scheduled -> under_evaluation
-> selected -> offered -> hired

TRANSITIONS are the recruiter's moves. Only the candidate can withdraw (any time
before being hired) or decline an offer. Statuses with no next step are final.
"""

TRANSITIONS: dict[str, tuple[str, ...]] = {
    "submitted": ("under_review",),
    "under_review": ("shortlisted", "rejected"),
    "shortlisted": ("interview_scheduled", "rejected"),
    "interview_scheduled": ("under_evaluation", "rejected"),
    # Evaluation can lead to another interview round.
    "under_evaluation": ("selected", "interview_scheduled", "rejected"),
    "selected": ("offered", "rejected"),
    "offered": ("hired", "revoked"),
    "hired": (),
    "rejected": (),
    "revoked": (),
    "offer_declined": (),
    "withdrawn": (),
}

WITHDRAWABLE = frozenset(
    {
        "submitted",
        "under_review",
        "shortlisted",
        "interview_scheduled",
        "under_evaluation",
        "selected",
        "offered",
    }
)

SHORTLIST_STATUSES = (
    "shortlisted",
    "interview_scheduled",
    "under_evaluation",
    "selected",
    "offered",
    "hired",
)


def label(status: str) -> str:
    return status.replace("_", " ")


def next_statuses(status: str) -> tuple[str, ...]:
    return TRANSITIONS.get(status, ())


def is_final(status: str) -> bool:
    return not next_statuses(status)


def refusal(current: str, new: str) -> str:
    """Why a recruiter cannot change `current` to `new`."""
    if is_final(current):
        return f"This application is {label(current)}, which is final and cannot be changed."
    if new == "withdrawn":
        return "Only the candidate can withdraw an application."
    if new == "offer_declined":
        return "Only the candidate can decline an offer."
    allowed = ", ".join(label(s) for s in next_statuses(current))
    return (
        f"An application that is {label(current)} cannot move to {label(new)}. "
        f"Next steps: {allowed}."
    )
