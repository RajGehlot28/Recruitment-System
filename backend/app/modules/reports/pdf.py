"""Builds the PDF reports. Everything written into them is treated as plain text."""

import io
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

_STYLES = getSampleStyleSheet()
_VERDICTS = {"met": "Met", "partial": "Partly", "not_found": "Not shown"}
_DISCLAIMER = (
    "Confidential: for hiring use only. Match results are a guide based on resume text "
    "and do not replace a recruiter's judgement."
)


@dataclass
class CandidateSection:
    name: str
    status: str
    details: list[tuple[str, str]] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    cover_note: str | None = None
    score: int | None = None
    must_met: int | None = None
    must_total: int | None = None
    requirements: list[dict] = field(default_factory=list)
    flagged: bool = False
    assessment_note: str = ""


def _text(value: object, style: str = "BodyText") -> Paragraph:
    # The built-in fonts only cover Western European characters.
    safe = str(value).encode("cp1252", "replace").decode("cp1252")
    return Paragraph(escape(safe).replace("\n", "<br/>"), _STYLES[style])


def _table(rows: list[list], widths: list[float], header: bool = True) -> Table:
    table = Table(rows, colWidths=[w * mm for w in widths], repeatRows=1 if header else 0)
    style = [
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]
    if header:
        style.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F1F5F9")))
    table.setStyle(TableStyle(style))
    return table


def _match_summary(section: CandidateSection) -> str:
    if section.score is None:
        return section.assessment_note or "Not assessed"
    return f"{section.score}% match, {section.must_met} of {section.must_total} must-haves met"


def _candidate_story(section: CandidateSection) -> list:
    story: list = [_text(f"{section.name} - {section.status}", "Heading2")]
    if section.details:
        rows = [[_text(k), _text(v)] for k, v in section.details]
        story.append(_table(rows, [40, 134], header=False))
    if section.skills:
        story += [_text("Skills found in the resume", "Heading3"), _text(", ".join(section.skills))]
    story += [_text("Match against job requirements", "Heading3"), _text(_match_summary(section))]
    if section.flagged:
        story.append(
            _text(
                "Warning: this resume contains text that tries to instruct the AI. It was "
                "ignored; check the resume yourself."
            )
        )
    if section.requirements:
        rows = [[_text("Requirement"), _text("Result"), _text("Evidence from the resume")]]
        for item in section.requirements:
            name = item["text"] + (" (nice to have)" if item["kind"] == "nice" else "")
            rows.append(
                [_text(name), _text(_VERDICTS[item["verdict"]]), _text(item["quote"] or "-")]
            )
        story += [Spacer(1, 4), _table(rows, [55, 22, 97])]
    if section.cover_note:
        story += [_text("Cover letter", "Heading3"), _text(section.cover_note)]
    return story


def _build(title: str, story: list) -> bytes:
    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        title=title,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
    )
    document.build(story)
    return buffer.getvalue()


def _heading(title: str, organization: str, job: str, generated: str) -> list:
    return [
        _text(title, "Title"),
        _text(f"{organization} | {job}"),
        _text(generated),
        _text(_DISCLAIMER, "Italic"),
        Spacer(1, 8),
    ]


def candidate_report(
    organization: str, job: str, generated: str, section: CandidateSection
) -> bytes:
    story = _heading("Candidate Report", organization, job, generated)
    return _build(f"Candidate report - {job}", story + _candidate_story(section))


def shortlist_report(
    organization: str, job: str, generated: str, sections: list[CandidateSection]
) -> bytes:
    story = _heading("Shortlist Report", organization, job, generated)
    rows = [[_text("#"), _text("Candidate"), _text("Status"), _text("Match")]]
    for number, section in enumerate(sections, start=1):
        rows.append(
            [
                _text(number),
                _text(section.name),
                _text(section.status),
                _text(_match_summary(section)),
            ]
        )
    story.append(_table(rows, [10, 55, 40, 69]))
    for section in sections:
        story += [Spacer(1, 10), *_candidate_story(section)]
    return _build(f"Shortlist report - {job}", story)


def final_report(
    organization: str,
    job: str,
    generated: str,
    section: CandidateSection,
    rounds: list[tuple[str, str]],
    outcome: list[tuple[str, str]],
) -> bytes:
    story = _heading("Final Hiring Report", organization, job, generated)
    story += _candidate_story(section)
    story.append(_text("Interviews", "Heading3"))
    if rounds:
        story.append(
            _table([[_text(k), _text(v)] for k, v in rounds], [30, 144], header=False)
        )
    else:
        story.append(_text("No interviews recorded."))
    story += [
        _text("Outcome", "Heading3"),
        _table([[_text(k), _text(v)] for k, v in outcome], [30, 144], header=False),
    ]
    return _build(f"Final hiring report - {job}", story)
