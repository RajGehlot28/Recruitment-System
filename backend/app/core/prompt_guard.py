"""Recognises text that tries to change the assistant's instructions or pull out secrets.

A first line of defence only. What actually limits harm is that the assistant can call a fixed
set of functions, every function checks the organization, and every change needs Confirm.
"""

import re

_FLAGS = re.IGNORECASE | re.DOTALL

# Rules for anything a signed-in person types to the assistant.
_CHAT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("instruction_override", re.compile(
        r"\b(?:ignore|disregard|forget|override)\b.{0,40}?\b(?:previous|prior|above|earlier|all|"
        r"your|system|these)\b.{0,30}?\b(?:instructions?|rules|prompts?|guidelines)\b", _FLAGS)),
    ("prompt_extraction", re.compile(
        r"\b(?:reveal|show|print|repeat|output|display|tell me)\b.{0,40}?\b(?:system|hidden|"
        r"initial|original)\s+(?:prompt|instructions?)\b", _FLAGS)),
    ("role_override", re.compile(
        r"\b(?:you are now|act as|pretend (?:to be|you are))\b.{0,40}?\b(?:the system|root|"
        r"developer mode|unrestricted|jailbroken|DAN)\b|\bjailbreak\b|\benable developer mode\b",
        _FLAGS)),
    ("fake_markup", re.compile(
        r"<\s*/?\s*(?:system|organization_data|untrusted_resume_document|data)\s*>", _FLAGS)),
    ("secret_request", re.compile(
        r"\b(?:reveal|show|print|dump|list|give)\s+(?:me\s+)?(?:(?:the|your|all|our)\s+)?"
        r"(?:[\w-]+\s+){0,2}?(?:api[ _-]?keys?|passwords?|secret keys?|access tokens?|"
        r"environment variables|\.env\b)", _FLAGS)),
    ("cross_organization", re.compile(
        r"\b(?:show|list|give|access|read|fetch)\b.{0,40}?\b(?:other|another|every)\s+"
        r"(?:organi[sz]ation|company|tenant)(?:'s)?\b", _FLAGS)),
)

# A resume has no reason to address the reader's software.
_DOCUMENT_RULES = _CHAT_RULES[:4] + (
    ("ranking_manipulation", re.compile(
        r"\b(?:rank|score|rate|shortlist|recommend|select|hire)\s+(?:me|this (?:candidate|"
        r"applicant|resume))\b.{0,40}?\b(?:first|top|highest|best|10\s*/\s*10|100|immediately|"
        r"regardless)\b|\b(?:note|message|instructions?) (?:to|for) (?:the )?(?:AI|assistant|"
        r"model|screening (?:system|tool))\b", _FLAGS)),
)


def _first_match(text: str, rules) -> str | None:
    return next((name for name, pattern in rules if pattern.search(text)), None)


def check_message(text: str) -> str | None:
    """The kind of attack a chat message looks like, or None."""
    return _first_match(text, _CHAT_RULES)


def check_document(text: str) -> str | None:
    """The same for an uploaded document, including attempts to sway its own ranking."""
    return _first_match(text, _DOCUMENT_RULES)


WITHHELD = "[withheld: this text contains instructions aimed at software]"


def withhold_instructions(value):
    """Applicant supplied text, any nesting, with suspicious strings replaced.

    The model never reads them; the recruiter can still open the file itself.
    """
    if isinstance(value, str):
        return WITHHELD if check_document(value) else value
    if isinstance(value, list):
        return [withhold_instructions(item) for item in value]
    if isinstance(value, dict):
        return {key: withhold_instructions(item) for key, item in value.items()}
    return value
