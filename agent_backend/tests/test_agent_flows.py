from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from agent_app.config import AgentSettings, get_agent_settings
from agent_app.flows.hr_assistant_flow import AssistantDecision
from agent_app.llm import GeminiAgentLLMProvider, MockAgentLLMProvider
from agent_app.main import create_agent_app, get_agent_llm


@pytest.mark.asyncio
async def test_agent_backend_assistant_jd_and_resume_flows() -> None:
    settings = AgentSettings(app_env="test", llm_provider="mock", agent_service_token="test-tok")
    app = create_agent_app()
    app.dependency_overrides[get_agent_settings] = lambda: settings
    app.dependency_overrides[get_agent_llm] = lambda: MockAgentLLMProvider()

    headers = {"X-Agent-Token": "test-tok"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://agent") as client:
        unauth = await client.post(
            "/agent/v1/jd/generate",
            json={
                "actor": {
                    "organization_id": str(uuid4()),
                    "user_id": str(uuid4()),
                    "full_name": "Recruiter",
                    "roles": ["recruiter"],
                },
                "job_title": "Backend Engineer",
                "department": "Engineering",
                "location": "Jaipur",
                "employment_type": "Full-time",
            },
        )
        assert unauth.status_code == 401

        turn = await client.post(
            "/agent/v1/assistant/turn",
            headers=headers,
            json={
                "actor": {
                    "organization_id": str(uuid4()),
                    "user_id": str(uuid4()),
                    "full_name": "Rita Recruiter",
                    "roles": ["recruiter"],
                },
                "conversation_id": str(uuid4()),
                "langgraph_thread_id": "thread-1",
                "user_message": "We need Python and FastAPI skills; please draft job description.",
                "job_context": {"id": str(uuid4()), "title": "Python Engineer"},
                "retrieved_jobs": [],
            },
        )
        assert turn.status_code == 200
        turn_data = turn.json()
        assert turn_data["should_update_requirements"] is True
        assert turn_data["should_generate_jd"] is True
        assert "Python" in turn_data["proposed_requirements"]["must_have_skills"]

        ext = await client.post(
            "/agent/v1/resume/extract",
            headers=headers,
            json={
                "organization_id": str(uuid4()),
                "document_id": str(uuid4()),
                "extracted_text": "Jane Doe - Python, FastAPI, PostgreSQL developer",
            },
        )
        assert ext.status_code == 200
        assert "Python" in ext.json()["skills"]


def test_agent_gemini_requires_api_key() -> None:
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        GeminiAgentLLMProvider(
            api_key="",
            chat_model="gemini-3.5-flash-lite",
        )


def test_assistant_can_only_propose_allowlisted_actions() -> None:
    """Whatever a model or a pasted document says, nothing else can be requested."""
    with pytest.raises(ValidationError):
        AssistantDecision(assistant_reply="ok", desired_job_status="published")
    decision = AssistantDecision.model_validate(
        {"assistant_reply": "ok", "delete_candidates": True, "send_email": True}
    )
    assert not hasattr(decision, "delete_candidates") and not hasattr(decision, "send_email")
