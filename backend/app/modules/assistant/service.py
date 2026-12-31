from uuid import UUID, uuid4

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.agent_client import AgentClient
from app.core.config import Settings, get_settings
from app.core.tenancy import UserContext
from app.db.models import AssistantConversation, AssistantMessage
from app.db.repository import TenantScopedRepository
from app.modules.applications.service import RecruiterApplicationService
from app.modules.applications.status import label
from app.modules.assistant.applicants import (
    Reply,
    describe_applicants,
    is_cancellation,
    is_confirmation,
    is_list_request,
    named_applicants,
    referred_applicants,
)
from app.modules.assistant.intents import (
    CANNOT_SEND,
    DID_NOT_DO_THAT,
    allows_publish,
    allows_status,
    asks_for_link,
    asks_to_pause,
    asks_to_send,
    claims_an_action,
    demands_publish,
    is_draft_request,
    is_question,
    says_not_to,
    skips_review,
    without_job_link,
)
from app.modules.assistant.schemas import (
    AssistantMessageResponse,
    AssistantTurnResponse,
    ConversationCreateRequest,
    ConversationResponse,
)
from app.modules.assistant.tools import CHANGES_DATA, TOOLS, ToolContext, run_tools
from app.modules.assistant.workspace import load_workspace
from app.modules.jobs.schemas import (
    JobCreateRequest,
    JobUpdateRequest,
    RequirementsPayload,
)
from app.modules.jobs.service import JobService


class AssistantService:
    """Persists HR assistant conversations & delegates LangGraph reasoning to Agent Backend."""

    def __init__(
        self,
        session: AsyncSession,
        actor: UserContext,
        agent: AgentClient,
        settings: Settings | None = None,
    ) -> None:
        self._session = session
        self._actor = actor
        self._agent = agent
        self._settings = settings or get_settings()
        self._conv_repo = TenantScopedRepository(
            session, actor.tenant_scope, AssistantConversation
        )
        self._msg_repo = TenantScopedRepository(session, actor.tenant_scope, AssistantMessage)
        self._job_service = JobService(session, actor.tenant_scope)

    async def create_conversation(self, body: ConversationCreateRequest) -> ConversationResponse:
        if body.job_id is not None:
            await self._job_service.get_job_detail(body.job_id)

        conv = AssistantConversation(
            user_id=self._actor.user_id,
            job_id=body.job_id,
            title=body.title.strip(),
            langgraph_thread_id=f"org-{self._actor.organization_id}-thread-{uuid4()}",
            context_summary={},
        )
        self._conv_repo.add_scoped(conv)
        await self._session.flush()
        return ConversationResponse(
            id=conv.id,
            organization_id=conv.organization_id,
            job_id=conv.job_id,
            title=conv.title,
            langgraph_thread_id=conv.langgraph_thread_id,
            context_summary=conv.context_summary,
            created_at=conv.created_at,
            messages=[],
        )

    async def list_conversations(
        self, *, include_empty: bool = False
    ) -> list[ConversationResponse]:
        stmt = (
            self._conv_repo.scoped_select()
            .where(AssistantConversation.user_id == self._actor.user_id)
            .order_by(AssistantConversation.updated_at.desc())
        )
        if not include_empty:
            has_messages = exists(
                select(AssistantMessage.id).where(
                    AssistantMessage.conversation_id == AssistantConversation.id
                )
            )
            stmt = stmt.where(has_messages)
        convs = (await self._session.execute(stmt)).scalars().all()
        return [
            ConversationResponse(
                id=c.id,
                organization_id=c.organization_id,
                job_id=c.job_id,
                title=c.title,
                langgraph_thread_id=c.langgraph_thread_id,
                context_summary=c.context_summary,
                created_at=c.created_at,
                messages=[],
            )
            for c in convs
        ]

    async def get_conversation(self, conversation_id: UUID) -> ConversationResponse:
        conv = await self._conv_repo.get_by_id(conversation_id)
        if conv is None or conv.user_id != self._actor.user_id:
            raise LookupError("Conversation not found")

        msgs = (
            await self._session.execute(
                self._msg_repo.scoped_select()
                .where(AssistantMessage.conversation_id == conv.id)
                .order_by(AssistantMessage.created_at.asc())
            )
        ).scalars().all()

        return ConversationResponse(
            id=conv.id,
            organization_id=conv.organization_id,
            job_id=conv.job_id,
            title=conv.title,
            langgraph_thread_id=conv.langgraph_thread_id,
            context_summary=conv.context_summary,
            created_at=conv.created_at,
            messages=[
                AssistantMessageResponse(
                    id=m.id,
                    role=m.role,
                    content=m.content,
                    metadata_json=m.metadata_json,
                    created_at=m.created_at,
                )
                for m in msgs
            ],
        )

    async def _job_for_message(self, conv: AssistantConversation, message: str):
        """The job this chat is about, or one whose title the message names."""
        jobs = await self._job_service.list_jobs()
        lowered = message.lower()
        named = [j for j in jobs if j.title.lower() in lowered]
        if named:
            current = next((j for j in named if j.id == conv.job_id), None)
            return current or max(named, key=lambda j: len(j.title)), jobs
        return next((j for j in jobs if j.id == conv.job_id), None), jobs

    async def _quick_reply(
        self,
        conv: AssistantConversation,
        message: str,
        prior_msgs: list[AssistantMessage],
    ) -> Reply | None:
        """Confirm, cancel and plain lists need no model; None means ask it."""
        last = next((m for m in reversed(prior_msgs) if m.role == "assistant"), None)
        pending = last.metadata_json.get("pending_status") if last else None
        service = RecruiterApplicationService(self._session, self._actor)

        if pending and is_cancellation(message):
            return Reply("Cancelled. No status was changed.")
        if pending and is_confirmation(message):
            results = []
            # Older messages stored a single change rather than a list.
            for change in pending if isinstance(pending, list) else [pending]:
                try:
                    await service.update_status(
                        UUID(change["application_id"]), change["to"], expected=change["from"]
                    )
                except (LookupError, ValueError) as exc:
                    results.append(f"**{change['name']}** was not changed: {exc}")
                    continue
                results.append(f"Done. **{change['name']}** is now **{label(change['to'])}**.")
            return Reply("\n".join(results))

        if not is_list_request(message):
            return None
        job, jobs = await self._job_for_message(conv, message)
        if job is None:
            if not jobs:
                return Reply("There are no jobs yet, so there are no applications.")
            rows = "\n".join(
                f"- {j.title} ({label(j.status)}): {j.applications_count}" for j in jobs[:20]
            )
            return Reply(f"Applications per job:\n\n{rows}\n\nName a job to see its applicants.")
        return Reply(describe_applicants(job.title, await service.list_job_applications(job.id)))

    async def _name_recipients(
        self, job_id: UUID, message: str, prior_msgs: list[AssistantMessage]
    ) -> str:
        """Spell out who "them" is, so a draft is never addressed to someone else."""
        applicants = await RecruiterApplicationService(
            self._session, self._actor
        ).list_job_applications(job_id)
        if named_applicants(message, applicants):
            return message
        people = referred_applicants(message, applicants, [m.content for m in prior_msgs])
        if not people:
            return message
        names = ", ".join(a.candidate_name for a in people)
        return f"{message}\n(The people meant are exactly: {names}. Write for no one else.)"

    async def _finish_applicant_turn(
        self,
        conv: AssistantConversation,
        user_msg: AssistantMessage,
        reply: Reply,
        first_turn: bool,
    ) -> AssistantTurnResponse:
        metadata: dict = {"applicant_data": True}
        if reply.pending_status:
            metadata["pending_status"] = reply.pending_status
        if reply.download:
            metadata["download"] = reply.download
        assistant_msg = AssistantMessage(
            conversation_id=conv.id,
            role="assistant",
            content=reply.text,
            metadata_json=metadata,
        )
        self._msg_repo.add_scoped(assistant_msg)
        if first_turn:
            conv.title = user_msg.content[:60]
        await self._session.flush()
        return AssistantTurnResponse(
            conversation_id=conv.id,
            conversation_title=conv.title,
            langgraph_thread_id=conv.langgraph_thread_id,
            job_id=conv.job_id,
            user_message=self._message_response(user_msg),
            assistant_message=self._message_response(assistant_msg),
            retrieved_previous_jobs=[],
        )

    @staticmethod
    def _message_response(message: AssistantMessage) -> AssistantMessageResponse:
        return AssistantMessageResponse(
            id=message.id,
            role=message.role,
            content=message.content,
            metadata_json=message.metadata_json,
            created_at=message.created_at,
        )

    async def send_message(
        self, *, conversation_id: UUID, message_text: str
    ) -> AssistantTurnResponse:
        conv = await self._conv_repo.get_by_id(conversation_id)
        if conv is None or conv.user_id != self._actor.user_id:
            raise LookupError("Conversation not found")

        prior_msgs = (
            await self._session.execute(
                self._msg_repo.scoped_select()
                .where(AssistantMessage.conversation_id == conv.id)
                .order_by(AssistantMessage.created_at.asc())
            )
        ).scalars().all()

        user_msg = AssistantMessage(
            conversation_id=conv.id,
            role="user",
            content=message_text.strip(),
            metadata_json={},
        )
        self._msg_repo.add_scoped(user_msg)
        await self._session.flush()

        reply = await self._quick_reply(conv, message_text.strip(), prior_msgs)
        if reply is not None:
            return await self._finish_applicant_turn(conv, user_msg, reply, not prior_msgs)

        # Server-scoped job context & previous job retrieval
        job_context = None
        had_existing_jd = False
        status_before: str | None = None
        if conv.job_id is not None:
            detail = await self._job_service.get_job_detail(conv.job_id)
            had_existing_jd = detail.job_description is not None
            status_before = detail.status
            base_url = self._settings.public_portal_base_url.rstrip("/")
            job_context = {
                "id": str(detail.id),
                "title": detail.title,
                "department": detail.department,
                "location": detail.location,
                "employment_type": detail.employment_type,
                "status": detail.status,
                "requirements": detail.requirements or {},
                "has_jd": had_existing_jd,
                "current_jd_markdown": (
                    detail.job_description.content_markdown if detail.job_description else None
                ),
                "public_job_url": f"{base_url}/job?id={detail.id}",
                "applications_count": detail.applications_count,
            }

        retrieved = await self._job_service.retrieve_previous_jobs(
            query=message_text,
            exclude_job_id=conv.job_id,
            limit=3,
        )

        focus_job, jobs = await self._job_for_message(conv, message_text)
        workspace = await load_workspace(
            self._session, self._actor.tenant_scope, focus_job.id if focus_job else None
        )
        # A question or a request for wording is answered and changes nothing.
        answering = is_question(message_text) or is_draft_request(message_text)

        agent_message = message_text.strip()
        if focus_job and is_draft_request(message_text):
            agent_message = await self._name_recipients(focus_job.id, agent_message, prior_msgs)

        # Delegate LangGraph reasoning to dedicated Agent Backend
        agent_result = await self._agent.run_assistant_turn(
            actor=self._actor,
            conversation_id=conv.id,
            langgraph_thread_id=conv.langgraph_thread_id,
            user_message=agent_message,
            history=[{"role": m.role, "content": m.content} for m in prior_msgs],
            job_context=job_context,
            retrieved_jobs=retrieved,
            workspace=workspace,
            tools=TOOLS,
        )

        # The model chooses functions; they run here, under the same rules as the pages.
        calls = agent_result.tool_calls
        if is_question(message_text) or says_not_to(message_text):
            calls = [c for c in calls if c.get("name") not in CHANGES_DATA]
        outcome = await run_tools(
            ToolContext(
                session=self._session,
                actor=self._actor,
                agent=self._agent,
                message=message_text.strip(),
                earlier=[m.content for m in prior_msgs],
                jobs=jobs,
                job=focus_job,
            ),
            calls,
        )
        # A turn about candidates never also creates or edits a job.
        answering = answering or outcome is not None

        if len(prior_msgs) == 0 and agent_result.suggested_thread_title:
            conv.title = agent_result.suggested_thread_title.strip()[:200]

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
            created_job = await self._job_service.create_job(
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
            if len(prior_msgs) > 0:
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
            await self._job_service.update_requirements(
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
                await self._job_service.update_job(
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
            await self._job_service.upsert_latest_jd(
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
                await self._job_service.approve_jd_and_publish(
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
            await self._job_service.update_job(
                self._actor, conv.job_id, JobUpdateRequest(status=new_status)
            )
            reply_text = f"Done. The job status is now '{new_status}'."
        elif conv.job_id is not None and asks_to_pause(message_text):
            reply_text = "Jobs cannot be paused. You can close this job and reopen it later."

        current_status: str | None = None
        job_url: str | None = None
        if conv.job_id is not None:
            current_detail = await self._job_service.get_job_detail(conv.job_id)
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

        sending = asks_to_send(message_text) and not is_draft_request(message_text)
        extra: dict = {}
        if outcome is not None:
            # What was done is reported by the function, not by the model; drafts are kept.
            wording = is_draft_request(message_text)
            reply_text = f"{reply_text}\n\n{outcome.text}" if wording else outcome.text
            if sending:
                reply_text += (
                    "\n\nNo email was sent: sending arrives in Version 3. Say *draft the "
                    "emails* and I will write them."
                )
            if outcome.pending_status:
                extra["pending_status"] = outcome.pending_status
            if outcome.download:
                extra["download"] = outcome.download
        elif sending:
            reply_text = CANNOT_SEND

        # A question in between must not lose a change that is waiting for Confirm.
        last = next((m for m in reversed(prior_msgs) if m.role == "assistant"), None)
        if outcome is None and is_question(message_text) and last:
            waiting = last.metadata_json.get("pending_status")
            if waiting:
                extra["pending_status"] = waiting

        assistant_msg = AssistantMessage(
            conversation_id=conv.id,
            role="assistant",
            content=reply_text,
            metadata_json={
                **extra,
                "retrieved_jobs": retrieved,
                "requirements_updated": requirements_updated,
                "jd_drafted": jd_drafted,
                "published": published,
                "job_created": job_created,
                # Marks the reply for removal if a named candidate's data is erased.
                "applicant_data": outcome is not None or any(
                    a["name"].lower() in reply_text.lower() for a in workspace["applicants"]
                ),
            },
        )
        self._msg_repo.add_scoped(assistant_msg)
        conv.context_summary = {
            "last_retrieved_job_ids": [r["job_id"] for r in retrieved],
            "requirements_updated": requirements_updated,
        }
        await self._session.flush()

        return AssistantTurnResponse(
            conversation_id=conv.id,
            conversation_title=conv.title,
            langgraph_thread_id=conv.langgraph_thread_id,
            job_id=conv.job_id,
            job_created=job_created,
            user_message=AssistantMessageResponse(
                id=user_msg.id,
                role=user_msg.role,
                content=user_msg.content,
                metadata_json=user_msg.metadata_json,
                created_at=user_msg.created_at,
            ),
            assistant_message=AssistantMessageResponse(
                id=assistant_msg.id,
                role=assistant_msg.role,
                content=assistant_msg.content,
                metadata_json=assistant_msg.metadata_json,
                created_at=assistant_msg.created_at,
            ),
            retrieved_previous_jobs=retrieved,
            requirements_updated=requirements_updated,
            jd_drafted=jd_drafted,
            published=published,
            job_status=current_status,
            job_url=job_url,
        )
