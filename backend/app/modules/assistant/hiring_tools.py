"""Chatbot functions for interviews, messages, offers, search and figures.

Anything that changes records or sends a message only *proposes* it here. It happens when
the recruiter confirms (see actions.py).
"""

import re
from datetime import date, datetime, timedelta

from sqlalchemy import select

from app.core.agent_client import AgentError
from app.core.clock import aware, local_today, show, zone
from app.core.providers import build_cache_provider
from app.db.models import Candidate, Document, Interview
from app.db.repository import TenantScopedRepository
from app.modules.analytics.service import hiring_analytics
from app.modules.applications.status import is_final, label
from app.modules.assistant.applicants import Reply, named_applicants
from app.modules.audit.service import AuditService
from app.modules.hiring.service import HiringService
from app.modules.integrations.email import build_email_sender
from app.modules.integrations.google_auth import IntegrationError
from app.modules.integrations.inbox import build_inbox
from app.modules.integrations.sheets import build_sheet
from app.modules.interviews.service import (
    ALLOWED_APPLICATION_STATUSES,
    OPEN,
    InterviewService,
)
from app.modules.messaging.service import MessageService
from app.modules.offers.service import OfferService
from app.modules.search.service import ResumeSearchService
from app.modules.sheets.service import SheetService

_TIME_WORDS = re.compile(
    r"\d|\b(today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|noon)\b",
    re.IGNORECASE,
)
REPLY_DAYS = 60
MAX_MAILBOXES = 20
_BLANK = re.compile(r"\[[^\]]{2,30}\]")


def _said(ctx) -> str:
    """The recruiter's latest words, where a time or amount must have been stated."""
    return " ".join([*ctx.said_before[-2:], ctx.message])


def _times(ctx, values: list[str]) -> list[datetime]:
    if not _TIME_WORDS.search(_said(ctx)):
        return []  # never book a time the recruiter did not give
    times = []
    for value in values:
        try:
            times.append(aware(datetime.fromisoformat(value.strip())))
        except ValueError:
            continue
    return times


def _day(value: str | None) -> date | None:
    try:
        return date.fromisoformat((value or "").strip()[:10])
    except ValueError:
        return None


def _one(matches: list, what: str) -> tuple[object | None, Reply | None]:
    if len(matches) == 1:
        return matches[0], None
    if not matches:
        return None, Reply(f"Which applicant is the {what} for? Name them and ask again.")
    names = ", ".join(a.candidate_name for a in matches)
    return None, Reply(f"One at a time, please: which of {names} is the {what} for?")


def _confirm(text: str, action: dict) -> Reply:
    return Reply(f"{text}\n\nPress Confirm to apply it.", pending_status=[action])


def _interviews(ctx) -> InterviewService:
    return InterviewService(ctx.session, ctx.actor.tenant_scope, ctx.settings, ctx.actor)


async def _open_interview(ctx, application_id) -> Interview | None:
    repo = TenantScopedRepository(ctx.session, ctx.actor.tenant_scope, Interview)
    return (
        await ctx.session.execute(
            repo.scoped_select().where(
                Interview.application_id == application_id, Interview.status.in_(OPEN)
            )
        )
    ).scalars().first()


async def schedule_interview(ctx, job, call: dict, matches: list) -> Reply:
    person, problem = _one(matches, "interview")
    if problem:
        return problem
    service = _interviews(ctx)
    interviewers = await service.interviewers()
    if not interviewers:
        return Reply("There is no active interviewer. Ask the admin to create one.")
    existing = await _open_interview(ctx, person.id)
    wanted = str(call.get("interviewer") or "").strip().lower()
    chosen = [u for u in interviewers if wanted and wanted in u.full_name.lower()]
    # Only an unnamed interviewer is filled in. A name that matches nobody is never replaced.
    if not wanted and existing:
        chosen = [u for u in interviewers if u.id == existing.interviewer_id]
    elif not wanted and len(interviewers) == 1:
        chosen = interviewers
    if len(chosen) != 1:
        names = ", ".join(u.full_name for u in interviewers)
        missing = f"There is no active interviewer called {call['interviewer']}. " if (
            wanted and not chosen
        ) else ""
        return Reply(f"{missing}Who should interview? Active interviewers: {names}.")
    times = _times(ctx, call.get("start_times") or [])
    chosen_in = None
    if not times:
        times, chosen_in, question = await _chosen_time(ctx, person)
        if question:
            return question
    booked = existing is not None and existing.status == "scheduled"
    minutes = call.get("duration_minutes") or (existing.duration_minutes if existing else 45)
    # Several times, or the word "offer", leaves the choice to the candidate.
    offering = len(times) > 1 or bool(re.search(r"\boffer\b", ctx.message, re.I))
    if booked and len(times) > 1:
        return Reply(
            f"**{person.candidate_name}** already has an interview booked for "
            f"{show(existing.scheduled_at)}. Give one new time to move it, or cancel it first."
        )
    if existing and chosen[0].id != existing.interviewer_id:
        return Reply("To change the interviewer, cancel this interview and schedule a new one.")
    if not existing and is_final(person.status):
        return Reply(
            f"**{person.candidate_name}** is {label(person.status)}, which is final, so no "
            "interview can be arranged."
        )
    if not existing and person.status not in ALLOWED_APPLICATION_STATUSES:
        return Reply(
            f"An interview needs a shortlisted applicant; **{person.candidate_name}** is "
            f"{label(person.status)}. Shortlist them first, then ask again."
        )
    action = {
        "type": "interview",
        "name": person.candidate_name,
        "application_id": str(person.id),
        "interviewer_id": str(chosen[0].id),
        "times": [t.isoformat() for t in times],
        "minutes": minutes,
        "meeting_url": call.get("meeting_url") or None,
        "interview_id": str(existing.id) if existing else None,
        "offer": offering and not booked,
        "first": existing is None or not booked,
    }
    if existing and (booked or not offering):
        verb = "Reschedule" if booked else "Book"
        said = f"Their reply:\n{_quoted(chosen_in)}\n\n" if chosen_in else ""
        return _confirm(
            f"{said}{verb} **{person.candidate_name}**'s interview for {show(times[0])}? "
            "Both will be emailed.",
            action,
        )
    if offering:
        listed = "\n".join(f"- {show(t)}" for t in times)
        return _confirm(
            f"Offer **{person.candidate_name}** these times with "
            f"{chosen[0].full_name}?\n\n{listed}\n\nThey will be emailed to reply with one; then "
            "tell me which time to book.",
            action,
        )
    return _confirm(
        f"Schedule **{person.candidate_name}** with {chosen[0].full_name} on {show(times[0])} "
        f"for {minutes} minutes? Both will be emailed.",
        action,
    )


async def _chosen_time(ctx, person) -> tuple[list[datetime], str | None, Reply | None]:
    """The offered time the candidate's latest reply names, for the recruiter to confirm."""
    existing = await _open_interview(ctx, person.id)
    name = person.candidate_name
    if existing is None or existing.status != "proposed":
        return [], None, Reply(
            f"When should **{name}**'s interview be? Give a date and time, or several times "
            "for them to choose from."
        )
    offered = [aware(datetime.fromisoformat(slot)) for slot in existing.offered_slots or []]
    try:
        found = await _replies(ctx, [person])
    except IntegrationError as exc:
        return [], None, Reply(str(exc))
    text = found[0][1].text if found else ""
    named = slots_named(text, offered)
    if len(named) == 1:
        return named, text, None
    listed = "\n".join(f"- {show(slot)}" for slot in offered)
    said = f"Their reply:\n{_quoted(text)}\n\n" if text else "I found no reply from them. "
    return [], None, Reply(f"{said}Which time should I book for **{name}**?\n\n{listed}")


def slots_named(text: str, slots: list[datetime]) -> list[datetime]:
    """The slots whose day or clock time the text mentions."""
    words = text.lower()
    named = []
    for slot in slots:
        local = slot.astimezone(zone())
        day, month = local.day, f"{local:%b}".lower()
        hour = local.hour % 12 or 12
        minutes = f"[:.]{local.minute:02d}" if local.minute else "(?:[:.]00)?"
        patterns = [
            rf"\b0?{day}(?:st|nd|rd|th)?\s+(?:of\s+)?{month}",
            rf"\b{month}[a-z]*\s+0?{day}\b",
            rf"\b{local:%A}\b".lower(),
            rf"\b0?{hour}{minutes}\s*{local:%p}".lower(),
            rf"\b{local.hour:02d}:{local.minute:02d}\b(?!\s*[ap]m)",
        ]
        if any(re.search(pattern, words) for pattern in patterns):
            named.append(slot)
    return named


def _quoted(text: str) -> str:
    return "\n".join(f"> {line}" for line in text[:500].splitlines() if line.strip())


async def cancel_interview(ctx, job, call: dict, matches: list) -> Reply:
    person, problem = _one(matches, "cancellation")
    if problem:
        return problem
    existing = await _open_interview(ctx, person.id)
    if existing is None:
        return Reply(f"**{person.candidate_name}** has no open interview.")
    return _confirm(
        f"Cancel **{person.candidate_name}**'s interview? Both will be told.",
        {
            "type": "cancel_interview",
            "name": person.candidate_name,
            "interview_id": str(existing.id),
        },
    )


async def send_email(ctx, job, call: dict, matches: list) -> Reply:
    subject = str(call.get("subject") or "").strip()
    body = str(call.get("body") or "").strip()
    asked = ctx.message.lower()
    if re.search(r"\b(offer|schedule|book)\b.*\b(interview|times)\b", asked) and not re.search(
        r"\b(send|e-?mail|mail)\b", asked
    ):
        # A plain email would not create the interview or reserve the times.
        return Reply(
            "I did not prepare an email. To offer interview times, say for example: offer "
            "NAME an interview on 4 January at 11am or 5 January at 3pm."
        )
    # Labels meant for drafts, and machine-written times, never reach a candidate.
    body = re.sub(r"(?im)^\s*(draft, not sent|subject:.*)\s*$\n?", "", body).strip()
    body = re.sub(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}",
        lambda found: show(aware(datetime.fromisoformat(found.group()))),
        body,
    )
    if not matches:
        return Reply("Who should get the email? Name the applicants.")
    if len(subject) < 3 or len(body) < 10:
        return Reply("What should the email say?")
    if _BLANK.search(body) or _BLANK.search(subject):
        return Reply("The email still has blanks. Give me the missing details first.")
    service = MessageService(
        ctx.session, ctx.actor.tenant_scope, build_email_sender(ctx.settings), ctx.actor
    )
    shown, actions = [], []
    for person in matches[:10]:
        first = person.candidate_name.split()[0]
        message = await service.compose(
            application_id=person.id,
            kind="update",
            subject=subject.replace("{name}", first),
            body=body.replace("{name}", first),
            model="assistant",
        )
        shown.append(
            f"To **{person.candidate_name}** ({await service.address_of(message)})\n"
            f"Subject: {message.subject}\n\n{message.body}"
        )
        actions.append(
            {"type": "email", "name": person.candidate_name, "message_id": str(message.id)}
        )
    return Reply(
        "Not sent yet. Please check:\n\n" + "\n\n---\n\n".join(shown)
        + "\n\nPress Confirm to send.",
        pending_status=actions,
    )


async def prepare_offer(ctx, job, call: dict, matches: list) -> Reply:
    person, problem = _one(matches, "offer")
    if problem:
        return problem
    salary = str(call.get("salary") or "").strip()
    start = _day(call.get("start_date"))
    stated = _said(ctx).replace(",", "")
    if not salary or not all(n in stated for n in re.findall(r"\d+", salary.replace(",", ""))):
        return Reply("What salary should the offer state?")
    if start is None or not _TIME_WORDS.search(stated):
        return Reply("What is the start date?")
    service = OfferService(ctx.session, ctx.actor.tenant_scope, ctx.settings, ctx.actor)
    try:
        offer = await service.prepare(
            application_id=person.id,
            salary=salary,
            start_date=start,
            expires_on=_day(call.get("expires_on")),
        )
    except (LookupError, ValueError) as exc:
        return Reply(str(exc))
    return Reply(
        f"Offer for **{person.candidate_name}**, not sent yet:\n\n{offer.letter}\n\n"
        "Press Confirm to approve and send it.",
        pending_status=[
            {"type": "offer", "name": person.candidate_name, "offer_id": str(offer.id)}
        ],
    )


async def get_final_report(ctx, job, call: dict, matches: list) -> Reply:
    person, problem = _one(matches, "report")
    if problem:
        return problem
    return Reply(
        f"The final hiring report for **{person.candidate_name}** is ready.",
        download={
            "path": f"/api/v1/applications/{person.id}/final-report",
            "label": "Download final report",
        },
    )


async def filter_applicants(ctx, job, call: dict) -> Reply:
    """Exact filtering, so nobody is added or missed."""
    jobs = [job] if job is not None else ctx.jobs
    people = [(j, a) for j in jobs for a in await ctx.applicants(j)]
    ids = [a.resume_document_id for _, a in people if a.resume_document_id]
    texts = dict(
        (
            await ctx.session.execute(
                select(Document.id, Document.extracted_text).where(
                    Document.organization_id == ctx.actor.organization_id, Document.id.in_(ids)
                )
            )
        ).all()
    )

    def has(applicant, skill: str) -> bool:
        profile = applicant.parsed_profile or {}
        haystack = " ".join(str(s) for s in profile.get("skills") or [])
        haystack += " " + (texts.get(applicant.resume_document_id) or "")
        return bool(
            re.search(rf"(?<![\w+#]){re.escape(skill)}(?![\w+#])", haystack, re.IGNORECASE)
        )

    criteria: list[str] = []
    low, above, high = (call.get(k) for k in ("min_years", "more_than_years", "max_years"))
    place = str(call.get("location") or "").strip().lower()
    wanted = [s for s in call.get("has_skills") or [] if s.strip()]
    missing = [s for s in call.get("lacks_skills") or [] if s.strip()]
    status = str(call.get("status") or "").strip().lower().replace(" ", "_")
    criteria += [f"at least {low:g} years"] if low is not None else []
    criteria += [f"more than {above:g} years"] if above is not None else []
    criteria += [f"at most {high:g} years"] if high is not None else []
    criteria += [f"in {place.title()}"] if place else []
    criteria += [f"with {s}" for s in wanted] + [f"without {s}" for s in missing]
    criteria += [label(status)] if status else []

    found, unknown = [], []
    for owner, applicant in people:
        years = (applicant.parsed_profile or {}).get("years_of_experience")
        needs_years = any(v is not None for v in (low, above, high))
        if needs_years and not isinstance(years, int | float):
            unknown.append(applicant.candidate_name)
            continue
        snapshot = applicant.applicant_snapshot or {}
        if (
            (low is not None and years < low)
            or (above is not None and years <= above)
            or (high is not None and years > high)
            or (place and place not in str(snapshot.get("location") or "").lower())
            or (status and applicant.status != status)
            or not all(has(applicant, s) for s in wanted)
            or any(has(applicant, s) for s in missing)
        ):
            continue
        shown = f", {years:g} years" if isinstance(years, int | float) else ""
        found.append(
            f"- **{applicant.candidate_name}**{shown}, {label(applicant.status)}"
            + ("" if job is not None else f" ({owner.title})")
        )
    scope = f"**{job.title}**" if job is not None else "all jobs"
    head = f"{len(found)} of {len(people)} applicants for {scope}: {', '.join(criteria) or 'all'}."
    if unknown:
        head += f" Experience is not recorded for {', '.join(unknown)}."
    return Reply("\n".join([head, "", *found]).strip())


async def search_resumes(ctx, job, call: dict) -> Reply:
    query = str(call.get("query") or ctx.message)
    service = ResumeSearchService(ctx.session, ctx.actor, ctx.agent)
    try:
        hits = await service.search(query, job.id if job else None)
    except ValueError as exc:
        return Reply(str(exc))
    except AgentError:
        return Reply("Resume search is not available right now. Please try again.")
    where = f"**{job.title}**" if job else "all jobs"
    if not hits:
        return Reply(f"I found no resume in {where} with evidence for that.")
    lines = [
        f"- **{hit.name}** ({hit.job_title}, {label(hit.status)}): \u201c{hit.quote}\u201d"
        for hit in hits
    ]
    return Reply("\n".join([f"Resume matches in {where}, best first:", "", *lines]))


async def _replies(ctx, people: list) -> list[tuple]:
    """(applicant, reply) pairs, newest first for each applicant."""
    inbox = build_inbox(ctx.settings)
    if not inbox.connected or not people:
        return []
    # Only mail from these applicants' own addresses is opened. Mail goes to the account's
    # current address, which can differ from the one saved with the application.
    current = dict(
        (
            await ctx.session.execute(
                select(Candidate.id, Candidate.email).where(
                    Candidate.organization_id == ctx.actor.organization_id,
                    Candidate.id.in_([p.candidate_id for p in people]),
                )
            )
        ).all()
    )
    emails = {
        str(address).lower(): p
        for p in people
        for address in (current.get(p.candidate_id), p.candidate_email)
        if address
    }
    since = local_today() - timedelta(days=REPLY_DAYS)
    found = await inbox.replies_from(list(emails), since)
    return [(emails[address], reply) for address, replies in found.items() for reply in replies]


async def read_replies(ctx, job, call: dict) -> Reply:
    inbox = build_inbox(ctx.settings)
    if not inbox.connected:
        return Reply("No mail account is connected, so there are no replies to read.")
    applicants = await ctx.applicants(job)
    wanted = " , ".join([*(call.get("candidate_names") or []), ctx.message])
    people = (named_applicants(wanted, applicants) or applicants)[:MAX_MAILBOXES]
    try:
        found = await _replies(ctx, people)
    except IntegrationError as exc:
        return Reply(str(exc))
    await AuditService(ctx.session, ctx.actor.tenant_scope).log(
        actor_type="internal",
        actor_id=ctx.actor.user_id,
        action="email.replies_read",
        resource_type="job",
        resource_id=str(job.id),
        metadata={"checked": len(people), "with_replies": len({p.id for p, _ in found})},
    )
    if not found:
        who = ", ".join(p.candidate_name for p in people[:5])
        return Reply(f"No replies from {who} in the last {REPLY_DAYS} days.")
    messages = [
        {
            "candidate": person.candidate_name,
            "received": show(reply.received) if reply.received else "",
            "subject": reply.subject,
            "text": reply.text,
        }
        for person, reply in found
    ]
    try:
        summary = await ctx.agent.summarise_replies(
            question=ctx.message[:500], emails=messages[:30]
        )
    except AgentError:
        summary = ""
    # The candidate's own words are always shown, so the summary can be checked.
    quoted = "\n\n".join(
        f"**{m['candidate']}**, {m['received']}\n{_quoted(m['text'])}" for m in messages[:10]
    )
    return Reply("\n\n".join(part for part in (summary, quoted) if part))


async def interview_kit(ctx, job, call: dict) -> Reply:
    kit = (await HiringService(ctx.session, ctx.actor, ctx.agent).interview_kit(job.id)).content
    questions = "\n".join(
        f"{n}. {q['question']} (Good answer: {q['good_answer']})"
        for n, q in enumerate(kit.get("questions") or [], 1)
    )
    rubric = "\n".join(
        f"- {c['criterion']}: strong = {c['strong']}; weak = {c['weak']}"
        for c in kit.get("rubric") or []
    )
    return Reply(
        f"**Interview kit: {job.title}**\n\nQuestions\n{questions}\n\nScoring\n{rubric}\n\n"
        f"Assignment\n{kit.get('assignment', '')}"
    )


async def show_analytics(ctx, job, call: dict) -> Reply:
    data = await hiring_analytics(ctx.session, ctx.actor.tenant_scope)

    def figure(value, unit="") -> str:
        return "not enough data" if value is None else f"{value}{unit}"

    lines = ["**Hiring figures** (applicants who reached each stage)", ""]
    lines += [f"- {row['stage']}: {row['count']}" for row in data["funnel"]]
    lines += [
        f"- Average days to hire: {figure(data['average_days_to_hire'])}",
        f"- Interviewed who were selected: {figure(data['interview_to_selection_pct'], '%')}",
        f"- Offers accepted: {figure(data['offer_acceptance_pct'], '%')}",
        f"- Withdrew or declined: {data['dropped_off']}",
    ]
    if data["waiting_longest"]:
        lines += ["", "Waiting longest:"] + [
            f"- {w['name']}: {w['status']} for {w['days']} days"
            for w in data["waiting_longest"][:5]
        ]
    if data["follow_ups"]:
        lines += ["", "To follow up:"] + [f"- {item}" for item in data["follow_ups"]]
    return Reply("\n".join(lines))


async def research_web(ctx, job, call: dict) -> Reply:
    query = str(call.get("query") or ctx.message)
    try:
        service = HiringService(
            ctx.session,
            ctx.actor,
            ctx.agent,
            build_cache_provider(ctx.settings),
            ctx.settings.research_daily_limit,
        )
        result = await service.research(query)
    except ValueError as exc:
        return Reply(str(exc))
    except AgentError:
        return Reply(
            "Web research is not available right now. The AI account may not include web "
            "search, or its search limit is used up. Nothing else was affected."
        )
    sources = result.get("sources") or []
    if not sources:
        return Reply("I found no sources good enough to answer that.")
    listed = "\n".join(f"- {s['title']}: {s['url']}" for s in sources)
    checked = result.get("checked_on", "")
    return Reply(
        f"{result.get('answer', '')}\n\nSources, checked {checked} (please verify):\n{listed}"
    )


async def remember(ctx, job, call: dict) -> Reply:
    try:
        note = await HiringService(ctx.session, ctx.actor, ctx.agent).remember(
            str(call.get("body") or "")
        )
    except ValueError as exc:
        return Reply(str(exc))
    return Reply(f"Noted: {note.text}")


async def sync_sheet(ctx, job, call: dict) -> Reply:
    gateway = build_sheet(ctx.settings, ctx.actor.organization_slug)
    try:
        result = await SheetService(ctx.session, ctx.actor, gateway).sync()
    except IntegrationError as exc:
        return Reply(str(exc))
    text = f"Synced {result['rows']} applications to the {result['sheet']}."
    if not result["changes"]:
        return Reply(text)
    actions = [
        {"type": "status", **{k: c[k] for k in ("application_id", "name", "from", "to")}}
        for c in result["changes"]
    ]
    listed = "\n".join(
        f"- **{c['name']}**: {label(c['from'])} to {label(c['to'])}"
        + (" (also changed here)" if c["conflict"] else "")
        for c in result["changes"]
    )
    return Reply(
        f"{text}\n\nThe sheet asks for these changes:\n\n{listed}\n\n"
        "Press Confirm to apply those the hiring rules allow.",
        pending_status=actions,
    )


_NAMES = "full names of the applicants"
TOOLS = [
    {
        "name": "schedule_interview",
        "description": "Book or reschedule an interview at a time the recruiter stated, or "
        "offer several times. Not for only changing a status.",
        "arguments": {
            "candidate_names": "one applicant",
            "start_times": "list of YYYY-MM-DDTHH:MM stated by the recruiter, else empty",
            "interviewer": "interviewer's name if stated",
            "duration_minutes": "if stated",
            "meeting_url": "if the recruiter gave a link",
        },
    },
    {
        "name": "cancel_interview",
        "description": "Cancel an applicant's interview.",
        "arguments": {"candidate_names": "one applicant"},
    },
    {
        "name": "send_email",
        "description": "Prepare an email to applicants to be SENT after confirmation. Not for "
        "drafts, interviews or offers.",
        "arguments": {
            "candidate_names": _NAMES,
            "subject": "subject line",
            "body": "full text; write {name} for the first name",
        },
    },
    {
        "name": "prepare_offer",
        "description": "Prepare a job offer for a selected applicant; sent after confirmation.",
        "arguments": {
            "candidate_names": "one applicant",
            "salary": "as stated by the recruiter",
            "start_date": "YYYY-MM-DD",
            "expires_on": "YYYY-MM-DD if stated",
        },
    },
    {
        "name": "get_final_report",
        "description": "Offer the final hiring report PDF: assessment, interviews, decision.",
        "arguments": {"candidate_names": "one applicant"},
    },
    {
        "name": "filter_applicants",
        "description": "List exactly the applicants matching years, location, skills or status.",
        "arguments": {
            "job_title": "only if not the Active Job",
            "min_years": "at least this many",
            "more_than_years": "strictly more than this",
            "max_years": "at most this many",
            "location": "city",
            "has_skills": "skills they must have",
            "lacks_skills": "skills they must not have",
            "status": "a hiring status",
        },
    },
    {
        "name": "search_resumes",
        "description": "Find applicants whose resume shows something not covered by "
        "filter_applicants, such as a kind of work, project or domain.",
        "arguments": {
            "query": "what to look for",
            "job_title": "only if not the Active Job",
        },
    },
    {
        "name": "read_replies",
        "description": "Read applicants' email replies and say what they answered. Use for "
        "questions about replies, responses, or which time someone chose.",
        "arguments": {"candidate_names": "who, else everyone", "job_title": "the job"},
    },
    {
        "name": "interview_kit",
        "description": "Interview questions, scoring rubric and assignment for a job.",
        "arguments": {"job_title": "the job"},
    },
    {
        "name": "hiring_analytics",
        "description": "Funnel, time to hire, conversion, who is waiting and follow-ups.",
        "arguments": {},
    },
    {
        "name": "research_web",
        "description": "Search the web about skills for a role, market pay or interview "
        "topics. Never about a candidate.",
        "arguments": {"query": "the search, without any candidate name"},
    },
    {
        "name": "remember",
        "description": "Save a preference or note the recruiter asks you to remember.",
        "arguments": {"body": "the note"},
    },
    {
        "name": "sync_sheet",
        "description": "Sync applications with the hiring spreadsheet.",
        "arguments": {},
    },
]

# Functions about particular people receive the matched applicants.
PERSON_FUNCTIONS = {
    "schedule_interview": schedule_interview,
    "cancel_interview": cancel_interview,
    "send_email": send_email,
    "prepare_offer": prepare_offer,
    "get_final_report": get_final_report,
}
# These need a job; the rest work across the organization.
JOB_FUNCTIONS = {"interview_kit": interview_kit, "read_replies": read_replies}
GENERAL_FUNCTIONS = {
    "filter_applicants": filter_applicants,
    "search_resumes": search_resumes,
    "hiring_analytics": show_analytics,
    "research_web": research_web,
    "remember": remember,
    "sync_sheet": sync_sheet,
}
CHANGES_DATA = frozenset(
    {
        "schedule_interview",
        "cancel_interview",
        "send_email",
        "prepare_offer",
        "remember",
        "sync_sheet",
    }
)
