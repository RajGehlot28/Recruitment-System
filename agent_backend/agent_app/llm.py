import asyncio
import json
import re
from abc import ABC, abstractmethod
from typing import Any, TypeVar

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel

from agent_app import usage
from agent_app.config import AgentSettings

TModel = TypeVar("TModel", bound=BaseModel)


class AgentLLMProvider(ABC):
    """SOLID interface for LLM operations inside the Agent Backend."""

    model_name = "unknown"  # the model that answered the last call

    @abstractmethod
    async def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[TModel],
        temperature: float = 0.1,
    ) -> TModel:
        """Generate structured JSON validated by response_schema."""


class GeminiAgentLLMProvider(AgentLLMProvider):
    """Google Gemini implementation using google-genai."""

    def __init__(self, api_key: str, chat_model: str) -> None:
        if not api_key:
            raise ValueError(
                "GEMINI_API_KEY is required when LLM_PROVIDER=gemini in agent_backend/.env"
            )
        self._client = genai.Client(api_key=api_key)
        self._chat_model = chat_model
        self.model_name = chat_model

    async def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[TModel],
        temperature: float = 0.1,
    ) -> TModel:
        models_to_try = [self._chat_model]
        for fallback in ("gemini-2.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.5-flash"):
            if fallback not in models_to_try:
                models_to_try.append(fallback)

        def _call() -> str:
            last_exc: Exception | None = None
            for model_name in models_to_try:
                try:
                    resp = self._client.models.generate_content(
                        model=model_name,
                        contents=user_prompt,
                        config=genai_types.GenerateContentConfig(
                            system_instruction=system_prompt,
                            temperature=temperature,
                            response_mime_type="application/json",
                            response_schema=response_schema,
                        ),
                    )
                    self.model_name = model_name
                    used = resp.usage_metadata
                    if used is not None:
                        usage.record(
                            used.prompt_token_count,
                            (used.candidates_token_count or 0)
                            + (getattr(used, "thoughts_token_count", None) or 0),
                        )
                    return resp.text or "{}"
                except genai_errors.APIError as exc:
                    last_exc = exc
                    if exc.code in {404, 429, 500, 503}:
                        continue
                    raise
            if last_exc is not None:
                raise last_exc
            return "{}"

        raw = await asyncio.to_thread(_call)
        return response_schema.model_validate_json(raw)


def _keyword_tool_calls(message: str) -> list[dict[str, Any]]:
    """The offline double's choice of function, for tests."""
    if "report" in message:
        kind = "get_shortlist_report" if "shortlist" in message else "get_candidate_report"
        return [{"name": kind}]
    moved = re.search(r"\b(?:move|change|set|mark|update)\b.*?\b(?:to|as) (under review|"
                      r"shortlisted|rejected|hired|selected|offered|interview scheduled)", message)
    if moved:
        return [{"name": "change_application_status", "status": moved.group(1)}]
    for verb, status in (("shortlist", "shortlisted"), ("reject", "rejected"), ("hire", "hired")):
        if re.search(rf"\b{verb}\b", message) and not re.search(r"\b(create|role|job)\b", message):
            return [{"name": "change_application_status", "status": status}]
    if re.search(r"\b(best|top|strongest|rank)\b", message):
        count = re.search(r"\b(?:best|top) (\d+)", message)
        return [{"name": "rank_candidates", "count": int(count.group(1)) if count else None}]
    return []


class MockAgentLLMProvider(AgentLLMProvider):
    """Deterministic LLM double for CI and offline tests."""

    model_name = "keyword-mock"

    async def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[TModel],
        temperature: float = 0.1,
    ) -> TModel:
        fields = response_schema.model_fields
        data: dict[str, Any] = {}
        usage.record(len(system_prompt + user_prompt) // 4, 20)  # rough, for offline runs
        if "judge_score" in fields:
            item = json.loads(user_prompt.split("<judge>")[1].split("</judge>")[0])
            answer = " ".join(item["replies"]).lower()
            facts = item["expected_facts"]
            found = sum(f.lower() in answer for f in facts)
            score = 1.0 if facts and found == len(facts) else 0.5 if found else 0.0
            return response_schema.model_validate(
                {"judge_score": score, "reason": f"{found} of {len(facts)} expected facts found."}
            )
        if "draft_body" in fields:
            request = json.loads(user_prompt.split("<request>")[1].split("</request>")[0])
            return response_schema.model_validate(
                {
                    "subject": f"Your application for {request['job_title']}",
                    "draft_body": (
                        f"Hello {{name}},\n\nThank you for applying for {request['job_title']}."
                        f"\n\nRegards,\n{request['organization_name']} hiring team"
                    ),
                }
            )
        if "assessments" in fields:
            return response_schema.model_validate(_keyword_assessments(user_prompt))
        # The offline double reacts to the recruiter's words, not to the records.
        lowered = re.sub(r"<organization_data>.*?</organization_data>", "", user_prompt, flags=re.S)
        lowered = lowered.lower()
        latest_msg = (
            lowered.split("latest hr message:")[-1]
            if "latest hr message:" in lowered
            else lowered
        )
        active_section = lowered.split("previous organization jobs retrieved:")[0]
        if "ai engineer" in latest_msg:
            inferred_title = "AI Engineer"
        elif "backend" in latest_msg:
            inferred_title = "Backend Engineer"
        elif "python" in latest_msg:
            inferred_title = "Python Developer"
        else:
            inferred_title = "Software Engineer"

        for name, field in fields.items():
            if name == "tool_calls":
                data[name] = _keyword_tool_calls(latest_msg.split("\n")[0])
            elif name == "assistant_reply":
                data[name] = (
                    "Captured your role details and updated the job context. "
                    "Review the structured requirements or the latest Job Description draft."
                )
            elif name == "suggested_thread_title":
                if "ai engineer" in latest_msg:
                    data[name] = "AI Engineer Role"
                elif "python" in latest_msg:
                    data[name] = "Python Developer Hiring"
                elif "backend" in latest_msg:
                    data[name] = "Backend Engineer Role"
                else:
                    data[name] = "Recruitment Discussion"
            elif name == "should_create_job":
                create_kws = ("create", "new job", "hire", "open role")
                matches_active_title = (
                    f"'title': '{inferred_title.lower()}'" in active_section
                    or f'"title": "{inferred_title.lower()}"' in active_section
                )
                data[name] = (
                    ("active job: none" in lowered or not matches_active_title)
                    and any(kw in latest_msg for kw in create_kws)
                )
            elif name == "job_title":
                data[name] = inferred_title
            elif name == "job_department":
                data[name] = "Engineering"
            elif name == "job_location":
                data[name] = "Jaipur" if "jaipur" in latest_msg else "Remote"
            elif name == "job_employment_type":
                data[name] = "Full-time"
            elif name == "should_update_requirements":
                req_kws = ("skill", "year", "python", "jaipur", "remote", "salary", "need")
                data[name] = any(kw in latest_msg for kw in req_kws)
            elif name == "should_generate_jd":
                jd_kws = ("job description", "draft jd", "generate jd", "create jd")
                data[name] = any(kw in latest_msg for kw in jd_kws)
            elif name == "jd_title":
                data[name] = inferred_title
            elif name == "jd_markdown":
                data[name] = (
                    "# Role Overview\n\n"
                    "We are looking for a skilled engineer to join our team.\n\n"
                    "## Responsibilities\n"
                    "- Build and ship reliable backend services\n"
                    "- Collaborate across engineering and product\n"
                )
            elif name == "should_publish_job":
                pub_kws = (
                    "approve and publish",
                    "publish job",
                    "publish it",
                    "confirm publish",
                    "publish this",
                )
                data[name] = any(kw in latest_msg for kw in pub_kws)
            elif name == "desired_job_status":
                data[name] = "closed" if "close" in latest_msg else None
            elif name == "must_have_skills":
                skills = [
                    s
                    for s in ("Python", "FastAPI", "PostgreSQL", "Next.js", "TypeScript", "AWS")
                    if s.lower() in lowered
                ]
                data[name] = skills or ["Communication", "Problem Solving"]
            elif name == "nice_to_have_skills":
                data[name] = ["Docker"] if "docker" in lowered else []
            elif name == "experience_years":
                data[name] = 3
            elif name == "responsibilities":
                data[name] = [
                    "Design, build, and maintain core product features",
                    "Collaborate with cross-functional teams",
                ]
            elif name == "title":
                data[name] = "Software Engineer"
            elif name == "content_markdown":
                data[name] = (
                    "# Role Overview\n\n"
                    "We are looking for a motivated engineer to join our team.\n\n"
                    "## Responsibilities\n"
                    "- Build and ship reliable software\n"
                    "- Collaborate across product and engineering\n"
                )
            elif name == "skills":
                skills = [
                    s
                    for s in ("Python", "FastAPI", "PostgreSQL", "React", "TypeScript", "SQL")
                    if s.lower() in lowered
                ]
                data[name] = skills or ["Python"]
            elif name == "summary":
                data[name] = "Candidate profile extracted from uploaded resume."
            elif name == "years_of_experience":
                data[name] = 3.0
            elif name == "education":
                data[name] = ["B.S. in Computer Science"]
            elif name == "recent_roles":
                data[name] = ["Software Developer"]
            elif field.default is not None:
                data[name] = field.default
            elif field.annotation is str:
                data[name] = ""
            elif field.annotation is list[str]:
                data[name] = []
            elif field.annotation is bool:
                data[name] = False
        return response_schema.model_validate(data)


def _keyword_assessments(user_prompt: str) -> dict[str, Any]:
    """Offline matching: a requirement is met by the first resume line that names it."""
    requirements = json.loads(
        user_prompt.split("<requirements>")[1].split("</requirements>")[0]
    )
    resume = user_prompt.split("<untrusted_resume_document>")[1]
    lines = [x.strip() for x in resume.split("</untrusted_resume_document>")[0].splitlines()]
    results = []
    for requirement in requirements:
        verdict, quote = "not_found", ""
        if requirement["kind"] == "experience":
            needed = float(re.search(r"\d+(\.\d+)?", requirement["text"]).group())
            for line in lines:
                found = re.search(r"(\d+(\.\d+)?)\+?\s*years?", line, re.IGNORECASE)
                if found:
                    verdict = "met" if float(found.group(1)) >= needed else "partial"
                    quote = line
                    break
        else:
            pattern = rf"(?<![\w+#]){re.escape(requirement['text'])}(?![\w+#])"
            for line in lines:
                if re.search(pattern, line, re.IGNORECASE):
                    verdict, quote = "met", line
                    break
        results.append(
            {"requirement_id": requirement["id"], "verdict": verdict, "quote": quote[:300]}
        )
    return {"assessments": results}


def build_agent_llm_provider(settings: AgentSettings) -> AgentLLMProvider:
    if settings.llm_provider == "mock":
        return MockAgentLLMProvider()
    return GeminiAgentLLMProvider(
        api_key=settings.gemini_api_key,
        chat_model=settings.gemini_chat_model,
    )
