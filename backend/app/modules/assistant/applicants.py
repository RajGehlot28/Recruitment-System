"""Matching the recruiter's words to applicants, and wording the replies about them.
"""

import re
from dataclasses import dataclass

from app.modules.applications.schemas import RecruiterApplicationResponse
from app.modules.applications.status import (
    is_final,
    label,
    next_statuses,
    refusal,
)
from app.modules.matching.schemas import RankingResponse
from app.modules.matching.service import CLOSED_STATUSES

_PLAIN_LIST = (
    r"(please\s+)?((can|could) you\s+)?"
    r"(((show|list|see|view|give|get)(\s+me)?|how (many|much))\s+((all|the|of the)\s+)*"
    r"(applications?|applicants?|candidates?|people applied|people have applied|resumes?|cvs?)"
    r"(\s+(are there|(does|do) (we|this job|this role) have|did we (get|receive)|"
    r"we (got|have|received)|"
    r"(have )?applied))?|who (has )?applied)"
    r"(\s+(for|to)\s+[\w /+-]+?)?\s*[?.!]*$"
)
@dataclass(frozen=True)
class Reply:
    text: str
    pending_status: list[dict[str, str]] | None = None
    download: dict[str, str] | None = None
    blocked: bool = False


def _clean(value: str) -> str:
    """Applicant supplied text must not add formatting to the reply."""
    return re.sub(r"[*`\[\]\r\n#<>]+", " ", value).strip()[:80]


def is_list_request(message: str) -> bool:
    """A plain "show or count the applicants", answered straight from the database.

    Anything more specific goes to the model, which reads the same records.
    """
    return bool(re.match(_PLAIN_LIST, message.strip().lower()))


def _mentioned(phrase: str, text: str) -> bool:
    return bool(phrase) and bool(re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text))


def named_applicants(
    message: str, applicants: list[RecruiterApplicationResponse]
) -> list[RecruiterApplicationResponse]:
    """Everyone the text names: by email, else by full name and any other first names."""
    text = " ".join(message.lower().split())
    by_email = [a for a in applicants if _mentioned(str(a.candidate_email).lower(), text)]
    if by_email:
        return by_email
    names = {a.id: " ".join(a.candidate_name.lower().split()) for a in applicants}
    full = [a for a in applicants if _mentioned(names[a.id], text)]
    # "Ann Lee" must not also count as an applicant called "Ann".
    full = [
        a for a in full
        if not any(names[a.id] != names[o.id] and names[a.id] in names[o.id] for o in full)
    ]
    for applicant in full:
        text = text.replace(names[applicant.id], " ")
    return full + [
        a for a in applicants if a not in full and _mentioned(names[a.id].split()[0], text)
    ]


def match_applicants(
    message: str, applicants: list[RecruiterApplicationResponse]
) -> list[RecruiterApplicationResponse]:
    """Applicants the message refers to, or all of them for a bare "this candidate"."""
    named = named_applicants(message, applicants)
    if named:
        return named
    text = message.lower()
    refers_to_one = re.search(r"\b(this|the) (candidate|applicant)\b|\b(him|her|them)\b", text)
    return list(applicants) if refers_to_one else []


def referred_applicants(
    message: str, applicants: list[RecruiterApplicationResponse], earlier: list[str]
) -> list[RecruiterApplicationResponse]:
    """Who "them", "both" or "her" means: the people last named in the conversation."""
    text = message.lower()
    several = re.search(r"\b(them|both|these|those|their)\b", text)
    one = re.search(r"\b(him|her|his|this (candidate|applicant))\b", text)
    if not (several or one):
        return []
    for content in reversed(earlier):
        named = named_applicants(content, applicants)
        if several and len(named) >= 2:
            return [] if "both" in text and len(named) != 2 else named
        if not several and len(named) == 1:
            return named
    return list(applicants) if len(applicants) == 1 else []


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


def describe_ranking(
    view: RankingResponse,
    applicants: list[RecruiterApplicationResponse],
    count: int | None = None,
) -> str:
    ranked = [c for c in view.candidates if c.state == "assessed"]
    closed = [a for a in applicants if a.status in CLOSED_STATUSES]
    left_out = ""
    if closed:
        reasons = ", ".join(sorted({label(a.status) for a in closed}))
        left_out = f"Not ranked: {len(closed)} closed application(s) ({reasons})."
    if not view.candidates:
        return f"**{view.job_title}** has no open applications to rank. {left_out}".strip()
    emails = {a.id: str(a.candidate_email) for a in applicants}
    names = [c.candidate_name.lower() for c in ranked]
    lines = [f"**{view.job_title}**: applicants ranked against the job requirements.", ""]
    if count and len(ranked) < count:
        lines.insert(1, f"You asked for {count}, but only {len(ranked)} can be ranked.")
    for match in ranked[: count or 5]:
        same_name = names.count(match.candidate_name.lower()) > 1
        email = f" ({emails.get(match.application_id, '')})" if same_name else ""
        lines.append(
            f"{match.rank}. **{_clean(match.candidate_name)}**{email}, {label(match.status)}: "
            f"{match.score}% match, {match.must_met} of {match.must_total} must-haves"
        )
        for result in [r for r in match.results if r.verdict == "met"][:2]:
            lines.append(f"- {_clean(result.text)}: \"{_clean(result.quote)}\"")
        missing = [r.text for r in match.results if r.kind != "nice" and r.verdict != "met"]
        if missing:
            lines.append(f"- Not shown: {_clean(', '.join(missing[:5]))}")
        if match.flags:
            lines.append("- Warning: this resume contains text that tries to instruct the AI.")
    if not ranked:
        lines.append("No applicant could be assessed.")
    skipped = sum(c.state == "no_resume" for c in view.candidates)
    if skipped:
        lines.append(f"\n{skipped} without a readable resume.")
    if view.failed or view.remaining:
        lines.append(f"\n{view.failed + view.remaining} still to assess; ask again to continue.")
    if left_out:
        lines.append(f"\n{left_out}")
    lines.append("\nThis is a guide from resume text only. You make the decision.")
    return "\n".join(lines)


def ambiguous_names(message: str, matches: list[RecruiterApplicationResponse]) -> bool:
    """Two matches the recruiter's words cannot tell apart."""
    text = " ".join(message.lower().split())
    names = [" ".join(a.candidate_name.lower().split()) for a in matches]
    if len(set(names)) < len(names):
        return True
    firsts = [name.split()[0] for name in names]
    return any(firsts.count(n.split()[0]) > 1 and not _mentioned(n, text) for n in names)


def propose_status_change(
    matches: list[RecruiterApplicationResponse], status: str, message: str = ""
) -> Reply:
    """Ask for confirmation of every change; refused ones are explained, not applied."""
    if len(matches) > 1 and ambiguous_names(message, matches):
        names = "\n".join(
            f"- {_clean(a.candidate_name)} ({a.candidate_email}), {label(a.status)}"
            for a in matches[:10]
        )
        return Reply(f"Which applicant do you mean? Repeat with the full name or email.\n\n{names}")

    changes, notes = [], []
    for applicant in matches[:10]:
        name = _clean(applicant.candidate_name)
        if applicant.status == status:
            notes.append(f"{name} is already marked as {label(status)}.")
        elif status not in next_statuses(applicant.status):
            notes.append(f"{name}: {refusal(applicant.status, status)}")
        else:
            changes.append(
                {
                    "application_id": str(applicant.id),
                    "name": name,
                    "from": applicant.status,
                    "to": status,
                }
            )
    if not changes:
        return Reply("\n".join(notes))
    warning = (
        f" {label(status).capitalize()} is final and cannot be undone." if is_final(status) else ""
    )
    lines = [f"- **{c['name']}** from {label(c['from'])} to **{label(status)}**" for c in changes]
    text = f"Make this change?{warning}\n\n" + "\n".join(lines) + "\n\nPress Confirm to apply it."
    if notes:
        text += "\n\n" + "\n".join(notes)
    return Reply(text, pending_status=changes)


def is_confirmation(message: str) -> bool:
    return bool(re.fullmatch(r"\s*(yes,? )?(confirm(ed)?|yes|go ahead)[.! ]*", message.lower()))


def is_cancellation(message: str) -> bool:
    return bool(re.fullmatch(r"\s*(no|cancel|stop|never ?mind)[.! ]*", message.lower()))
