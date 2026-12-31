from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from agent_app.llm import AgentLLMProvider
from agent_app.schemas import JDGenerateInput, JDGenerateResult


class JDFlowState(TypedDict):
    input: dict[str, Any]
    result: dict[str, Any]


def build_jd_generation_flow(llm: AgentLLMProvider):
    """LangGraph flow for drafting the latest Job Description from campaign requirements."""

    async def draft_jd_node(state: JDFlowState) -> dict[str, Any]:
        payload = JDGenerateInput.model_validate(state["input"])
        system_prompt = (
            "You are an expert HR Job Description writer for HireFlow. "
            "Produce a clear, inclusive, structured markdown Job Description based strictly on "
            "the approved job metadata and structured requirements."
        )
        user_prompt = (
            f"Job Title: {payload.job_title}\n"
            f"Department: {payload.department}\n"
            f"Location: {payload.location}\n"
            f"Employment Type: {payload.employment_type}\n"
            f"Latest Requirements: {payload.latest_requirements}\n"
            f"Additional Instructions: {payload.extra_instructions or 'None'}"
        )
        generated = await llm.generate_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_schema=JDGenerateResult,
            temperature=0.2,
        )
        if not generated.title.strip():
            generated.title = payload.job_title
        return {"result": generated.model_dump()}

    builder = StateGraph(JDFlowState)
    builder.add_node("draft_jd", draft_jd_node)
    builder.add_edge(START, "draft_jd")
    builder.add_edge("draft_jd", END)
    return builder.compile()


async def run_jd_generation_flow(
    llm: AgentLLMProvider, payload: JDGenerateInput
) -> JDGenerateResult:
    graph = build_jd_generation_flow(llm)
    out = await graph.ainvoke({"input": payload.model_dump(mode="json"), "result": {}})
    return JDGenerateResult.model_validate(out["result"])
