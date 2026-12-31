import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_assistant_retrieval_and_latest_jd_approval(
    client: AsyncClient,
) -> None:
    await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@mail.com", "password": "admin@123"},
    )
    await client.post(
        "/api/v1/admin/users",
        json={
            "email": "rec@example.com",
            "password": "RecruiterPass123!",
            "full_name": "Rec User",
            "roles": ["recruiter"],
        },
    )
    await client.post("/api/v1/auth/logout")
    await client.post(
        "/api/v1/auth/login",
        json={"email": "rec@example.com", "password": "RecruiterPass123!"},
    )

    # Create a prior job for retrieval context
    prior = await client.post(
        "/api/v1/jobs",
        json={
            "title": "Senior Python Backend Engineer",
            "department": "Engineering",
            "location": "Jaipur",
            "employment_type": "Full-time",
            "initial_requirements": {
                "summary": "Core API services",
                "must_have_skills": ["Python", "FastAPI", "PostgreSQL"],
                "experience_years": 4,
            },
        },
    )
    assert prior.status_code == 201

    # Create active job
    job_resp = await client.post(
        "/api/v1/jobs",
        json={
            "title": "Python Platform Engineer",
            "department": "Engineering",
            "location": "Jaipur",
            "employment_type": "Full-time",
        },
    )
    assert job_resp.status_code == 201
    job_id = job_resp.json()["id"]

    # Start persistent LangGraph assistant conversation bound to active job
    conv_resp = await client.post(
        "/api/v1/assistant/conversations",
        json={"job_id": job_id, "title": "Platform Role Setup"},
    )
    assert conv_resp.status_code == 201
    conv_id = conv_resp.json()["id"]

    # Turn 1: gather requirements + retrieve previous Python job
    t1 = await client.post(
        f"/api/v1/assistant/conversations/{conv_id}/messages",
        json={
            "message": (
                "We need Python, FastAPI, PostgreSQL and Docker skills with 3 years experience. "
                "Please also draft job description."
            )
        },
    )
    assert t1.status_code == 200
    t1_data = t1.json()
    assert t1_data["requirements_updated"] is True
    assert t1_data["jd_drafted"] is True
    assert len(t1_data["retrieved_previous_jobs"]) >= 1

    # Verify thread-based past conversation history is persisted and reloadable
    threads_resp = await client.get("/api/v1/assistant/conversations")
    assert threads_resp.status_code == 200
    assert any(c["id"] == conv_id for c in threads_resp.json())
    thread_detail = await client.get(f"/api/v1/assistant/conversations/{conv_id}")
    assert thread_detail.status_code == 200
    assert len(thread_detail.json()["messages"]) == 2

    # Update latest JD twice — confirm ONLY ONE JD exists (latest only, no version list)
    jd1 = await client.put(
        f"/api/v1/jobs/{job_id}/jd",
        json={"title": "JD v1", "content_markdown": "# First draft text"},
    )
    assert jd1.status_code == 200
    jd1_id = jd1.json()["id"]

    jd2 = await client.put(
        f"/api/v1/jobs/{job_id}/jd",
        json={"title": "Python Platform Engineer", "content_markdown": "# Latest Approved Draft"},
    )
    assert jd2.status_code == 200
    assert jd2.json()["id"] == jd1_id
    assert jd2.json()["approval_status"] == "draft"

    # Must NOT appear on public portal before human approval & publishing
    pub_before = await client.get("/api/v1/public/jobs")
    assert pub_before.status_code == 200
    assert all(j["id"] != job_id for j in pub_before.json())

    # Cannot force status=published via PATCH without approval
    bypass = await client.patch(f"/api/v1/jobs/{job_id}", json={"status": "published"})
    assert bypass.status_code == 400

    # Human approval & publish
    pub_action = await client.post(
        f"/api/v1/jobs/{job_id}/approve-publish",
        json={"publish_now": True},
    )
    assert pub_action.status_code == 200
    detail = pub_action.json()
    assert detail["status"] == "published"
    assert detail["job_description"]["approval_status"] == "approved"
    assert "Python" in detail["requirements"]["must_have_skills"]

    # Now visible on public portal with search filter
    pub_after = await client.get("/api/v1/public/jobs", params={"search": "Platform"})
    assert pub_after.status_code == 200
    assert len(pub_after.json()) == 1
    assert pub_after.json()[0]["content_markdown"] == "# Latest Approved Draft"


@pytest.mark.asyncio
async def test_recruiter_can_create_draft_and_publish_via_chatbot_with_human_approval(
    client: AsyncClient,
) -> None:
    await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@mail.com", "password": "admin@123"},
    )
    await client.post(
        "/api/v1/admin/users",
        json={
            "email": "chatrec@example.com",
            "password": "RecruiterPass123!",
            "full_name": "Chat Recruiter",
            "roles": ["recruiter"],
        },
    )
    await client.post("/api/v1/auth/logout")
    await client.post(
        "/api/v1/auth/login",
        json={"email": "chatrec@example.com", "password": "RecruiterPass123!"},
    )

    conv = await client.post(
        "/api/v1/assistant/conversations",
        json={"job_id": None, "title": "New Chat"},
    )
    assert conv.status_code == 201
    conv_id = conv.json()["id"]
    assert conv.json()["langgraph_thread_id"].startswith("org-")

    # Turn 1: create job + draft JD + attempt publish in one go -> MUST draft only, not auto-publish
    turn1 = await client.post(
        f"/api/v1/assistant/conversations/{conv_id}/messages",
        json={
            "message": (
                "Create a new job for Backend Engineer in Jaipur with Python and FastAPI, "
                "draft job description, and publish job."
            )
        },
    )
    assert turn1.status_code == 200
    t1 = turn1.json()
    assert t1["conversation_title"] != "New Chat"
    assert t1["langgraph_thread_id"] == conv.json()["langgraph_thread_id"]
    assert t1["job_created"] is True
    assert t1["job_id"] is not None
    assert t1["jd_drafted"] is True
    assert t1["published"] is False

    # Turn 2: after reviewing the JD preview, human confirms "Approve and publish"
    turn2 = await client.post(
        f"/api/v1/assistant/conversations/{conv_id}/messages",
        json={"message": "Approve and publish it now."},
    )
    assert turn2.status_code == 200
    t2 = turn2.json()
    assert t2["published"] is True
    assert t2["job_status"] == "published"
    expected_url = f"http://localhost:3000/job?id={t1['job_id']}"
    assert t2["job_url"] == expected_url
    assert expected_url in t2["assistant_message"]["content"]

    # Turn 3: close the job via chat -> moves to Past Jobs (status='closed')
    turn3 = await client.post(
        f"/api/v1/assistant/conversations/{conv_id}/messages",
        json={"message": "Close this job now."},
    )
    assert turn3.status_code == 200
    assert turn3.json()["job_status"] == "closed"

    # Turn 4: asking to hire/create a different role in an existing conversation
    # MUST create a separate Job record instead of overwriting the first job's JD.
    turn4 = await client.post(
        f"/api/v1/assistant/conversations/{conv_id}/messages",
        json={"message": "Create a new job for AI Engineer in Jaipur and draft job description."},
    )
    assert turn4.status_code == 200
    t4 = turn4.json()
    assert t4["job_created"] is True
    assert t4["job_id"] != t1["job_id"]
    assert t4["jd_drafted"] is True

    first_job = await client.get(f"/api/v1/jobs/{t1['job_id']}")
    second_job = await client.get(f"/api/v1/jobs/{t4['job_id']}")
    assert first_job.status_code == 200
    assert second_job.status_code == 200
    assert first_job.json()["title"] == "Backend Engineer"
    assert first_job.json()["job_description"]["title"] == "Backend Engineer"
    assert second_job.json()["title"] == "AI Engineer"
    assert second_job.json()["job_description"]["title"] == "AI Engineer"
