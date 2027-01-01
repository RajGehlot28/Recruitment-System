from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, status

from agent_app import observability, usage
from agent_app.config import AgentSettings, get_agent_settings
from agent_app.flows import (
    draft_flow,
    hiring_flows,
    hr_assistant_flow,
    live_judge_flow,
    matching_flow,
    resume_extraction_flow,
)
from agent_app.flows.draft_flow import run_draft_flow
from agent_app.flows.hr_assistant_flow import run_hr_assistant_flow
from agent_app.flows.jd_flow import run_jd_generation_flow
from agent_app.flows.judge_flow import run_judge_flow
from agent_app.flows.matching_flow import run_matching_flow
from agent_app.flows.resume_extraction_flow import run_resume_extraction_flow
from agent_app.llm import AgentLLMProvider, GeminiAgentLLMProvider, build_agent_llm_provider
from agent_app.schemas import (
    AssistantTurnInput,
    AssistantTurnResult,
    DraftInput,
    DraftResult,
    JDGenerateInput,
    JDGenerateResult,
    JudgeInput,
    JudgeResult,
    MatchInput,
    MatchResult,
    ResumeExtractInput,
    ResumeExtractResult,
    VersionsResult,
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

    observability.configure(get_agent_settings())

    @app.middleware("http")
    async def continue_trace(request, call_next):
        with observability.continued_from(dict(request.headers)):
            return await call_next(request)

    @app.middleware("http")
    async def report_token_usage(request, call_next):
        used = usage.start()
        response = await call_next(request)
        response.headers["x-llm-prompt-tokens"] = str(used["prompt"])
        response.headers["x-llm-completion-tokens"] = str(used["completion"])
        response.headers["x-llm-calls"] = str(used["calls"])
        return response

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

    @app.post(
        "/agent/v1/draft",
        response_model=DraftResult,
        dependencies=[Depends(verify_service_token)],
    )
    async def draft_message(
        body: DraftInput,
        llm: Annotated[AgentLLMProvider, Depends(get_agent_llm)],
    ) -> DraftResult:
        return await run_draft_flow(llm, body)

    def task(path: str, run, body_type: type, result_type: type) -> None:
        async def endpoint(
            body: body_type,  # type: ignore[valid-type]
            llm: Annotated[AgentLLMProvider, Depends(get_agent_llm)],
        ):
            return await run(llm, body)

        app.post(path, response_model=result_type, dependencies=[Depends(verify_service_token)])(
            endpoint
        )

    task("/agent/v1/search/resumes", hiring_flows.search_resumes, hiring_flows.SearchInput,
         hiring_flows.SearchResult)
    task("/agent/v1/email/replies", hiring_flows.summarise_replies, hiring_flows.RepliesInput,
         hiring_flows.RepliesSummary)
    task("/agent/v1/interview/kit", hiring_flows.interview_kit, hiring_flows.KitInput,
         hiring_flows.Kit)
    task("/agent/v1/interview/summary", hiring_flows.summarise_feedback,
         hiring_flows.SummaryInput, hiring_flows.Summary)
    task("/agent/v1/research", hiring_flows.research, hiring_flows.ResearchInput,
         hiring_flows.ResearchResult)

    @app.post(
        "/agent/v1/judge",
        response_model=JudgeResult,
        dependencies=[Depends(verify_service_token)],
    )
    async def judge(
        body: JudgeInput,
        llm: Annotated[AgentLLMProvider, Depends(get_agent_llm)],
        settings: Annotated[AgentSettings, Depends(get_agent_settings)],
    ) -> JudgeResult:
        if settings.llm_provider == "gemini" and settings.eval_judge_model:
            llm = GeminiAgentLLMProvider(settings.gemini_api_key, settings.eval_judge_model)
        graded = await run_judge_flow(llm, body)
        # Judges sometimes answer 0.8 or 0.3: use the nearest allowed score.
        score = 1.0 if graded.judge_score >= 0.75 else 0.5 if graded.judge_score >= 0.25 else 0.0
        return JudgeResult(score=score, reason=graded.reason[:400], model=llm.model_name)

    @app.post(
        "/agent/v1/judge/live",
        response_model=live_judge_flow.LiveJudgement,
        dependencies=[Depends(verify_service_token)],
    )
    async def judge_live(
        body: live_judge_flow.LiveJudgeInput,
        llm: Annotated[AgentLLMProvider, Depends(get_agent_llm)],
        settings: Annotated[AgentSettings, Depends(get_agent_settings)],
    ) -> live_judge_flow.LiveJudgement:
        if settings.llm_provider == "gemini" and settings.eval_judge_model:
            llm = GeminiAgentLLMProvider(settings.gemini_api_key, settings.eval_judge_model)
        return await live_judge_flow.run_live_judge(llm, body)

    @app.post(
        "/agent/v1/versions",
        response_model=VersionsResult,
        dependencies=[Depends(verify_service_token)],
    )
    async def versions(
        llm: Annotated[AgentLLMProvider, Depends(get_agent_llm)],
    ) -> VersionsResult:
        return VersionsResult(
            model=llm.model_name,
            prompts={
                "matching": matching_flow.PROMPT_VERSION,
                "extraction": resume_extraction_flow.PROMPT_VERSION,
                "routing": hr_assistant_flow.PROMPT_VERSION,
                "draft": draft_flow.PROMPT_VERSION,
                "hiring": hiring_flows.PROMPT_VERSION,
            },
        )

    return app


app = create_agent_app()
