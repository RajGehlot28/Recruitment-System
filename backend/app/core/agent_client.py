import sys
from abc import ABC, abstractmethod
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from pydantic import BaseModel, Field, field_validator

from app.core import tracing, usage
from app.core.config import Settings
from app.core.tenancy import UserContext


class AgentError(RuntimeError):
    """The agent backend could not produce a result."""


def unescape_line_breaks(text: str | None) -> str | None:
    """Models sometimes return line breaks as the two characters "\\n"."""
    if not text or text.count("\\n") <= text.count("\n"):
        return text
    return text.replace("\\r\\n", "\n").replace("\\n", "\n")


class ProposedJobDTO(BaseModel):
    title: str
    department: str = "Engineering"
    location: str = "Jaipur"
    employment_type: str = "Full-time"


class ProposedRequirementsDTO(BaseModel):
    change_note: str = "Updated via HR Assistant"
    summary: str = ""
    must_have_skills: list[str] = Field(default_factory=list)
    nice_to_have_skills: list[str] = Field(default_factory=list)
    experience_years: int | None = None
    location: str = "Jaipur"
    compensation_range: str | None = None
    responsibilities: list[str] = Field(default_factory=list)


class AgentAssistantTurnDTO(BaseModel):
    assistant_reply: str
    suggested_thread_title: str | None = None
    should_create_job: bool = False
    proposed_job: ProposedJobDTO | None = None
    should_update_requirements: bool = False
    proposed_requirements: ProposedRequirementsDTO | None = None
    should_generate_jd: bool = False
    proposed_jd_title: str | None = None
    proposed_jd_markdown: str | None = None
    should_publish_job: bool = False
    desired_job_status: str | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    continue_after_tools: bool = False

    _fix_jd = field_validator("proposed_jd_markdown")(unescape_line_breaks)


class AgentJDResultDTO(BaseModel):
    title: str
    content_markdown: str

    _fix_content = field_validator("content_markdown")(unescape_line_breaks)


class AgentResumeResultDTO(BaseModel):
    summary: str = ""
    skills: list[str] = Field(default_factory=list)
    years_of_experience: float | None = None
    education: list[str] = Field(default_factory=list)
    recent_roles: list[str] = Field(default_factory=list)


class AgentAssessmentDTO(BaseModel):
    requirement_id: str
    verdict: str
    quote: str = ""


class AgentMatchResultDTO(BaseModel):
    assessments: list[AgentAssessmentDTO] = Field(default_factory=list)
    model: str
    prompt_version: str


class AgentDraftDTO(BaseModel):
    subject: str
    body: str
    model: str
    prompt_version: str

    _fix_body = field_validator("body")(unescape_line_breaks)


class AgentLiveJudgeDTO(BaseModel):
    relevance: float
    groundedness: float | None = None
    context_sufficiency: float | None = None
    reason: str


class AgentVersionsDTO(BaseModel):
    model: str
    prompts: dict[str, str]


class AgentJudgeDTO(BaseModel):
    score: float
    reason: str
    model: str


class AgentClient(ABC):
    """SOLID interface bridging HireFlow API/Worker to the dedicated Agent Backend."""

    @abstractmethod
    async def run_assistant_turn(
        self,
        *,
        actor: UserContext,
        conversation_id: UUID,
        langgraph_thread_id: str,
        user_message: str,
        history: list[dict[str, str]],
        job_context: dict[str, Any] | None,
        retrieved_jobs: list[dict[str, Any]],
        workspace: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        current_date: str = "",
        tool_results: list[str] | None = None,
    ) -> AgentAssistantTurnDTO:
        """Execute one LangGraph assistant turn."""

    @abstractmethod
    async def generate_jd(
        self,
        *,
        actor: UserContext,
        job_title: str,
        department: str,
        location: str,
        employment_type: str,
        latest_requirements: dict[str, Any],
        extra_instructions: str | None = None,
    ) -> AgentJDResultDTO:
        """Generate the latest Job Description via the Agent Backend JD flow."""

    @abstractmethod
    async def extract_resume(
        self,
        *,
        organization_id: UUID,
        document_id: UUID,
        extracted_text: str,
    ) -> AgentResumeResultDTO:
        """Extract structured candidate data from untrusted resume text."""


    @abstractmethod
    async def assess_match(
        self,
        *,
        organization_id: UUID,
        requirements: list[dict[str, str]],
        resume_text: str,
    ) -> AgentMatchResultDTO:
        """Check untrusted resume text against requirements, quoting evidence."""


    @abstractmethod
    async def draft_message(
        self, *, kind: str, job_title: str, organization_name: str, strengths: list[str]
    ) -> AgentDraftDTO:
        """Write a candidate message without any personal data."""

    @abstractmethod
    async def interview_kit(self, *, job_title: str, requirements: dict) -> dict:
        """Questions, rubric and assignment for a job."""

    @abstractmethod
    async def summarise_feedback(
        self, *, job_title: str, rating: int, recommendation: str, notes: str
    ) -> str:
        """A short summary of an interviewer's notes."""

    @abstractmethod
    async def research(self, *, query: str) -> dict:
        """A web-grounded answer with its sources."""

    @abstractmethod
    async def judge(self, payload: dict) -> AgentJudgeDTO:
        """Grade one chatbot answer."""

    @abstractmethod
    async def judge_live(self, payload: dict) -> AgentLiveJudgeDTO:
        """Score a live answer against the records it was drawn from."""

    @abstractmethod
    async def versions(self) -> AgentVersionsDTO:
        """The configured model and the version of each prompt."""


class _BaseAgentClient(AgentClient):
    """Shared request/response serialization for HTTP and embedded Agent Backend clients."""

    async def judge_live(self, payload: dict) -> AgentLiveJudgeDTO:
        return AgentLiveJudgeDTO.model_validate(
            await self._post("/agent/v1/judge/live", payload)
        )

    async def summarise_replies(self, *, question: str, emails: list[dict]) -> str:
        data = await self._post(
            "/agent/v1/email/replies", {"question": question, "emails": emails}
        )
        return str(data.get("reply_summary", ""))

    async def search_resumes(self, *, query: str, documents: list[dict]) -> list[dict]:
        """The documents that satisfy the search, each with a quoted passage."""
        data = await self._post(
            "/agent/v1/search/resumes", {"query": query, "documents": documents}
        )
        return data.get("matches") or []

    @abstractmethod
    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Transport hook implemented by subclasses."""

    @staticmethod
    def _actor_payload(actor: UserContext) -> dict[str, Any]:
        return {
            "organization_id": str(actor.organization_id),
            "user_id": str(actor.user_id),
            "full_name": actor.full_name,
            "roles": sorted(r.value for r in actor.roles),
        }

    async def run_assistant_turn(
        self,
        *,
        actor: UserContext,
        conversation_id: UUID,
        langgraph_thread_id: str,
        user_message: str,
        history: list[dict[str, str]],
        job_context: dict[str, Any] | None,
        retrieved_jobs: list[dict[str, Any]],
        workspace: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        current_date: str = "",
        tool_results: list[str] | None = None,
    ) -> AgentAssistantTurnDTO:
        data = await self._post(
            "/agent/v1/assistant/turn",
            {
                "actor": self._actor_payload(actor),
                "conversation_id": str(conversation_id),
                "langgraph_thread_id": langgraph_thread_id,
                "user_message": user_message,
                "history": history,
                "job_context": job_context,
                "retrieved_jobs": retrieved_jobs,
                "workspace": workspace,
                "tools": tools or [],
                "current_date": current_date,
                "tool_results": tool_results or [],
            },
        )
        return AgentAssistantTurnDTO.model_validate(data)

    async def generate_jd(
        self,
        *,
        actor: UserContext,
        job_title: str,
        department: str,
        location: str,
        employment_type: str,
        latest_requirements: dict[str, Any],
        extra_instructions: str | None = None,
    ) -> AgentJDResultDTO:
        data = await self._post(
            "/agent/v1/jd/generate",
            {
                "actor": self._actor_payload(actor),
                "job_title": job_title,
                "department": department,
                "location": location,
                "employment_type": employment_type,
                "latest_requirements": latest_requirements,
                "extra_instructions": extra_instructions,
            },
        )
        return AgentJDResultDTO.model_validate(data)

    async def extract_resume(
        self,
        *,
        organization_id: UUID,
        document_id: UUID,
        extracted_text: str,
    ) -> AgentResumeResultDTO:
        data = await self._post(
            "/agent/v1/resume/extract",
            {
                "organization_id": str(organization_id),
                "document_id": str(document_id),
                "extracted_text": extracted_text,
            },
        )
        return AgentResumeResultDTO.model_validate(data)


    async def assess_match(
        self,
        *,
        organization_id: UUID,
        requirements: list[dict[str, str]],
        resume_text: str,
    ) -> AgentMatchResultDTO:
        data = await self._post(
            "/agent/v1/match/assess",
            {
                "organization_id": str(organization_id),
                "requirements": requirements,
                "resume_text": resume_text,
            },
        )
        return AgentMatchResultDTO.model_validate(data)


    async def draft_message(
        self, *, kind: str, job_title: str, organization_name: str, strengths: list[str]
    ) -> AgentDraftDTO:
        data = await self._post(
            "/agent/v1/draft",
            {
                "kind": kind,
                "job_title": job_title,
                "organization_name": organization_name,
                "strengths": strengths,
            },
        )
        return AgentDraftDTO.model_validate(data)

    async def interview_kit(self, *, job_title: str, requirements: dict) -> dict:
        return await self._post(
            "/agent/v1/interview/kit", {"job_title": job_title, "requirements": requirements}
        )

    async def summarise_feedback(
        self, *, job_title: str, rating: int, recommendation: str, notes: str
    ) -> str:
        data = await self._post(
            "/agent/v1/interview/summary",
            {
                "job_title": job_title,
                "rating": rating,
                "recommendation": recommendation,
                "notes": notes,
            },
        )
        return str(data["feedback_summary"])[:1500]

    async def research(self, *, query: str) -> dict:
        return await self._post("/agent/v1/research", {"query": query})

    async def judge(self, payload: dict) -> AgentJudgeDTO:
        return AgentJudgeDTO.model_validate(await self._post("/agent/v1/judge", payload))

    async def versions(self) -> AgentVersionsDTO:
        return AgentVersionsDTO.model_validate(await self._post("/agent/v1/versions", {}))


class HttpAgentClient(_BaseAgentClient):
    """Calls the standalone agent_backend FastAPI service over HTTP."""

    def __init__(self, base_url: str, service_token: str) -> None:
        self._base_url = base_url.rstrip("/")
        # One client per process so the connection is reused between calls.
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=60.0,
            headers={"X-Agent-Token": service_token},
        )

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = await self._client.post(path, json=payload, headers=tracing.outgoing_headers())
            usage.add_from(resp)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text[:300]
            raise AgentError(
                f"Agent Backend returned {exc.response.status_code}: {detail}"
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise AgentError(
                f"Cannot reach Agent Backend at {self._base_url}: {type(exc).__name__}"
            ) from exc


class EmbeddedAgentClient(_BaseAgentClient):
    """Executes agent_backend's ASGI app via httpx ASGITransport for single-process runs."""

    def __init__(self, settings: Settings) -> None:
        agent_root = Path(__file__).resolve().parents[3] / "agent_backend"
        if str(agent_root) not in sys.path:
            sys.path.insert(0, str(agent_root))

        from agent_app.config import AgentSettings, get_agent_settings
        from agent_app.llm import build_agent_llm_provider
        from agent_app.main import create_agent_app, get_agent_llm

        agent_settings = AgentSettings(
            app_env=settings.app_env,
            agent_service_token=settings.agent_service_token,
            llm_provider=settings.llm_provider,
            gemini_api_key=settings.gemini_api_key,
            gemini_chat_model=settings.gemini_chat_model,
            eval_judge_model=settings.eval_judge_model,
        )
        self._app = create_agent_app()
        self._app.dependency_overrides[get_agent_settings] = lambda: agent_settings
        self._app.dependency_overrides[get_agent_llm] = lambda: build_agent_llm_provider(
            agent_settings
        )
        self._headers = {"X-Agent-Token": settings.agent_service_token}

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        transport = httpx.ASGITransport(app=self._app)
        async with httpx.AsyncClient(transport=transport, base_url="http://agent-embedded") as c:
            resp = await c.post(path, json=payload, headers=self._headers)
            usage.add_from(resp)
            resp.raise_for_status()
            return resp.json()


@lru_cache(maxsize=4)
def _shared_http_client(base_url: str, service_token: str) -> HttpAgentClient:
    return HttpAgentClient(base_url, service_token)


def build_agent_client(settings: Settings) -> AgentClient:
    if settings.agent_backend_mode == "embedded":
        return EmbeddedAgentClient(settings)
    return _shared_http_client(settings.agent_backend_url, settings.agent_service_token)
