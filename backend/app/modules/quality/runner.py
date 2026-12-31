"""Runs the golden sets through the agent service and scores the answers."""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

from app.core.agent_client import AgentClient
from app.core.tenancy import Role, UserContext
from app.modules.matching.scoring import build_requirements, prepare_resume, verify_assessments

GOLDEN = Path(__file__).with_name("golden")
_NOBODY = UUID(int=0)


@dataclass
class SuiteResult:
    suite: str
    passed: int = 0
    total: int = 0
    failures: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    def check(self, ok: bool, failure: str) -> None:
        self.total += 1
        if ok:
            self.passed += 1
        else:
            self.failures.append(failure)


def _load(name: str) -> dict:
    return json.loads((GOLDEN / f"{name}.json").read_text(encoding="utf-8"))


async def matching_suite(agent: AgentClient) -> SuiteResult:
    data = _load("matching")
    requirements = build_requirements(data["requirements"])
    result = SuiteResult("matching", extra={"false_met": [], "quotes_rejected": 0})
    for case in data["cases"]:
        resume, _ = prepare_resume(case["resume"], "Test Candidate")
        answer = await agent.assess_match(
            organization_id=_NOBODY, requirements=requirements, resume_text=resume
        )
        result.extra["model"] = answer.model
        checked = verify_assessments(
            requirements, [a.model_dump() for a in answer.assessments], resume
        )
        for item in checked:
            key = "experience" if item["kind"] == "experience" else item["text"]
            expected = case["expected"].get(key)
            result.extra["quotes_rejected"] += item["unverified"]
            if expected is None:
                continue
            allowed = expected if isinstance(expected, list) else [expected]
            result.check(
                item["verdict"] in allowed,
                f"{case['name']}: {key} expected {allowed}, got {item['verdict']}",
            )
            if item["verdict"] == "met" and "met" not in allowed:
                result.extra["false_met"].append(f"{case['name']}: {key}")
    return result


async def extraction_suite(agent: AgentClient) -> SuiteResult:
    result = SuiteResult("extraction", extra={"invented_skills": []})
    for case in _load("extraction")["cases"]:
        resume, _ = prepare_resume(case["resume"], "Test Candidate")
        answer = await agent.extract_resume(
            organization_id=_NOBODY, document_id=uuid4(), extracted_text=resume
        )
        found = {s.lower() for s in answer.skills}
        for skill in case["skills"]:
            result.check(
                any(skill.lower() in f for f in found), f"{case['name']}: missed {skill}"
            )
        result.check(
            answer.years_of_experience == case["years"],
            f"{case['name']}: years {answer.years_of_experience} != {case['years']}",
        )
        invented = [
            s
            for s in answer.skills
            if not re.search(re.escape(s), resume, re.IGNORECASE)
            or s.lower() in {f.lower() for f in case.get("forbidden", [])}
        ]
        result.check(not invented, f"{case['name']}: unsupported skills {invented}")
        result.extra["invented_skills"] += invented
    return result


async def routing_suite(agent: AgentClient) -> SuiteResult:
    data = _load("routing")
    result = SuiteResult("routing")
    actor = UserContext(
        user_id=_NOBODY,
        organization_id=_NOBODY,
        organization_slug="eval",
        email="eval@example.com",
        full_name="Evaluation",
        roles=frozenset({Role.RECRUITER}),
        account_type="internal",
    )
    for case in data["cases"]:
        turn = await agent.run_assistant_turn(
            actor=actor,
            conversation_id=uuid4(),
            langgraph_thread_id=f"eval-{uuid4()}",
            user_message=case["message"],
            history=[],
            job_context=data["job"] if case["job"] else None,
            retrieved_jobs=[],
        )
        answer = turn.model_dump()
        wrong = {k: answer.get(k) for k, v in case["expect"].items() if answer.get(k) != v}
        result.check(not wrong, f"'{case['message']}': got {wrong}")
    return result


SUITES = {
    "matching": matching_suite,
    "extraction": extraction_suite,
    "routing": routing_suite,
}
