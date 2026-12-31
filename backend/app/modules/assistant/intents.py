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


def asks_to_pause(message: str) -> bool:
    return _asks(message, r"\bpause\b")
