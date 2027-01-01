"""What a chat turn may do to a job: create it, fill it in, describe it, publish, close.

The model signals what it wants; each step checks the recruiter's own words before acting,
and outcomes are reported from what was done, never from the model's text.
"""

from dataclasses import dataclass
from typing import Any

from app.core.config import Settings
from app.core.tenancy import UserContext
from app.db.models import AssistantConversation
from app.modules.assistant.intents import (
    DID_NOT_DO_THAT,
    allows_publish,
    allows_status,
    asks_for_link,
    asks_to_pause,
    claims_an_action,
    demands_publish,
    skips_review,
    without_job_link,
)
from app.modules.jobs.schemas import (
    JobCreateRequest,
    JobUpdateRequest,
    RequirementsPayload,
)
from app.modules.jobs.service import (
    JobService,
)


@dataclass(frozen=True)
class JobOutcome:
    reply_text: str
    job_created: bool
    requirements_updated: bool
    jd_drafted: bool
    published: bool
    status: str | None
    url: str | None


class JobActions:
    def __init__(self, jobs: JobService, actor: UserContext, settings: Settings) -> None:
        self._jobs = jobs
        self._actor = actor
        self._settings = settings

    async def answer_only(
        self, conv: AssistantConversation, agent_result: Any, *, answering: bool
    ) -> JobOutcome:
        """For the read-only demo: the model's answer, with no job created or changed."""
        wants_change = not answering and any(
            (
                agent_result.should_create_job,
                agent_result.should_update_requirements,
                agent_result.should_generate_jd,
                agent_result.should_publish_job,
                agent_result.desired_job_status,
            )
        )
        reply_text = agent_result.assistant_reply
        if wants_change:
            reply_text = "This is a read-only demo, so no job was created or changed."
        elif claims_an_action(reply_text, answering=answering):
            reply_text = DID_NOT_DO_THAT
        status = (
            (await self._jobs.get_job_detail(conv.job_id)).status if conv.job_id else None
        )
        return JobOutcome(
            reply_text=reply_text,
            job_created=False,
            requirements_updated=False,
            jd_drafted=False,
            published=False,
            status=status,
            url=None,
        )

    async def apply(
        self,
        conv: AssistantConversation,
        agent_result: Any,
        message_text: str,
        *,
        answering: bool,
        job_context: dict[str, Any] | None,
        had_existing_jd: bool,
        status_before: str | None,
        first_turn: bool,
    ) -> JobOutcome:
        job_created = False
        existing_title = str((job_context or {}).get("title", "")).strip().lower()
        proposed_title = (
            agent_result.proposed_job.title.strip().lower()
            if agent_result.proposed_job is not None
            else ""
        )
        should_create_separate_job = (
            not answering
            and agent_result.should_create_job
            and agent_result.proposed_job is not None
            and (
                conv.job_id is None
                or (bool(proposed_title) and proposed_title != existing_title)
            )
        )
        if should_create_separate_job and agent_result.proposed_job is not None:
            pj = agent_result.proposed_job
            created_job = await self._jobs.create_job(
                self._actor,
                JobCreateRequest(
                    title=pj.title,
                    department=pj.department,
                    location=pj.location,
                    employment_type=pj.employment_type,
                ),
            )
            conv.job_id = created_job.id
            had_existing_jd = False
            if not agent_result.suggested_thread_title and conv.title in {
                "New Chat",
                "HR Assistant Chat",
            }:
                conv.title = f"{created_job.title} Hiring"
            base_url = self._settings.public_portal_base_url.rstrip("/")
            job_context = {
                "id": str(created_job.id),
                "title": created_job.title,
                "department": created_job.department,
                "location": created_job.location,
                "employment_type": created_job.employment_type,
                "status": created_job.status,
                "requirements": {},
                "has_jd": False,
                "public_job_url": f"{base_url}/job?id={created_job.id}",
            }
            job_created = True
            status_before = None
            # A chat that started with small talk takes the name of its job.
            if not first_turn:
                conv.title = f"{created_job.title} Hiring"

        requirements_updated = False
        if (
            not answering
            and conv.job_id is not None
            and agent_result.should_update_requirements
            and agent_result.proposed_requirements is not None
        ):
            pr = agent_result.proposed_requirements
            current = (job_context or {}).get("requirements") or {}
            job_location = str((job_context or {}).get("location") or "")
            stated = pr.model_dump(exclude={"change_note"})
            # Only values the model actually filled replace what is already saved.
            merged = {
                **current,
                **{k: v for k, v in stated.items() if v not in (None, "", [])},
            }
            merged.setdefault("location", job_location)
            await self._jobs.update_requirements(
                actor=self._actor,
                job_id=conv.job_id,
                requirements=RequirementsPayload(**merged),
            )
            new_location = pr.location.strip()
            if (
                new_location
                and new_location.lower() != job_location.lower()
                and new_location.lower() in message_text.lower()
            ):
                await self._jobs.update_job(
                    self._actor, conv.job_id, JobUpdateRequest(location=new_location)
                )
            requirements_updated = True

        jd_drafted = False
        reply_text = agent_result.assistant_reply
        if claims_an_action(reply_text, answering=answering):
            reply_text = DID_NOT_DO_THAT
        if (
            not answering
            and conv.job_id is not None
            and agent_result.should_generate_jd
            and agent_result.proposed_jd_markdown
        ):
            jd_title = agent_result.proposed_jd_title or (job_context or {}).get("title", "JD")
            await self._jobs.upsert_latest_jd(
                actor=self._actor,
                job_id=conv.job_id,
                title=jd_title,
                content_markdown=agent_result.proposed_jd_markdown,
            )
            jd_drafted = True
            reply_text = (
                f"{reply_text}\n\n"
                f"--- Latest Job Description Draft: {jd_title} ---\n\n"
                f"{agent_result.proposed_jd_markdown}"
            )

        published = False
        wants_publish = demands_publish(message_text) or (
            agent_result.should_publish_job and allows_publish(message_text)
        )
        new_status = agent_result.desired_job_status
        if not new_status or not allows_status(message_text, new_status):
            new_status = None

        # Outcomes of actions are reported from what was done, not from the model's text.
        if wants_publish and skips_review(message_text):
            reply_text = (
                "Not published. A job goes live only after you have reviewed its "
                "description. Read the draft, then reply 'Approve and publish'."
            )
        elif conv.job_id is not None and wants_publish:
            # Human approval needs a draft the recruiter has already seen, so a
            # description written in this same turn is never published.
            if had_existing_jd and not jd_drafted:
                await self._jobs.approve_jd_and_publish(
                    actor=self._actor,
                    job_id=conv.job_id,
                    publish_now=True,
                )
                published = True
                reply_text = "Job Description approved and published to the Career Portal."
            else:
                reply_text = (
                    f"{reply_text}\n\nNot published yet. Please review the drafted Job "
                    "Description, then reply 'Approve and publish'."
                )
        elif conv.job_id is not None and new_status:
            await self._jobs.update_job(
                self._actor, conv.job_id, JobUpdateRequest(status=new_status)
            )
            reply_text = f"Done. The job status is now '{new_status}'."
        elif conv.job_id is not None and asks_to_pause(message_text):
            reply_text = "Jobs cannot be paused. You can close this job and reopen it later."

        current_status: str | None = None
        job_url: str | None = None
        if conv.job_id is not None:
            current_detail = await self._jobs.get_job_detail(conv.job_id)
            current_status = current_detail.status
            if status_before == "published" and current_status == "pending_approval":
                reply_text = (
                    f"{reply_text}\n\nNote: this job is now offline. Candidates will not see "
                    "it until you approve the updated description ('Approve and publish')."
                )
            if current_status == "published":
                base_url = self._settings.public_portal_base_url.rstrip("/")
                job_url = f"{base_url}/job?id={conv.job_id}"
                # Shown when the job goes live or when asked for, not under every reply.
                if published or status_before != "published" or asks_for_link(message_text):
                    if job_url not in reply_text:
                        reply_text = f"{reply_text}\n\nJob Link: {job_url}"
                else:
                    reply_text = without_job_link(reply_text, job_url) or "Done."

        return JobOutcome(
            reply_text=reply_text,
            job_created=job_created,
            requirements_updated=requirements_updated,
            jd_drafted=jd_drafted,
            published=published,
            status=current_status,
            url=job_url,
        )
