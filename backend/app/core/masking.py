"""Removes candidates' personal details from text before it leaves for a tracing service."""

import re
from collections.abc import Iterable

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<![\w.])\+?\d[\d\s().-]{8,}\d")
_LINK = re.compile(r"https?://\S+")
MAX_TRACE_CHARS = 2000


def mask(text: str, names: Iterable[str] = ()) -> str:
    """Emails, phone numbers, links and the given people's names become placeholders."""
    text = _LINK.sub("[link]", _EMAIL.sub("[email]", text))
    text = _PHONE.sub("[phone]", text)
    people = sorted({n.strip() for n in names if n and n.strip()}, key=str.lower)
    numbered = list(enumerate(people, start=1))
    # Whole names first: one person's first name must not split another's full name.
    whole = sorted(((name, n) for n, name in numbered), key=lambda item: -len(item[0]))
    parts = [(part, n) for n, name in numbered for part in name.split() if len(part) > 2]
    for found, number in [*whole, *parts]:
        text = re.sub(
            rf"(?<!\w){re.escape(found)}(?!\w)", f"[person {number}]", text, flags=re.I
        )
    return text[:MAX_TRACE_CHARS]
