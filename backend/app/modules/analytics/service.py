"""Hiring figures, worked out from applications, the audit log, interviews and offers."""

from collections import Counter
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import from_db, local_today, show
from app.core.tenancy import TenantScope
from app.db.models import Application, AuditLog, Candidate, Interview, Job, Offer
from app.modules.applications.status import TRANSITIONS, is_final, label

STUCK_AFTER_DAYS = 7


def _pct(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


async def hiring_analytics(session: AsyncSession, scope: TenantScope) -> dict:
    org = scope.organization_id

    async def rows(model, *where):
        return (
            await session.execute(select(model).where(model.organization_id == org, *where))
        ).scalars().all()

    jobs = await rows(Job)
    applications = await rows(Application)
    interviews = await rows(Interview)
    offers = await rows(Offer)
    names = dict(
        (
            await session.execute(
                select(Candidate.id, Candidate.full_name).where(Candidate.organization_id == org)
            )
        ).all()
    )
    changes = await rows(AuditLog, AuditLog.resource_type == "application")

    reached: dict[str, set[str]] = {str(a.id): {"submitted", a.status} for a in applications}
    hired_at: dict[str, datetime] = {}
    last_change: dict[str, datetime] = {}
    for entry in changes:
        if entry.resource_id not in reached:
            continue
        details = entry.metadata_json or {}
        reached[entry.resource_id].update(s for s in (details.get("from"), details.get("to")) if s)
        moment = from_db(entry.created_at)
        last_change[entry.resource_id] = max(moment, last_change.get(entry.resource_id, moment))
        if details.get("to") == "hired":
            hired_at[entry.resource_id] = moment

    funnel = [
        {"stage": label(stage), "count": sum(stage in s for s in reached.values())}
        for stage in TRANSITIONS
        if stage in ("submitted", "under_review", "shortlisted", "interview_scheduled",
                     "selected", "offered", "hired")
    ]
    days = [
        (hired_at[str(a.id)] - from_db(a.applied_at)).total_seconds() / 86400
        for a in applications
        if str(a.id) in hired_at
    ]
    interviewed = [s for s in reached.values() if "interview_scheduled" in s]
    sent = [o for o in offers if o.status != "draft"]
    answered = [o for o in sent if o.status in ("accepted", "declined")]

    now = datetime.now(UTC)
    stuck = []
    for application in applications:
        if is_final(application.status):
            continue
        since = last_change.get(str(application.id), from_db(application.applied_at))
        if now - since >= timedelta(days=STUCK_AFTER_DAYS):
            stuck.append(
                {
                    "name": names.get(application.candidate_id, "Candidate"),
                    "status": label(application.status),
                    "days": (now - since).days,
                }
            )
    stuck.sort(key=lambda item: -item["days"])

    follow_ups = [
        f"Offer for {names.get(a.candidate_id)} expires on {o.expires_on:%d %b}"
        for o in offers
        for a in applications
        if a.id == o.application_id
        and o.status == "sent"
        and o.expires_on <= local_today() + timedelta(days=2)
    ]
    for interview in interviews:
        if interview.status == "scheduled" and interview.scheduled_at:
            when = from_db(interview.scheduled_at)
            if when < now:
                follow_ups.append(f"Feedback is missing for the interview on {show(when)}")
        if interview.status == "proposed":
            follow_ups.append("A candidate has not chosen an interview time yet")

    return {
        "jobs": [
            {
                "title": job.title,
                "status": label(job.status),
                "applications": sum(a.job_id == job.id for a in applications),
                "hired": sum(a.job_id == job.id and a.status == "hired" for a in applications),
            }
            for job in jobs
        ],
        "funnel": funnel,
        "by_status": dict(Counter(label(a.status) for a in applications)),
        "average_days_to_hire": round(sum(days) / len(days), 1) if days else None,
        "interview_to_selection_pct": _pct(
            sum("selected" in s for s in interviewed), len(interviewed)
        ),
        "offer_acceptance_pct": _pct(
            sum(o.status == "accepted" for o in answered), len(answered)
        ),
        "dropped_off": sum(a.status in ("withdrawn", "offer_declined") for a in applications),
        "interviews_scheduled": sum(i.status == "scheduled" for i in interviews),
        "waiting_longest": stuck[:10],
        "follow_ups": follow_ups[:10],
    }
