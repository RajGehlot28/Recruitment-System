"""Applicant questions and status changes asked in the chat.

These are answered from the database rather than by the model, so counts and names
are always real, no applicant data is sent to the AI provider, and text inside a
resume cannot trigger an action.
"""

import re
from dataclasses import dataclass

from app.modules.applications.schemas import RecruiterApplicationResponse
from app.modules.applications.status import is_final, label, next_statuses, refusal

_ASK = (
    r"\b(how (many|much)|show|list|see|view|who|which|any|get|give|find|check|count|"
    r"number of|pick|rank|compare|what about)\b"
)
_SUBJECT = r"\b(applications?|applicants?|candidates?|resumes?|cvs?|applied)\b"
_NOT_ABOUT_APPLICANTS = r"\b(create|draft|job description|requirements?|should|must|need to)\b"
_RANKING = r"\b(best|top|strongest|rank|compare|suitable|most qualified)\b"
_NEGATED = r"\b(don'?t|do not|not|never|should i|can i|could i|why)\b"

_STATUS_WORDS = {
    "under review": "under_review",
    "review": "under_review",
    "under evaluation": "under_evaluation",
    "evaluation": "under_evaluation",
    "selected": "selected",
    "offer declined": "offer_declined",
    "revoked": "revoked",
    "withdrawn": "withdrawn",
    "shortlisted": "shortlisted",
    "shortlist": "shortlisted",
    "interview scheduled": "interview_scheduled",
    "interview": "interview_scheduled",
    "offered": "offered",
    "offer": "offered",
    "hired": "hired",
    "rejected": "rejected",
    "submitted": "submitted",
}
_DIRECT_VERBS = {
    "shortlist": "shortlisted",
    "reject": "rejected",
    "hire": "hired",
    "select": "selected",
    "revoke": "revoked",
    "withdraw": "withdrawn",
}
_MOVE = (
    r"\b(move|change|set|mark|update|put)\b.*?\b(to|as|in|into)\s+("
    + "|".join(sorted(_STATUS_WORDS, key=len, reverse=True))
    + r")\b"
)


@dataclass(frozen=True)
class Reply:
    text: str
    pending_status: dict[str, str] | None = None


def _clean(value: str) -> str:
    """Applicant supplied text must not add formatting to the reply."""
    return re.sub(r"[*`\[\]\r\n#<>]+", " ", value).strip()[:80]


def is_report_request(message: str) -> bool:
    text = message.lower()
    return bool(
        re.search(r"\breport\b", text)
        and re.search(r"\b(generate|make|create|give|get|show|prepare|final|download)\b", text)
    )


def is_ranking_request(message: str) -> bool:
    text = message.lower()
    return bool(
        re.search(_RANKING, text) and re.search(_SUBJECT, text) and re.search(_ASK, text)
    )


def is_applicant_question(message: str) -> bool:
    text = message.lower()
    return bool(
        re.search(_ASK, text)
        and re.search(_SUBJECT, text)
        and not re.search(_NOT_ABOUT_APPLICANTS, text)
    )


def requested_status(message: str) -> str | None:
    text = message.lower().replace("\u2019", "'").strip()
    if text.endswith("?") or re.search(_NEGATED, text):
        return None
    moved = re.search(_MOVE, text)
    if moved:
        return _STATUS_WORDS[moved.group(3)]
    for verb, status in _DIRECT_VERBS.items():
        if re.search(rf"\b{verb}\b", text):
            return status
    return None


def match_applicants(
    message: str, applicants: list[RecruiterApplicationResponse]
) -> list[RecruiterApplicationResponse]:
    """Applicants the message refers to: full name first, then first name."""
    text = " ".join(message.lower().split())

    def mentioned(phrase: str) -> bool:
        return bool(phrase) and bool(re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text))

    by_email = [a for a in applicants if mentioned(str(a.candidate_email).lower())]
    if by_email:
        return by_email
    full = [a for a in applicants if mentioned(" ".join(a.candidate_name.lower().split()))]
    if full:
        longest = max(len(a.candidate_name) for a in full)
        return [a for a in full if len(a.candidate_name) == longest]
    first = [a for a in applicants if mentioned(a.candidate_name.lower().split()[0])]
    if first:
        return first
    refers_to_one = re.search(r"\b(this|the) (candidate|applicant)\b|\b(him|her|them)\b", text)
    return list(applicants) if refers_to_one else []


def describe_applicants(job_title: str, applicants: list[RecruiterApplicationResponse]) -> str:
    total = len(applicants)
    if not total:
        return f"**{job_title}** has no applications yet."
    lines = [f"**{job_title}** has **{total} application{'' if total == 1 else 's'}**:", ""]
    for index, applicant in enumerate(applicants[:20], start=1):
        profile = applicant.parsed_profile or {}
        parts = [f"**{_clean(applicant.candidate_name)}**", label(applicant.status)]
        years = profile.get("years_of_experience")
        if years is not None:
            parts.append(f"{years:g} years")
        skills = [_clean(str(s)) for s in (profile.get("skills") or [])[:5]]
        if skills:
            parts.append(", ".join(skills))
        lines.append(f"{index}. {' | '.join(parts)}")
    if total > 20:
        lines.append(f"...and {total - 20} more on the HR jobs page.")
    lines.extend(["", "To change a status, say for example *shortlist* followed by the name."])
    return "\n".join(lines)


def propose_status_change(
    matches: list[RecruiterApplicationResponse], status: str
) -> Reply:
    if len(matches) > 1:
        names = "\n".join(
            f"- {_clean(a.candidate_name)} ({a.candidate_email}), {label(a.status)}"
            for a in matches[:10]
        )
        return Reply(f"Which applicant do you mean? Repeat with the full name or email.\n\n{names}")

    applicant = matches[0]
    name = _clean(applicant.candidate_name)
    if applicant.status == status:
        return Reply(f"{name} is already marked as {label(status)}.")
    if status not in next_statuses(applicant.status):
        return Reply(f"{name}: {refusal(applicant.status, status)}")
    warning = (
        f" {label(status).capitalize()} is final and cannot be undone." if is_final(status) else ""
    )
    return Reply(
        f"Change **{name}** from {label(applicant.status)} to **{label(status)}**?{warning}\n\n"
        "Press Confirm to apply it.",
        pending_status={
            "application_id": str(applicant.id),
            "name": name,
            "from": applicant.status,
            "to": status,
        },
    )


def is_confirmation(message: str) -> bool:
    return bool(re.fullmatch(r"\s*(yes,? )?(confirm(ed)?|yes|go ahead)[.! ]*", message.lower()))


def is_cancellation(message: str) -> bool:
    return bool(re.fullmatch(r"\s*(no|cancel|stop|never ?mind)[.! ]*", message.lower()))
