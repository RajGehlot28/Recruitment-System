import pytest
from httpx import AsyncClient

from tests.integration.test_portal_resume_consent import make_sample_pdf_bytes
from tests.integration.test_v1_behaviour import ADMIN, _publish_job


async def _apply(client: AsyncClient, job_id: str, name: str, email: str) -> None:
    client.cookies.clear()
    await client.post(
        "/api/v1/auth/candidate/register",
        json={"email": email, "password": "Password123!", "full_name": name},
    )
    pdf = make_sample_pdf_bytes("Python developer")
    await client.post(
        "/api/v1/candidate/resumes", files={"file": ("cv.pdf", pdf, "application/pdf")}
    )
    await client.post(
        "/api/v1/candidate/applications", json={"job_id": job_id, "phone": "+91 9000000000"}
    )


@pytest.mark.asyncio
async def test_chat_reports_real_applications_and_confirms_changes(client: AsyncClient) -> None:
    job_id = await _publish_job(client)
    await _apply(client, job_id, "Raj Gehlot", "raj@example.com")
    await _apply(client, job_id, "Raj G", "rajg@example.com")
    client.cookies.clear()
    await client.post("/api/v1/auth/login", json=ADMIN)
    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    ).json()["id"]

    async def say(message: str) -> dict:
        response = await client.post(
            f"/api/v1/assistant/conversations/{conv}/messages", json={"message": message}
        )
        return response.json()["assistant_message"]

    async def statuses() -> dict[str, str]:
        rows = (await client.get(f"/api/v1/jobs/{job_id}/applications")).json()
        return {row["candidate_name"]: row["status"] for row in rows}

    listed = await say("how many applications did we get, find me the best candidate")
    assert "2 applications" in listed["content"]
    assert "can't rank" in listed["content"]
    assert "raj@example.com" not in listed["content"]

    skipped = await say("reject Raj Gehlot")
    assert "cannot move to rejected" in skipped["content"]
    await say("move Raj Gehlot to under review")
    await say("Confirm")

    ambiguous = await say("shortlist Raj")
    assert "Which applicant" in ambiguous["content"]

    proposal = await say("reject Raj Gehlot")
    assert proposal["metadata_json"]["pending_status"]["to"] == "rejected"
    assert (await statuses())["Raj Gehlot"] == "under_review"  # nothing until confirmed

    await say("Confirm")
    assert await statuses() == {"Raj Gehlot": "rejected", "Raj G": "submitted"}

    final = await say("shortlist Raj Gehlot")
    assert "is final" in final["content"]

    rows = (await client.get(f"/api/v1/jobs/{job_id}/applications")).json()
    rejected = next(r for r in rows if r["status"] == "rejected")
    response = await client.patch(
        f"/api/v1/applications/{rejected['id']}/status", json={"status": "hired"}
    )
    assert response.status_code == 400

    await say("move Raj G to under review")
    await say("cancel")
    assert (await statuses())["Raj G"] == "submitted"


@pytest.mark.asyncio
async def test_only_the_candidate_can_withdraw(client: AsyncClient) -> None:
    job_id = await _publish_job(client)
    await _apply(client, job_id, "Asha Rao", "asha@example.com")
    mine = (await client.get("/api/v1/candidate/applications")).json()[0]
    assert mine["can_withdraw"]
    withdraw = f"/api/v1/candidate/applications/{mine['id']}/withdraw"

    # Another candidate cannot touch it.
    await _apply(client, job_id, "Other Person", "other@example.com")
    assert (await client.post(withdraw)).status_code == 404

    client.cookies.clear()
    await client.post("/api/v1/auth/login", json=ADMIN)
    by_staff = await client.patch(
        f"/api/v1/applications/{mine['id']}/status", json={"status": "withdrawn"}
    )
    assert by_staff.status_code == 400
    assert "Only the candidate" in by_staff.json()["detail"]
    assert (await client.post(withdraw)).status_code in (401, 403)

    client.cookies.clear()
    await client.post(
        "/api/v1/auth/candidate/login",
        json={"email": "asha@example.com", "password": "Password123!"},
    )
    assert (await client.post(withdraw)).json()["status"] == "withdrawn"
    assert (await client.post(withdraw)).status_code == 400
    assert not (await client.get("/api/v1/candidate/applications")).json()[0]["can_withdraw"]
