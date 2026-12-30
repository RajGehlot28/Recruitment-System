from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, status

from agent_app.config import AgentSettings, get_agent_settings
from agent_app.flows.hr_assistant_flow import run_hr_assistant_flow
from agent_app.flows.jd_flow import run_jd_generation_flow
from agent_app.flows.matching_flow import run_matching_flow
from agent_app.flows.resume_extraction_flow import run_resume_extraction_flow
from agent_app.llm import AgentLLMProvider, build_agent_llm_provider
from agent_app.schemas import (
    AssistantTurnInput,
    AssistantTurnResult,
    JDGenerateInput,
    JDGenerateResult,
    MatchInput,
    MatchResult,
    ResumeExtractInput,
    ResumeExtractResult,
)


def verify_service_token(
    settings: Annotated[AgentSettings, Depends(get_agent_settings)],
    x_agent_token: str | None = Header(default=None),
) -> None:
    if not x_agent_token or x_agent_token != settings.agent_service_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid agent service token",
        )


def get_agent_llm(
    settings: Annotated[AgentSettings, Depends(get_agent_settings)],
) -> AgentLLMProvider:
    return build_agent_llm_provider(settings)


def create_agent_app() -> FastAPI:
    app = FastAPI(
        title="HireFlow Agent Backend",
        version="0.1.0",
        description="Dedicated LangGraph & Gemini orchestration service for HireFlow",
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "hireflow-agent-backend"}

    @app.post(
        "/agent/v1/assistant/turn",
        response_model=AssistantTurnResult,
        dependencies=[Depends(verify_service_token)],
    )
    async def assistant_turn(
        body: AssistantTurnInput,
        llm: Annotated[AgentLLMProvider, Depends(get_agent_llm)],
    ) -> AssistantTurnResult:
        return await run_hr_assistant_flow(llm, body)

    @app.post(
        "/agent/v1/jd/generate",
        response_model=JDGenerateResult,
        dependencies=[Depends(verify_service_token)],
    )
    async def jd_generate(
        body: JDGenerateInput,
        llm: Annotated[AgentLLMProvider, Depends(get_agent_llm)],
    ) -> JDGenerateResult:
        return await run_jd_generation_flow(llm, body)

    @app.post(
        "/agent/v1/resume/extract",
        response_model=ResumeExtractResult,
        dependencies=[Depends(verify_service_token)],
    )
    async def resume_extract(
        body: ResumeExtractInput,
        llm: Annotated[AgentLLMProvider, Depends(get_agent_llm)],
    ) -> ResumeExtractResult:
        return await run_resume_extraction_flow(llm, body)

    @app.post(
        "/agent/v1/match/assess",
        response_model=MatchResult,
        dependencies=[Depends(verify_service_token)],
    )
    async def match_assess(
        body: MatchInput,
        llm: Annotated[AgentLLMProvider, Depends(get_agent_llm)],
    ) -> MatchResult:
        return await run_matching_flow(llm, body)

    return app


app = create_agent_app()
