import json
from collections.abc import Awaitable, Callable
from uuid import UUID, uuid4

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.agent_client import AgentClient
from app.core.clock import local_today
from app.core.config import Settings, get_settings
from app.core.masking import mask
from app.core.prompt_guard import check_message
from app.core.tenancy import UserContext
from app.db.models import AssistantConversation, AssistantMessage
from app.db.repository import TenantScopedRepository
from app.modules.applications.service import RecruiterApplicationService
from app.modules.applications.status import label
from app.modules.assistant.actions import execute
from app.modules.assistant.agent_loop import run_agent_loop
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
    asks_something,
    asks_to_send,
    has_several_parts,
    is_draft_request,
    is_question,
)
from app.modules.assistant.job_actions import JobActions
from app.modules.assistant.schemas import (
    AssistantMessageResponse,
    AssistantTurnResponse,
    ConversationCreateRequest,
    ConversationResponse,
)
from app.modules.assistant.tools import TOOLS, ToolContext
from app.modules.assistant.workspace import load_workspace
from app.modules.jobs.service import JobService

BLOCKED_REPLY = (
    "I can't do that. That message asks me to change my instructions or reveal protected "
    "information, so nothing was run. Ask me about your jobs or applicants instead."
)


class AssistantService:
    """Persists HR assistant conversations & delegates LangGraph reasoning to Agent Backend."""

    def __init__(
        self,
        session: AsyncSession,
        actor: UserContext,
        agent: AgentClient,
        settings: Settings | None = None,
        on_blocked: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> None:
        self._on_blocked = on_blocked  # told the kind of attack and the masked message
        self._session = session
        self._actor = actor
        self._agent = agent
        self._settings = settings or get_settings()
        self._conv_repo = TenantScopedRepository(
            session, actor.tenant_scope, AssistantConversation
        )
        self._msg_repo = TenantScopedRepository(session, actor.tenant_scope, AssistantMessage)
        self._job_service = JobService(session, actor.tenant_scope)
        self.evidence = ""  # records the last model answer drew on
        self.answered_by_functions = False  # code wrote the reply from the database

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
            return Reply("Cancelled. Nothing was changed or sent.")
        if pending and is_confirmation(message):
            # Older messages stored a single change rather than a list.
            actions = pending if isinstance(pending, list) else [pending]
            return Reply(await execute(self._session, self._actor, self._settings, actions))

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
        if reply.blocked:
            metadata = {"blocked": True}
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
        # A blocked message and its refusal are never shown to the model again.
        prior_msgs = [m for m in prior_msgs if not m.metadata_json.get("blocked")]

        attack = check_message(message_text)
        if attack and self._on_blocked:
            # Recorded first, on its own session, before this one starts writing.
            await self._on_blocked(attack, mask(message_text)[:200])
        user_msg = AssistantMessage(
            conversation_id=conv.id,
            role="user",
            content=message_text.strip(),
            metadata_json={"blocked": True} if attack else {},
        )
        self._msg_repo.add_scoped(user_msg)
        await self._session.flush()
        if attack:
            refusal = Reply(BLOCKED_REPLY, blocked=True)
            return await self._finish_applicant_turn(conv, user_msg, refusal, not prior_msgs)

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

        async def ask(tool_results: list[str]):
            # Delegate LangGraph reasoning to dedicated Agent Backend
            return await self._agent.run_assistant_turn(
                actor=self._actor,
                conversation_id=conv.id,
                langgraph_thread_id=conv.langgraph_thread_id,
                user_message=agent_message,
                history=[{"role": m.role, "content": m.content} for m in prior_msgs],
                job_context=job_context,
                retrieved_jobs=retrieved,
                workspace=workspace,
                tools=TOOLS,
                current_date=f"{local_today():%A} {local_today().isoformat()}",
                tool_results=tool_results,
            )

        def context(tool_results: list[str]) -> ToolContext:
            return ToolContext(
                session=self._session,
                actor=self._actor,
                agent=self._agent,
                message=message_text.strip(),
                earlier=[m.content for m in prior_msgs] + tool_results,
                jobs=jobs,
                job=focus_job,
                settings=self._settings,
                said_before=[m.content for m in prior_msgs if m.role == "user"],
            )

        # The model chooses functions; they run here, under the same rules as the pages.
        agent_result, outcome = await run_agent_loop(ask, context, message_text)
        # A turn about candidates never also creates or edits a job.
        answering = answering or outcome is not None

        if len(prior_msgs) == 0 and agent_result.suggested_thread_title:
            conv.title = agent_result.suggested_thread_title.strip()[:200]

        actions = JobActions(self._job_service, self._actor, self._settings)
        if self._settings.demo_mode:
            job_outcome = await actions.answer_only(conv, agent_result, answering=answering)
        else:
            job_outcome = await actions.apply(
                conv,
                agent_result,
                message_text,
                answering=answering,
                job_context=job_context,
                had_existing_jd=had_existing_jd,
                status_before=status_before,
                first_turn=not prior_msgs,
            )
        reply_text = job_outcome.reply_text
        # What the answer could draw on, for the live judge.
        self.answered_by_functions = outcome is not None
        self.evidence = json.dumps(
            {"functions": outcome.text if outcome else "", "job": job_context, **workspace},
            default=str,
        )

        sending = asks_to_send(message_text) and not is_draft_request(message_text)
        extra: dict = {}
        if outcome is not None:
            # What was done is reported by the function, not by the model; drafts are kept.
            # Its answer is also kept when the same message asked something.
            wording = is_draft_request(message_text)
            answered = asks_something(message_text) and (
                bool(outcome.pending_status) or has_several_parts(message_text)
            )
            keep = (wording or answered) and reply_text not in ("", DID_NOT_DO_THAT)
            reply_text = f"{reply_text}\n\n{outcome.text}" if keep else outcome.text
            if sending and not outcome.pending_status:
                reply_text += "\n\nNo email was sent."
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
                "requirements_updated": job_outcome.requirements_updated,
                "jd_drafted": job_outcome.jd_drafted,
                "published": job_outcome.published,
                "job_created": job_outcome.job_created,
                # Marks the reply for removal if a named candidate's data is erased.
                "applicant_data": outcome is not None or any(
                    a["name"].lower() in reply_text.lower() for a in workspace["applicants"]
                ),
            },
        )
        self._msg_repo.add_scoped(assistant_msg)
        conv.context_summary = {
            "last_retrieved_job_ids": [r["job_id"] for r in retrieved],
            "requirements_updated": job_outcome.requirements_updated,
        }
        await self._session.flush()

        return AssistantTurnResponse(
            conversation_id=conv.id,
            conversation_title=conv.title,
            langgraph_thread_id=conv.langgraph_thread_id,
            job_id=conv.job_id,
            job_created=job_outcome.job_created,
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
            requirements_updated=job_outcome.requirements_updated,
            jd_drafted=job_outcome.jd_drafted,
            published=job_outcome.published,
            job_status=job_outcome.status,
            job_url=job_outcome.url,
        )
