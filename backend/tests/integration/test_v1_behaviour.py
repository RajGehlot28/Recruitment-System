import pytest
from httpx import AsyncClient

from tests.integration.test_portal_resume_consent import make_sample_pdf_bytes

ADMIN = {"email": "admin@mail.com", "password": "admin@123"}


async def _publish_job(client: AsyncClient, title: str = "Data Engineer") -> str:
    await client.post("/api/v1/auth/login", json=ADMIN)
    job_id = (await client.post("/api/v1/jobs", json={"title": title})).json()["id"]
    await client.put(
        f"/api/v1/jobs/{job_id}/jd",
        json={"title": title, "content_markdown": "# Role\n\nBuild data pipelines."},
    )
    await client.post(f"/api/v1/jobs/{job_id}/approve-publish", json={"publish_now": True})
    return job_id


@pytest.mark.asyncio
async def test_public_cache_is_refreshed_after_writes(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/public/jobs")).json() == []
    job_id = await _publish_job(client)
    assert [j["id"] for j in (await client.get("/api/v1/public/jobs")).json()] == [job_id]

    await client.patch(f"/api/v1/jobs/{job_id}", json={"status": "closed"})
    assert (await client.get("/api/v1/public/jobs")).json() == []
    assert (await client.get(f"/api/v1/public/jobs/{job_id}")).status_code == 404


@pytest.mark.asyncio
async def test_editing_a_live_description_requires_new_approval(client: AsyncClient) -> None:
    job_id = await _publish_job(client)
    await client.put(
        f"/api/v1/jobs/{job_id}/jd",
        json={"title": "Data Engineer", "content_markdown": "# Role\n\nUpdated duties."},
    )
    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["status"] == "pending_approval"
    assert (await client.get("/api/v1/public/jobs")).json() == []


@pytest.mark.asyncio
async def test_search_treats_wildcards_as_text(client: AsyncClient) -> None:
    await _publish_job(client)
    assert (await client.get("/api/v1/public/jobs", params={"search": "%"})).json() == []
    assert len((await client.get("/api/v1/public/jobs", params={"search": "data"})).json()) == 1


@pytest.mark.asyncio
async def test_deactivated_user_loses_access_immediately(client: AsyncClient) -> None:
    await client.post("/api/v1/auth/login", json=ADMIN)
    created = (
        await client.post(
            "/api/v1/admin/users",
            json={
                "email": "rec@example.com",
                "password": "Password123!",
                "full_name": "Rec One",
                "roles": ["recruiter"],
            },
        )
    ).json()
    login = await client.post(
        "/api/v1/auth/login", json={"email": "rec@example.com", "password": "Password123!"}
    )
    recruiter_token = login.cookies.get("hf_access_token")
    headers = {"Authorization": f"Bearer {recruiter_token}"}
    client.cookies.clear()
    assert (await client.get("/api/v1/jobs", headers=headers)).status_code == 200

    await client.post("/api/v1/auth/login", json=ADMIN)
    await client.patch(f"/api/v1/admin/users/{created['id']}", json={"is_active": False})
    client.cookies.clear()
    assert (await client.get("/api/v1/jobs", headers=headers)).status_code == 401


@pytest.mark.asyncio
async def test_recruiter_can_download_the_resume_and_candidate_cannot(
    client: AsyncClient,
) -> None:
    job_id = await _publish_job(client)
    await client.post("/api/v1/auth/logout")
    await client.post(
        "/api/v1/auth/candidate/register",
        json={"email": "a@example.com", "password": "Password123!", "full_name": "Asha Rao"},
    )
    pdf = make_sample_pdf_bytes("Python developer")
    await client.post(
        "/api/v1/candidate/resumes", files={"file": ("cv.pdf", pdf, "application/pdf")}
    )
    applied = await client.post(
        "/api/v1/candidate/applications",
        json={"job_id": job_id, "phone": "+91 9000000000", "cover_note": "Hello"},
    )
    url = f"/api/v1/applications/{applied.json()['id']}/resume"
    assert (await client.get(url)).status_code == 403

    await client.post("/api/v1/auth/login", json=ADMIN)
    download = await client.get(url)
    assert download.status_code == 200
    assert download.content == pdf
    assert "attachment" in download.headers["content-disposition"]
    listed = (await client.get(f"/api/v1/jobs/{job_id}/applications")).json()
    assert listed[0]["cover_note"] == "Hello"


@pytest.mark.asyncio
async def test_later_chat_turns_keep_earlier_requirements(client: AsyncClient) -> None:
    await client.post("/api/v1/auth/login", json=ADMIN)
    conv = (await client.post("/api/v1/assistant/conversations", json={})).json()["id"]
    url = f"/api/v1/assistant/conversations/{conv}/messages"
    first = await client.post(url, json={"message": "Create a Python job with Docker skills"})
    job_id = first.json()["job_id"]
    await client.post(url, json={"message": "The salary is negotiable"})
    requirements = (await client.get(f"/api/v1/jobs/{job_id}")).json()["requirements"]
    assert "Docker" in requirements["nice_to_have_skills"]
