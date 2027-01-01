import pytest
from httpx import AsyncClient

from tests.integration.test_portal_resume_consent import make_sample_pdf_bytes
from tests.integration.test_v1_behaviour import ADMIN, _publish_job


async def _apply(client: AsyncClient, job_id: str, name: str, email: str, resume: str) -> None:
    client.cookies.clear()
    await client.post(
        "/api/v1/auth/candidate/register",
        json={"email": email, "password": "Password123!", "full_name": name},
    )
    await client.post(
        "/api/v1/candidate/resumes",
        files={"file": ("cv.pdf", make_sample_pdf_bytes(resume), "application/pdf")},
    )
    await client.post(
        "/api/v1/candidate/applications", json={"job_id": job_id, "phone": "+91 9000000000"}
    )


@pytest.mark.asyncio
async def test_applicants_are_ranked_with_evidence_and_only_staff_can_see(
    client: AsyncClient,
) -> None:
    job_id = await _publish_job(client)
    await client.patch(
        f"/api/v1/jobs/{job_id}",
        json={"requirements": {"must_have_skills": ["Python", "PostgreSQL"]}},
    )
    await _apply(client, job_id, "Weak One", "weak@example.com", "Graphic designer")
    await _apply(
        client, job_id, "Strong One", "strong@example.com", "Python FastAPI 5 years PostgreSQL"
    )
    path = f"/api/v1/jobs/{job_id}/ranking"
    assert (await client.get(path)).status_code in (401, 403)  # signed in as a candidate

    client.cookies.clear()
    await client.post("/api/v1/auth/login", json=ADMIN)
    before = (await client.get(path)).json()
    assert [c["state"] for c in before["candidates"]] == ["not_assessed", "not_assessed"]

    ranked = (await client.post(path)).json()
    first, second = ranked["candidates"]
    assert first["candidate_name"] == "Strong One"
    assert first["score"] > second["score"]
    assert all(r["quote"] for r in first["results"] if r["verdict"] == "met")
    assert (await client.get(path)).json()["candidates"][0]["rank"] == 1

    # Changing the requirements marks earlier results as outdated.
    await client.patch(
        f"/api/v1/jobs/{job_id}", json={"requirements": {"must_have_skills": ["Rust"]}}
    )
    stale = (await client.get(path)).json()
    assert {c["state"] for c in stale["candidates"]} == {"outdated"}
