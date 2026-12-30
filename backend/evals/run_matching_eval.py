"""Measure matching quality on the golden resumes with the configured AI model.

Run from backend/:  python -m evals.run_matching_eval
Uses agent_backend/.env, so with LLM_PROVIDER=gemini it calls the real model.
"""

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent_backend"))

from agent_app.config import AgentSettings  # noqa: E402
from agent_app.flows.matching_flow import PROMPT_VERSION, run_matching_flow  # noqa: E402
from agent_app.llm import build_agent_llm_provider  # noqa: E402
from agent_app.schemas import MatchInput  # noqa: E402

from app.modules.matching.scoring import (  # noqa: E402
    build_requirements,
    prepare_resume,
    verify_assessments,
)

GOLDEN = Path(__file__).with_name("matching_golden.json")


async def evaluate(llm) -> dict:
    data = json.loads(GOLDEN.read_text(encoding="utf-8"))
    requirements = build_requirements(data["requirements"])
    correct = total = unverified = 0
    false_met: list[str] = []
    mistakes: list[str] = []
    models: set[str] = set()
    for case in data["cases"]:
        resume, _ = prepare_resume(case["resume"], "Test Candidate")
        answer = await run_matching_flow(
            llm,
            MatchInput(
                organization_id="00000000-0000-0000-0000-000000000000",
                requirements=requirements,
                resume_text=resume,
            ),
        )
        models.add(answer.model)
        results = verify_assessments(
            requirements, [a.model_dump() for a in answer.assessments], resume
        )
        for result in results:
            key = "experience" if result["kind"] == "experience" else result["text"]
            expected = case["expected"].get(key)
            unverified += result["unverified"]
            if expected is None:
                continue
            allowed = expected if isinstance(expected, list) else [expected]
            total += 1
            if result["verdict"] in allowed:
                correct += 1
                continue
            mistakes.append(f"{case['name']}: {key} expected {allowed} got {result['verdict']}")
            if result["verdict"] == "met":
                false_met.append(f"{case['name']}: {key}")
    return {
        "prompt_version": PROMPT_VERSION,
        "models": sorted(models),
        "verdict_accuracy": f"{correct}/{total}",
        "false_met": false_met,
        "quotes_rejected": unverified,
        "mistakes": mistakes,
    }


if __name__ == "__main__":
    settings = AgentSettings(_env_file=ROOT / "agent_backend" / ".env")
    print(json.dumps(asyncio.run(evaluate(build_agent_llm_provider(settings))), indent=2))
