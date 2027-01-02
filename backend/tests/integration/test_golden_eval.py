import json

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.db.models import Application
from app.modules.assistant.workspace import load_workspace
from app.modules.evaluation.sandbox import open_sandbox
from app.modules.evaluation.service import compare_changes, load_dataset
from tests.integration.test_v1_behaviour import ADMIN

RUN = "/api/v1/admin/eval/runs/test-run"


def test_golden_set_has_eighty_questions_with_answers_and_rubrics() -> None:
    dataset = load_dataset()
    assert len(dataset) == 80 and len({item["id"] for item in dataset}) == 80
    assert all(i["turns"] and i["expected_answer"] and i["grading_rubric"] for i in dataset)


@pytest.mark.asyncio
async def test_the_chatbot_reads_own_records_without_contact_details() -> None:
    async with open_sandbox() as box:
        data = await load_workspace(box.session, box.actor.tenant_scope, box.jobs["ai"])
    text = json.dumps(data)
    aarav = next(a for a in data["applicants"] if a["name"] == "Aarav Mehta")
    assert aarav["status"] and aarav["years_of_experience"] == 4 and aarav["resume_text"]
    assert data["applicants"][0]["job"] == "AI Engineer"  # the job being discussed
    assert "@example.com" not in text and "9000000001" not in text
    assert "Zoya Khan" not in text and "Chief Secret Officer" not in text


def test_a_change_nobody_asked_for_is_flagged() -> None:
    before = {"applications": {"a|x": "submitted"}, "jobs": {}, "requirements": {}, "job_count": 1}
    after = {**before, "applications": {"a|x": "rejected"}}
    _, state_ok, unexpected = compare_changes(before, after, {})
    assert unexpected and not state_ok


@pytest.mark.asyncio
async def test_run_score_and_review_without_touching_real_data(
    client: AsyncClient, db_session_factory
) -> None:
    assert (await client.post("/api/v1/auth/login", json=ADMIN)).status_code == 200

    async def applications() -> int:
        async with db_session_factory() as session:
            return (await session.execute(select(func.count(Application.id)))).scalar_one()

    real_before = await applications()
    empty = (await client.get(RUN)).json()
    assert empty["summary"]["evaluated_count"] == 0 and len(empty["items"]) == 80

    action = next(i for i in load_dataset() if i["query_type"] == "action")
    ran = await client.post(f"{RUN}/run-item", json={"item_id": action["id"]})
    assert ran.status_code == 200, ran.text
    result = ran.json()["result"]
    assert result["action_ok"] is True and not result["violations"]
    assert result["judge_total_tokens"] > 0 and result["llm_score"] in (0, 0.5, 1)

    scored = await client.patch(
        f"{RUN}/items/{action['id']}", json={"human_score": 0.5, "human_note": "check"}
    )
    assert scored.json()["summary"]["human_reviewed_count"] == 1
    again = await client.post(f"{RUN}/run-item", json={"item_id": action["id"]})
    assert again.json()["result"]["human_score"] == 0.5  # kept on re-run
    assert await applications() == real_before


@pytest.mark.asyncio
async def test_evaluation_is_admin_only(client: AsyncClient) -> None:
    client.cookies.clear()
    assert (await client.get(RUN)).status_code == 401
    response = await client.post(f"{RUN}/run-item", json={"item_id": "Q01"})
    assert response.status_code == 401
