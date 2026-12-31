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
    await client.patch(
        f"/api/v1/jobs/{job_id}",
        json={"requirements": {"must_have_skills": ["Python", "PostgreSQL"]}},
    )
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
    assert "ranked against the job requirements" in listed["content"]
    assert "raj@example.com" not in listed["content"]

    skipped = await say("reject Raj Gehlot")
    assert "cannot move to rejected" in skipped["content"]
    await say("move Raj Gehlot to under review")
    await say("Confirm")

    ambiguous = await say("shortlist Raj")
    assert "Which applicant" in ambiguous["content"]

    proposal = await say("reject Raj Gehlot")
    assert proposal["metadata_json"]["pending_status"][0]["to"] == "rejected"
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


@pytest.mark.asyncio
async def test_only_the_candidate_can_decline_or_withdraw_an_offer(client: AsyncClient) -> None:
    job_id = await _publish_job(client)
    login = {"email": "asha@example.com", "password": "Password123!"}
    await _apply(client, job_id, "Asha Rao", login["email"])
    app_id = (await client.get("/api/v1/candidate/applications")).json()[0]["id"]
    mine = f"/api/v1/candidate/applications/{app_id}"
    staff = f"/api/v1/applications/{app_id}/status"
    assert (await client.post(f"{mine}/decline-offer")).status_code == 400  # no offer yet

    client.cookies.clear()
    await client.post("/api/v1/auth/login", json=ADMIN)
    for step in (
        "under_review",
        "shortlisted",
        "interview_scheduled",
        "under_evaluation",
        "selected",
        "offered",
    ):
        assert (await client.patch(staff, json={"status": step})).status_code == 200
    refused = await client.patch(staff, json={"status": "offer_declined"})
    assert "Only the candidate" in refused.json()["detail"]

    client.cookies.clear()
    await client.post("/api/v1/auth/candidate/login", json=login)
    offered = (await client.get("/api/v1/candidate/applications")).json()[0]
    assert offered["can_decline_offer"] and offered["can_withdraw"]
    assert (await client.post(f"{mine}/decline-offer")).json()["status"] == "offer_declined"
    assert (await client.post(f"{mine}/withdraw")).status_code == 400

    client.cookies.clear()
    await client.post("/api/v1/auth/login", json=ADMIN)
    rows = (await client.get(f"/api/v1/jobs/{job_id}/applications")).json()
    assert rows[0]["status"] == "offer_declined"
    assert rows[0]["next_statuses"] == []


@pytest.mark.asyncio
async def test_closed_job_reopens_and_cannot_be_paused(client: AsyncClient) -> None:
    job_id = await _publish_job(client)
    job = f"/api/v1/jobs/{job_id}"
    assert (await client.patch(job, json={"status": "paused"})).status_code == 400
    assert (await client.patch(job, json={"status": "closed"})).status_code == 200
    reopened = await client.post(f"{job}/approve-publish", json={"publish_now": True})
    assert reopened.json()["status"] == "published"


@pytest.mark.asyncio
async def test_login_lasts_seven_days(client: AsyncClient) -> None:
    await _publish_job(client)
    client.cookies.clear()
    response = await client.post("/api/v1/auth/login", json=ADMIN)
    cookies = response.headers.get_list("set-cookie")
    assert len(cookies) == 2
    assert all("Max-Age=604800" in cookie for cookie in cookies)


@pytest.mark.asyncio
async def test_them_means_the_people_just_discussed(client: AsyncClient) -> None:
    job_id = await _publish_job(client)
    await _apply(client, job_id, "Karan Malhotra", "karan@example.com")
    await _apply(client, job_id, "Nikhil Reddy", "nikhil@example.com")
    await _apply(client, job_id, "Simran Kaur", "simran@example.com")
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

    await say("compare Karan Malhotra and Nikhil Reddy")
    early = await say("send them a mail and update their status in to shortlisted")
    assert "cannot move to shortlisted" in early["content"]  # review comes first
    assert "No email was sent" in early["content"]

    proposal = await say("move both of them to under review")
    assert len(proposal["metadata_json"]["pending_status"]) == 2
    assert set((await statuses()).values()) == {"submitted"}  # nothing until confirmed
    asked = await say("have you updated their status?")
    assert asked["metadata_json"]["pending_status"]  # still waiting
    await say("Confirm")

    both = await say("shortlist Karan Malhotra and Nikhil Reddy, and email them")
    assert len(both["metadata_json"]["pending_status"]) == 2
    await say("Confirm")
    assert await statuses() == {
        "Karan Malhotra": "shortlisted",
        "Nikhil Reddy": "shortlisted",
        "Simran Kaur": "submitted",
    }


@pytest.mark.asyncio
async def test_status_change_finds_the_job_the_person_applied_to(client: AsyncClient) -> None:
    job_id = await _publish_job(client)
    await _publish_job(client)  # a second job, so the chat cannot assume which one is meant
    await _apply(client, job_id, "Asha Rao", "asha.rao@example.com")
    client.cookies.clear()
    await client.post("/api/v1/auth/login", json=ADMIN)
    conv = (await client.post("/api/v1/assistant/conversations", json={})).json()["id"]

    response = await client.post(
        f"/api/v1/assistant/conversations/{conv}/messages",
        json={"message": "move Asha Rao to under review"},
    )

    change = response.json()["assistant_message"]["metadata_json"]["pending_status"]
    assert [item["to"] for item in change] == ["under_review"]
