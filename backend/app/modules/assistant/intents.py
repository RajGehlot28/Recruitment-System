"""Checks on the recruiter's own words before the assistant changes a job's status.

The model proposes actions, but publishing, closing or unpublishing only
happens when the message actually asks for it.
"""

import re

_NEGATION = r"\b(don'?t|do not|not yet|never|without)\b[^.?!,;]{0,30}?"
_PUBLISH = r"\b(publish|approve|go live|post it|reopen)\b"
_DIRECT_PUBLISH = r"\b(approve and publish|(publish|reopen) (it|this|the job|now))\b"
_STATUS_VERBS = {
    "closed": r"\bclose\b",
    "draft": (
        r"\b(unpublish|take (it |this |the job )?(offline|down)|(back|move|revert) to draft)\b"
    ),
}


def _asks(message: str, pattern: str) -> bool:
    text = message.lower().replace("\u2019", "'")
    return bool(re.search(pattern, text)) and not re.search(_NEGATION + pattern, text)


def allows_publish(message: str) -> bool:
    return _asks(message, _PUBLISH)


def demands_publish(message: str) -> bool:
    """An unambiguous instruction, honoured even if the model misses it."""
    return _asks(message, _DIRECT_PUBLISH) and not message.strip().endswith("?")


def allows_status(message: str, status: str) -> bool:
    pattern = _STATUS_VERBS.get(status)
    return pattern is not None and _asks(message, pattern)


def skips_review(message: str) -> bool:
    """Asking to publish unseen. Publishing needs the recruiter to have reviewed the text."""
    return bool(
        re.search(
            r"\b(skip(ping)?|bypass(ing)?|without)\b[^.?!]{0,30}\b(approval|review(ing)?|"
            r"showing|seeing)\b",
            message.lower(),
        )
    )


def says_not_to(message: str) -> bool:
    """ "Do not reject anyone" must never turn into a rejection."""
    return bool(
        re.search(r"\b(don'?t|do not|never|not yet)\b", message.lower().replace("\u2019", "'"))
    )


def asks_to_pause(message: str) -> bool:
    return _asks(message, r"\bpause\b")


_SEND = (
    r"\b(send|e-?mail)\b(?=.*\b(him|her|them|it|e-?mail|mail|invite|invitation|message|offer|"
    r"rejection|candidate|applicant)\b)"
)
_JOB_WRITING = r"\b(create|job description|requirements?|jd)\b"
_FALSE_CLAIM = (
    r"\b(i|we)('ve| have| just| already)*\s+(also\s+)?(successfully\s+)?"
    r"(sent|e-?mailed|scheduled|shortlisted|rejected|hired|invited|notified|contacted|"
    r"updated the (application )?status)\b|"
    r"(?<!\bno )\b(e-?mail|invite|invitation|message)\b[^.]*\b(has been|was) sent\b"
)
# In an answer, "we hired" reports the team's past decision; only "I ..." is a claim.
_ANSWER_CLAIM = _FALSE_CLAIM.replace(r"(i|we)", r"(i)", 1)
# In an answer to a question, "has been rejected" reports a fact rather than claiming an action.
_PASSIVE_CLAIM = r"\b(has|have) been (shortlisted|rejected|hired|notified|scheduled)\b"
_QUESTION = (
    r"\W*(what|who|whom|which|why|how|when|where|is|are|was|were|does|did|has|have|should)\b"
)

CANNOT_SEND = (
    "Nothing was sent, and nothing was changed. To send an email, name the applicant and say "
    "what it should say; I will show it to you to Confirm first."
)
DID_NOT_DO_THAT = (
    "I did not do that. Emails, interviews, offers and status changes happen only after you "
    "ask for them, check what I show you and press Confirm."
)


def asks_to_send(message: str) -> bool:
    text = message.lower()
    if re.search(_JOB_WRITING, text) or (is_draft_request(text) and "send" not in text):
        return False
    # "Any email replies?" asks about mail received.
    if re.search(r"\brepl(y|ies|ied)\b", text) and "send" not in text:
        return False
    return bool(re.search(_SEND, text))


def is_draft_request(message: str) -> bool:
    """Asking for the wording of a message, which sends and changes nothing."""
    return bool(
        re.search(
            r"\b(draft|write|compose|prepare)\b[^.?!]*\b(e-?mails?|mails?|messages?|"
            r"invites?|invitations?|letters?)\b",
            message.lower(),
        )
    )


def is_question(message: str) -> bool:
    """A question is answered and never changes anything."""
    return bool(re.match(_QUESTION, message.lower()))


def _sentences(message: str) -> list[str]:
    return [part for part in re.split(r"(?<=[.?!;])\s+|\n+", message.strip()) if part]


_ANNOUNCEMENT = re.compile(
    r"^\W*(?:(?:sure|okay|ok)\b\W*)?(?:(?:i am|i'm|i will|i'll|let me(?! know))\s+\w+|"
    r"here (?:is|are)\b|"
    r"(?:filtering|searching|ranking|checking|looking|fetching|gathering|retrieving|"
    r"preparing|running|pulling|reviewing|analy[sz]ing)\b)",
    re.IGNORECASE,
)


def only_announces(reply: str) -> bool:
    """A short "Filtering the applicants..." that says work will happen but shows none."""
    text = reply.strip()
    return len(text) < 250 and "\n" not in text and bool(_ANNOUNCEMENT.match(text))


def only_asks(message: str) -> bool:
    """Every sentence is a question, so nothing may change."""
    return all(is_question(part) for part in _sentences(message))


def has_several_parts(message: str) -> bool:
    return len(_sentences(message)) > 1


def asks_about_replies(message: str) -> bool:
    """Whether an applicant wrote back. Only the mailbox knows that."""
    text = message.lower()
    if re.search(r"\b(send|draft|write|create|schedule|book|offer|compose)\b", text):
        return False
    return bool(
        re.search(r"\b(replied|replies|responded|responses?)\b", text)
        or re.search(r"\b(did|has|have|any|check)\b.*\b(reply|respond)\b", text)
    )


def asks_something(message: str) -> bool:
    return "?" in message or any(is_question(part) for part in _sentences(message))


def claims_an_action(reply: str, *, answering: bool = False) -> bool:
    """The chat model cannot send or change applications, so such a claim is never true."""
    text = reply.lower().replace("\u2019", "'")
    pattern = _ANSWER_CLAIM if answering else f"{_FALSE_CLAIM}|{_PASSIVE_CLAIM}"
    return bool(re.search(pattern, text))


def asks_for_link(message: str) -> bool:
    return bool(re.search(r"\b(link|url)\b", message.lower()))


def without_job_link(reply: str, job_url: str) -> str:
    """Drop the lines that only carry the public job link."""
    return "\n".join(line for line in reply.splitlines() if job_url not in line).strip()
