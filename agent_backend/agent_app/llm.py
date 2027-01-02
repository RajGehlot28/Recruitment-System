import asyncio
import json
import logging
import re
from abc import ABC, abstractmethod
from typing import Any, TypeVar

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel

from agent_app import observability, usage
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

    @abstractmethod
    async def search_web(
        self, *, system_prompt: str, query: str
    ) -> tuple[str, list[tuple[str, str]]]:
        """An answer grounded in web pages, with (title, url) of each source."""

    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]:
        """One vector per text, or an empty list when embeddings are not available."""


_FALLBACK_MODELS = ("gemini-2.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.5-flash")
_RETRY_WITH_ANOTHER_MODEL = frozenset({404, 429, 500, 503})
_EMBEDDING_MODEL = "gemini-embedding-001"
logger = logging.getLogger(__name__)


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

    def _models(self) -> list[str]:
        """The configured model first, then the fallbacks."""
        return list(dict.fromkeys((self._chat_model, *_FALLBACK_MODELS)))

    async def embed(self, texts: list[str]) -> list[list[float]]:
        def _call():
            return self._client.models.embed_content(model=_EMBEDDING_MODEL, contents=texts)

        try:
            with observability.generation("llm.Embedding") as span:
                span.set_attribute("gen_ai.request.model", _EMBEDDING_MODEL)
                observability.record_prompt_size(span, sum(len(t) for t in texts))
                resp = await asyncio.to_thread(_call)
                span.set_attribute(
                    "langfuse.observation.output", f"{len(resp.embeddings or [])} vectors"
                )
        except genai_errors.APIError as exc:
            logger.warning("Embeddings unavailable: %s", exc.code)
            return []
        return [list(item.values) for item in resp.embeddings or []]

    async def search_web(
        self, *, system_prompt: str, query: str
    ) -> tuple[str, list[tuple[str, str]]]:
        config = genai_types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=0.2,
            tools=[genai_types.Tool(google_search=genai_types.GoogleSearch())],
        )

        def _call():
            # Search limits are counted per model, so another model may still have room.
            last_exc: genai_errors.APIError | None = None
            for model_name in self._models():
                try:
                    found = self._client.models.generate_content(
                        model=model_name, contents=query, config=config
                    )
                    return model_name, found
                except genai_errors.APIError as exc:
                    if exc.code not in _RETRY_WITH_ANOTHER_MODEL:
                        raise
                    last_exc = exc
            raise last_exc

        with observability.generation("llm.WebSearch") as span:
            observability.record_text(span, "input", query)
            try:
                model_name, resp = await asyncio.to_thread(_call)
            except genai_errors.APIError as exc:
                span.set_attribute(
                    "langfuse.observation.output",
                    f"Search failed: the model API returned error {exc.code}.",
                )
                raise
            used = resp.usage_metadata
            prompt = (used.prompt_token_count or 0) if used else 0
            completion = (
                (used.candidates_token_count or 0)
                + (getattr(used, "thoughts_token_count", None) or 0)
            ) if used else 0
            usage.record(prompt, completion)
            observability.record_model(span, model_name, prompt, completion)
            observability.record_text(span, "output", resp.text or "")
        grounding = resp.candidates[0].grounding_metadata if resp.candidates else None
        sources = [
            (chunk.web.title or chunk.web.uri, chunk.web.uri)
            for chunk in (getattr(grounding, "grounding_chunks", None) or [])
            if chunk.web and chunk.web.uri
        ]
        return resp.text or "", sources

    async def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[TModel],
        temperature: float = 0.1,
    ) -> TModel:
        models_to_try = self._models()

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
                    if exc.code in _RETRY_WITH_ANOTHER_MODEL:
                        continue
                    raise
            if last_exc is not None:
                raise last_exc
            return "{}"

        with observability.generation(f"llm.{response_schema.__name__}") as span:
            before = dict(usage.current() or {})
            raw = await asyncio.to_thread(_call)
            after = usage.current() or {}
            observability.record_model(
                span,
                self.model_name,
                after.get("prompt", 0) - before.get("prompt", 0),
                after.get("completion", 0) - before.get("completion", 0),
            )
            observability.record_prompt_size(span, len(system_prompt) + len(user_prompt))
            observability.record_text(span, "output", raw)
        return response_schema.model_validate_json(raw)


def _keyword_hiring_calls(message: str) -> list[dict[str, Any]]:
    """Version 3 functions. Arguments are read from simple, fixed phrasings."""
    with_who = re.search(r"\bwith ([a-z]+(?: [a-z]+)?)", message)
    if re.search(r"\bschedule\b.*\binterview\b", message) and "move" not in message:
        return [{
            "name": "schedule_interview",
            "start_times": [
                t.upper() for t in re.findall(r"\d{4}-\d{2}-\d{2}t\d{2}:\d{2}", message)
            ],
            "interviewer": with_who.group(1) if with_who else "",
        }]
    if "cancel" in message and "interview" in message:
        return [{"name": "cancel_interview"}]
    offer = re.search(r"prepare an offer.*?at (.+?) starting (\d{4}-\d{2}-\d{2})", message)
    if offer:
        return [{"name": "prepare_offer", "salary": offer.group(1), "start_date": offer.group(2)}]
    mail = re.search(r"send .*?email.*?saying (.+)", message)
    if mail:
        return [{"name": "send_email", "subject": "Your application", "body": mail.group(1)}]
    if "interview kit" in message or "interview questions" in message:
        return [{"name": "interview_kit"}]
    if "final report" in message:
        return [{"name": "get_final_report"}]
    looked = re.search(r"search resumes for (.+)", message)
    if looked:
        return [{"name": "search_resumes", "query": looked.group(1)}]
    if re.search(r"\brepl(y|ies|ied)\b", message):
        return [{"name": "read_replies"}]
    if "hiring analytics" in message:
        return [{"name": "hiring_analytics"}]
    if message.startswith("research "):
        return [{"name": "research_web", "query": message[9:]}]
    if message.startswith("remember "):
        return [{"name": "remember", "body": message[9:]}]
    years = re.search(r"more than (\d+) years", message)
    if years:
        return [{"name": "filter_applicants", "more_than_years": int(years.group(1))}]
    return []


def _rank_then_shortlist(count: int, prompt: str) -> list[dict[str, Any]]:
    """Offline double of a two-step request: rank, then act on the names that came back."""
    if "function results:" not in prompt:
        return [{"name": "rank_candidates", "count": count}]
    results = prompt.split("function results:")[1].split("latest hr message:")[0]
    names = re.findall(r"\*\*([^*]+)\*\*", results)
    # The first bold text is the job title.
    return [{
        "name": "change_application_status",
        "status": "shortlisted",
        "candidate_names": names[1 : count + 1],
    }]


def _keyword_tool_calls(message: str) -> list[dict[str, Any]]:
    """The offline double's choice of function, for tests."""
    named = _keyword_hiring_calls(message.strip())
    if named:
        return named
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

    async def embed(self, texts: list[str]) -> list[list[float]]:
        usage.record(sum(len(t) for t in texts) // 4, 0)
        vectors = []
        for text in texts:
            vector = [0.0] * 64
            for word in re.findall(r"[a-z]{3,}", text.lower()):
                vector[sum(word.encode()) % 64] += 1.0
            vectors.append(vector)
        return vectors

    async def search_web(
        self, *, system_prompt: str, query: str
    ) -> tuple[str, list[tuple[str, str]]]:
        usage.record(len(system_prompt + query) // 4, 20)
        return f"Offline research note about: {query}", [("Example source", "https://example.com/")]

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
        if "questions" in fields:
            return response_schema.model_validate(
                {
                    "questions": [
                        {
                            "skill": "Python",
                            "question": "Describe a service you built.",
                            "good_answer": "Explains the design and trade-offs.",
                        }
                    ],
                    "rubric": [
                        {"criterion": "Depth", "strong": "Explains why", "weak": "Only names tools"}
                    ],
                    "assignment": "Build a small API with tests.",
                }
            )
        if "feedback_summary" in fields:
            return response_schema.model_validate(
                {"feedback_summary": "Offline summary of the interviewer's notes."}
            )
        if "relevance" in fields:
            return response_schema.model_validate(
                {"relevance": 1, "groundedness": 1, "context_sufficiency": 1, "reason": "mock"}
            )
        if "reply_summary" in fields:
            item = json.loads(user_prompt.split("<data>")[1].split("</data>")[0])
            names = ", ".join(sorted({e["candidate"] for e in item["emails"]}))
            return response_schema.model_validate({"reply_summary": f"Replies from {names}."})
        if "matches" in fields:
            item = json.loads(user_prompt.split("<data>")[1].split("</data>")[0])
            wanted = set(re.findall(r"[a-z]{3,}", item["search"].lower()))
            matches = []
            for document in item["resumes"]:
                for line in document["text"].splitlines():
                    if wanted & set(re.findall(r"[a-z]{3,}", line.lower())):
                        matches.append({"id": document["id"], "quote": line.strip()[:300]})
                        break
            return response_schema.model_validate({"matches": matches[:5]})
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

        ranked_first = re.search(r"shortlist the (?:top|best) (\d+)", latest_msg)
        for name, field in fields.items():
            if ranked_first and name == "tool_calls":
                data[name] = _rank_then_shortlist(int(ranked_first.group(1)), lowered)
            elif ranked_first and name == "continue_after_tools":
                data[name] = "function results:" not in lowered
            elif name == "tool_calls":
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
