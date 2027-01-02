"""Every candidate action the assistant can take.

The model only chooses a function and its arguments. The functions here run it: they read
the recruiter's own organization, apply the hiring rules and write the reply, so the model
cannot invent an outcome. A status change is only proposed; it happens on Confirm.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import tracing
from app.core.agent_client import AgentClient
from app.core.config import Settings
from app.core.tenancy import UserContext
from app.modules.applications.service import RecruiterApplicationService
from app.modules.applications.status import SHORTLIST_STATUSES, label
from app.modules.assistant import hiring_tools
from app.modules.assistant.applicants import (
    Reply,
    ambiguous_names,
    describe_applicants,
    describe_ranking,
    match_applicants,
    named_applicants,
    propose_status_change,
    referred_applicants,
)
from app.modules.matching.service import MatchingService

_STATUSES = (
    "under_review",
    "shortlisted",
    "interview_scheduled",
    "under_evaluation",
    "selected",
    "offered",
    "hired",
    "rejected",
    "revoked",
)

# Sent to the model as the list of functions it may call.
TOOLS: list[dict[str, Any]] = [
    {
        "name": "change_application_status",
        "description": "Move applicants to another hiring status. The recruiter confirms "
        "before anything changes. Use one call per target status.",
        "arguments": {
            "candidate_names": "full names of the applicants",
            "status": "one of: " + ", ".join(_STATUSES),
            "job_title": "the job, only if it is not the Active Job",
        },
    },
    {
        "name": "rank_candidates",
        "description": "Rank a job's applicants against its requirements with resume "
        "evidence. Use for best, top, strongest, who to shortlist or hire. Comparing "
        "people the recruiter names needs no function: answer from Organization Data.",
        "arguments": {"job_title": "the job", "count": "how many were asked for"},
    },
    {
        "name": "get_candidate_report",
        "description": "Offer the downloadable PDF report on one applicant.",
        "arguments": {"candidate_names": "the applicant's full name", "job_title": "the job"},
    },
    {
        "name": "get_shortlist_report",
        "description": "Offer the downloadable PDF report on a job's shortlisted applicants.",
        "arguments": {"job_title": "the job"},
    },
]


@dataclass
class ToolContext:
    session: AsyncSession
    actor: UserContext
    agent: AgentClient
    message: str  # the recruiter's own words
    earlier: list[str]  # previous messages, oldest first
    jobs: list[Any]
    job: Any | None  # the job being discussed
    settings: Settings
    said_before: list[str]  # the recruiter's earlier messages only

    def job_for(self, title: str | None):
        wanted = (title or "").strip().lower()
        return next((j for j in self.jobs if j.title.lower() == wanted), self.job)

    async def applicants(self, job) -> list:
        service = RecruiterApplicationService(self.session, self.actor)
        return await service.list_job_applications(job.id)


def _people(ctx: ToolContext, applicants: list, names: list[str]) -> list:
    """Who is meant. The recruiter's own words outrank the model's reading of them."""
    said = named_applicants(ctx.message, applicants)
    chosen = named_applicants(" , ".join(names), applicants)
    if said:
        if ambiguous_names(ctx.message, said):
            return said
        return chosen if chosen and all(person in said for person in chosen) else said
    return referred_applicants(ctx.message, applicants, ctx.earlier) or chosen


async def change_application_status(ctx: ToolContext, job, call: dict) -> Reply:
    status = str(call.get("status") or "").strip().lower().replace(" ", "_")
    if status not in _STATUSES:
        return Reply(
            "Which status? Choose one of: " + ", ".join(label(s) for s in _STATUSES) + "."
        )
    matches = _people(ctx, await ctx.applicants(job), call.get("candidate_names") or [])
    if not matches:
        return Reply("Which applicants do you mean? Name them and ask again.")
    reply = propose_status_change(matches, status, ctx.message)
    if reply.pending_status:
        typed = [{"type": "status", **change} for change in reply.pending_status]
        reply = replace(reply, pending_status=typed)
    return reply


async def rank_candidates(ctx: ToolContext, job, call: dict) -> Reply:
    applicants = await ctx.applicants(job)
    if not applicants:
        return Reply(describe_applicants(job.title, applicants))
    try:
        view = await MatchingService(ctx.session, ctx.actor).rank(job.id, ctx.agent)
    except ValueError as exc:
        return Reply(f"{exc}\n\n{describe_applicants(job.title, applicants)}")
    count = call.get("count")
    if count == 1:
        # The close second is shown too, so one name is never given without its context.
        return Reply(
            describe_ranking(view, applicants, 2)
            + "\n\nThe first is the strongest; the second is the runner-up."
        )
    return Reply(describe_ranking(view, applicants, count if count and count > 0 else None))


async def get_candidate_report(ctx: ToolContext, job, call: dict) -> Reply:
    applicants = await ctx.applicants(job)
    matches = _people(ctx, applicants, call.get("candidate_names") or []) or match_applicants(
        ctx.message, applicants
    )
    if not matches:
        return Reply("Whose report? Name the applicant.")
    if len(matches) > 1:
        names = "\n".join(
            f"- {person.candidate_name} ({person.candidate_email}), {label(person.status)}"
            for person in matches[:10]
        )
        return Reply(f"Whose report? Repeat with the full name or email.\n\n{names}")
    return Reply(
        f"The candidate report for **{matches[0].candidate_name}** is ready.",
        download={
            "path": f"/api/v1/applications/{matches[0].id}/report",
            "label": "Download candidate report",
        },
    )


async def get_shortlist_report(ctx: ToolContext, job, call: dict) -> Reply:
    if not any(a.status in SHORTLIST_STATUSES for a in await ctx.applicants(job)):
        return Reply(f"No one is shortlisted for **{job.title}** yet, so there is no report.")
    return Reply(
        f"The shortlist report for **{job.title}** is ready.",
        download={
            "path": f"/api/v1/jobs/{job.id}/shortlist-report",
            "label": "Download shortlist report",
        },
    )


TOOLS += hiring_tools.TOOLS

_FUNCTIONS: dict[str, Callable[[ToolContext, Any, dict], Awaitable[Reply]]] = {
    "change_application_status": change_application_status,
    "rank_candidates": rank_candidates,
    "get_candidate_report": get_candidate_report,
    "get_shortlist_report": get_shortlist_report,
}
CHANGES_DATA = frozenset({"change_application_status"}) | hiring_tools.CHANGES_DATA
# Also refused in the demo: they reach a mailbox or the web, not the sample data.
_NOT_IN_DEMO = CHANGES_DATA | {"read_replies", "research_web"}
DEMO_REFUSAL = "This is a read-only demo, so nothing was changed, sent or looked up online."


_ABOUT_PEOPLE = frozenset(
    {
        "change_application_status",
        "get_candidate_report",
        "read_replies",
        *hiring_tools.PERSON_FUNCTIONS,
    }
)


async def _run_one(ctx: ToolContext, call: dict) -> Reply | None:
    name = str(call.get("name"))
    if ctx.settings.demo_mode and name in _NOT_IN_DEMO:
        return Reply(DEMO_REFUSAL)
    if name in ("filter_applicants", "search_resumes"):
        # "All jobs" when no job is named or open.
        search = hiring_tools.GENERAL_FUNCTIONS[name]
        return await search(ctx, ctx.job_for(call.get("job_title")), call)
    if name in hiring_tools.GENERAL_FUNCTIONS:
        return await hiring_tools.GENERAL_FUNCTIONS[name](ctx, None, call)
    function = (
        _FUNCTIONS.get(name)
        or hiring_tools.PERSON_FUNCTIONS.get(name)
        or hiring_tools.JOB_FUNCTIONS.get(name)
    )
    if function is None:
        return None
    job = await _job_of(ctx, call)
    if job is None:
        return Reply("Which job do you mean? Name it and ask again.")
    if name in hiring_tools.PERSON_FUNCTIONS:
        matches = _people(ctx, await ctx.applicants(job), call.get("candidate_names") or [])
        reply = await function(ctx, job, call, matches)
    else:
        reply = await function(ctx, job, call)
    if ctx.job is not None and job.id != ctx.job.id and name in _ABOUT_PEOPLE:
        # The recruiter sees which application is being acted on.
        reply = replace(reply, text=f"For the **{job.title}** job:\n\n{reply.text}")
    return reply


async def _job_of(ctx: ToolContext, call: dict):
    """The job a call is about.

    A job the recruiter names wins. Otherwise, when the people did not apply to the open
    job, it is the one job they did apply to.
    """
    job = ctx.job_for(call.get("job_title"))
    if call.get("name") not in _ABOUT_PEOPLE:
        return job
    if job is not None and job.title.lower() in ctx.message.lower():
        return job
    names = call.get("candidate_names") or []
    if job is not None and _people(ctx, await ctx.applicants(job), names):
        return job
    found = [j for j in ctx.jobs if _people(ctx, await ctx.applicants(j), names)]
    return found[0] if len(found) == 1 else job


async def run_tools(ctx: ToolContext, calls: list[dict]) -> Reply | None:
    """Run the chosen functions and join their replies; None if there was nothing to run."""
    replies: list[Reply] = []
    for call in calls[:5]:
        arguments = {key: value for key, value in call.items() if key != "name"}
        with tracing.tool(str(call.get("name")), arguments) as span:
            reply = await _run_one(ctx, call)
            if reply is not None:
                tracing.content(span, "langfuse.observation.output", reply.text)
        if reply is not None:
            replies.append(reply)
    return join_replies(replies)


def join_replies(replies: list[Reply]) -> Reply | None:
    if not replies:
        return None
    pending = [change for reply in replies for change in reply.pending_status or []]
    return Reply(
        "\n\n".join(reply.text for reply in replies),
        pending_status=pending or None,
        download=next((reply.download for reply in replies if reply.download), None),
    )

