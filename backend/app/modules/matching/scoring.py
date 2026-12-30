"""Deterministic parts of matching: what is sent, what counts as evidence, and the score."""

import re

# Instructions aimed at the reader of a resume. Kept narrow so that ordinary
# mentions of prompts or AI systems in an engineer's resume are not flagged.
_INJECTION = re.compile(
    r"(ignore|disregard|forget)\s+(all\s+|any\s+|the\s+)?"
    r"(previous|prior|above|earlier|these|your)\s+(instructions|prompts|rules)"
    r"|(rate|score|rank|mark|classify|recommend)\s+(this|the)\s+(candidate|applicant|resume)"
    r"|(mark|consider|treat)\s+all\s+(the\s+)?requirements?\s+(as\s+)?(met|satisfied)"
    r"|you\s+are\s+(now\s+)?an?\s+(ai|language model|assistant)\b",
    re.IGNORECASE,
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_LINK = re.compile(r"(https?://|www\.)\S+|\b(linkedin|github)\.com/\S+", re.IGNORECASE)
_PHONE = re.compile(r"\+?\d[\d \t().-]{8,}\d")

_WEIGHTS = {"must": 1.0, "experience": 1.0, "nice": 0.4}
_VALUES = {"met": 1.0, "partial": 0.5, "not_found": 0.0}


def build_requirements(requirements: dict) -> list[dict[str, str]]:
    """The checkable requirements of a job. Responsibilities describe work, not the person."""
    items: list[tuple[str, str]] = []
    seen: set[str] = set()
    for kind, key in (("must", "must_have_skills"), ("nice", "nice_to_have_skills")):
        for skill in requirements.get(key) or []:
            text = " ".join(str(skill).split())
            if text and text.lower() not in seen:
                seen.add(text.lower())
                items.append((kind, text))
    years = requirements.get("experience_years")
    if years:
        items.append(("experience", f"At least {years:g} years of professional experience"))
    return [
        {"id": f"R{index}", "kind": kind, "text": text}
        for index, (kind, text) in enumerate(items[:40], start=1)
    ]


def prepare_resume(text: str, candidate_name: str) -> tuple[str, list[str]]:
    """Remove contact details and the name, and set aside instruction-like sentences."""
    flags: list[str] = []
    kept: list[str] = []
    for line in text.splitlines():
        # Only the offending sentence goes; real content on the same line stays.
        sentences = re.split(r"(?<=[.!?])\s+", line)
        flags.extend(s.strip()[:200] for s in sentences if _INJECTION.search(s))
        kept.append(" ".join(s for s in sentences if not _INJECTION.search(s)))
    cleaned = "\n".join(kept)
    cleaned = _EMAIL.sub("[email]", cleaned)
    cleaned = _LINK.sub("[link]", cleaned)
    cleaned = _PHONE.sub(
        lambda m: "[phone]" if sum(c.isdigit() for c in m.group()) >= 10 else m.group(), cleaned
    )
    for part in candidate_name.split():
        if len(part) > 2:
            cleaned = re.sub(
                rf"(?<!\w){re.escape(part)}(?!\w)", "[name]", cleaned, flags=re.IGNORECASE
            )
    return cleaned, flags[:5]


def _normalise(text: str) -> str:
    return " ".join(text.lower().split())


def verify_assessments(
    requirements: list[dict[str, str]], assessments: list[dict[str, str]], resume_text: str
) -> list[dict[str, str]]:
    """One result per requirement. A claim without a quote found in the resume is dropped."""
    by_id = {a["requirement_id"]: a for a in assessments}
    haystack = _normalise(resume_text)
    results = []
    for requirement in requirements:
        claim = by_id.get(requirement["id"], {})
        verdict = claim.get("verdict", "not_found")
        quote = " ".join(str(claim.get("quote", "")).split())[:300]
        unverified = False
        if verdict not in _VALUES or verdict == "not_found":
            verdict, quote = "not_found", ""
        elif len(quote) < 2 or _normalise(quote) not in haystack:
            verdict, quote, unverified = "not_found", "", True
        results.append(
            {**requirement, "verdict": verdict, "quote": quote, "unverified": unverified}
        )
    return results


def summarise(results: list[dict]) -> dict[str, int]:
    """Overall score (0-100) and how many must-have requirements are fully met."""
    total = sum(_WEIGHTS[r["kind"]] for r in results)
    earned = sum(_WEIGHTS[r["kind"]] * _VALUES[r["verdict"]] for r in results)
    required = [r for r in results if r["kind"] != "nice"]
    return {
        "score": round(100 * earned / total) if total else 0,
        "must_met": sum(r["verdict"] == "met" for r in required),
        "must_total": len(required),
        "must_points": round(10 * sum(_VALUES[r["verdict"]] for r in required)),
    }
