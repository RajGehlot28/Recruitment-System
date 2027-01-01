from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.providers import build_storage_provider
from app.core.tenancy import TenantScope
from app.db.models import Application, Candidate, Document
from app.modules.jobs.service import JobService
from app.modules.talent.service import erase_inactive_candidates
from tests.conftest import make_internal_auth_headers
from tests.integration.test_matching import _apply
from tests.integration.test_v1_behaviour import ADMIN, _publish_job


async def _job(client: AsyncClient) -> str:
    job_id = await _publish_job(client)
    await client.patch(
        f"/api/v1/jobs/{job_id}",
        json={"requirements": {"must_have_skills": ["Python", "PostgreSQL"]}},
    )
    return job_id


async def _as_admin(client: AsyncClient) -> None:
    client.cookies.clear()
    assert (await client.post("/api/v1/auth/login", json=ADMIN)).status_code == 200


@pytest.mark.asyncio
async def test_candidate_database_search_and_duplicates(client: AsyncClient) -> None:
    job_id = await _job(client)
    for name, email in (("Asha Rao", "asha@example.com"), ("Ravi Das", "ravi@example.com")):
        await _apply(client, job_id, name, email, "Python and PostgreSQL developer")
    await _as_admin(client)

    listed = (await client.get("/api/v1/talent/candidates", params={"q": "asha"})).json()
    assert listed["total"] == 1
    assert {d["reason"] for d in listed["candidates"][0]["duplicates"]} == {
        "Same phone number",
        "Identical resume text",
    }


@pytest.mark.asyncio
async def test_drafts_need_the_right_status_and_approval(client: AsyncClient) -> None:
    job_id = await _job(client)
    await _apply(client, job_id, "Asha Rao", "asha@example.com", "Python developer")
    await _as_admin(client)
    app_id = (await client.get(f"/api/v1/jobs/{job_id}/applications")).json()[0]["id"]
    drafts = f"/api/v1/applications/{app_id}/drafts"

    early = await client.post(drafts, json={"kind": "offer"})
    assert early.status_code == 400
    draft = (await client.post(drafts, json={"kind": "update"})).json()
    assert draft["status"] == "draft" and draft["body"].startswith("Hello Asha")
    approved = await client.post(f"/api/v1/drafts/{draft['id']}/approve")
    assert approved.json()["status"] == "approved"
    edited = await client.patch(
        f"/api/v1/drafts/{draft['id']}",
        json={"subject": "New subject", "body": "A changed message body."},
    )
    assert edited.json()["status"] == "draft"  # a change needs approval again


@pytest.mark.asyncio
async def test_erasure(client: AsyncClient) -> None:
    job_id = await _job(client)
    await _apply(client, job_id, "Asha Rao", "asha@example.com", "Python developer")
    await _as_admin(client)
    await client.post(f"/api/v1/jobs/{job_id}/ranking")
    person = (await client.get("/api/v1/talent/candidates")).json()["candidates"][0]

    assert (await client.post(f"/api/v1/talent/candidates/{person['id']}/erase")).status_code == 200
    assert (await client.get("/api/v1/talent/candidates")).json()["total"] == 0
    row = (await client.get(f"/api/v1/jobs/{job_id}/applications")).json()[0]
    assert row["candidate_name"] == "Removed candidate"
    assert row["status"] == "withdrawn"
    assert row["resume_document_id"] is None and not row["applicant_snapshot"]
    client.cookies.clear()
    login = await client.post(
        "/api/v1/auth/candidate/login",
        json={"email": "asha@example.com", "password": "Password123!"},
    )
    assert login.status_code == 401


@pytest.mark.asyncio
async def test_inactive_candidates_are_erased_after_a_year(
    client: AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    job_id = await _job(client)
    await _apply(client, job_id, "Asha Rao", "asha@example.com", "Python developer")
    await _apply(client, job_id, "Ravi Sen", "ravi@example.com", "Java developer")
    storage = build_storage_provider(test_settings)
    assert await erase_inactive_candidates(db_session_factory, storage) == 0

    long_ago = datetime.now(UTC) - timedelta(days=400)
    async with db_session_factory() as session:
        closed = (
            await session.execute(
                select(Candidate).where(Candidate.email == "asha@example.com")
            )
        ).scalar_one()
        await session.execute(
            update(Application)
            .where(Application.candidate_id == closed.id)
            .values(status="rejected", updated_at=long_ago)
        )
        await session.execute(
            update(Candidate)
            .where(Candidate.email.in_(["asha@example.com", "ravi@example.com"]))
            .values(created_at=long_ago)
        )
        await session.execute(update(Document).values(updated_at=long_ago))
        await session.execute(
            update(Application)
            .where(Application.candidate_id != closed.id)
            .values(updated_at=long_ago)
        )
        await session.commit()

    # Only the closed application's owner goes; an open application is never erased.
    assert await erase_inactive_candidates(db_session_factory, storage) == 1
    await _as_admin(client)
    people = (await client.get("/api/v1/talent/candidates")).json()["candidates"]
    assert [p["email"] for p in people] == ["ravi@example.com"]


@pytest.mark.asyncio
async def test_new_endpoints_are_closed_to_others(
    client: AsyncClient, seeded_orgs: dict, test_settings: Settings
) -> None:
    job_id = await _job(client)
    await _apply(client, job_id, "Asha Rao", "asha@example.com", "Python developer")
    await _as_admin(client)
    person = (await client.get("/api/v1/talent/candidates")).json()["candidates"][0]
    app_id = person["applications"][0]["application_id"]
    staff_only = [
        ("GET", "/api/v1/talent/candidates"),
        ("POST", f"/api/v1/talent/candidates/{person['id']}/erase"),
        ("GET", f"/api/v1/applications/{app_id}/drafts"),
        ("GET", "/api/v1/admin/eval/runs"),
    ]
    client.cookies.clear()
    for method, path in staff_only:
        assert (await client.request(method, path)).status_code == 401, path
    await client.post(
        "/api/v1/auth/candidate/login",
        json={"email": "asha@example.com", "password": "Password123!"},
    )
    for method, path in staff_only:
        assert (await client.request(method, path)).status_code in (401, 403), path

    # Another organization's admin sees none of it.
    client.cookies.clear()
    headers = make_internal_auth_headers(
        seeded_orgs["org2_admin_id"], seeded_orgs["org2_id"], test_settings
    )
    theirs = (await client.get("/api/v1/talent/candidates", headers=headers)).json()
    assert person["id"] not in {c["id"] for c in theirs["candidates"]}
    for method, path in staff_only[1:3]:
        response = await client.request(method, path, headers=headers)
        assert response.status_code == 404, path


@pytest.mark.asyncio
async def test_job_retrieval_finds_related_jobs_of_this_organization_only(
    client: AsyncClient, db_session_factory, seeded_orgs: dict
) -> None:
    await _job(client)
    titles = {}
    async with db_session_factory() as session:
        for key in ("org1_id", "org2_id"):
            scope = TenantScope(organization_id=seeded_orgs[key], organization_slug=key)
            found = await JobService(session, scope).retrieve_previous_jobs(query="data engineer")
            titles[key] = {job["title"] for job in found}
    assert titles["org1_id"] == {"Data Engineer"}
    assert "Data Engineer" not in titles["org2_id"]


@pytest.mark.asyncio
async def test_chat_gives_the_best_n_and_says_who_is_left_out(client: AsyncClient) -> None:
    job_id = await _job(client)
    for name, email in (("Asha Rao", "a@example.com"), ("Asha Rao", "b@example.com")):
        await _apply(client, job_id, name, email, "Python and PostgreSQL developer")
    await _apply(client, job_id, "Ravi Das", "r@example.com", "Python developer")
    await _as_admin(client)
    rows = (await client.get(f"/api/v1/jobs/{job_id}/applications")).json()
    ravi = next(r["id"] for r in rows if r["candidate_name"] == "Ravi Das")
    for status in ("under_review", "rejected"):
        await client.patch(f"/api/v1/applications/{ravi}/status", json={"status": status})

    chat = await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    turn = await client.post(
        f"/api/v1/assistant/conversations/{chat.json()['id']}/messages",
        json={"message": "give the best 3 for this role"},
    )
    reply = turn.json()["assistant_message"]["content"]
    assert "You asked for 3, but only 2 can be ranked." in reply
    assert "(a@example.com)" in reply and "(b@example.com)" in reply
    assert "Not ranked: 1 closed application(s) (rejected)." in reply


@pytest.mark.asyncio
async def test_chat_link_only_when_asked_and_no_pretend_sending(client: AsyncClient) -> None:
    job_id = await _job(client)  # already published
    chat = await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    path = f"/api/v1/assistant/conversations/{chat.json()['id']}/messages"

    async def say(message: str) -> str:
        turn = await client.post(path, json={"message": message})
        return turn.json()["assistant_message"]["content"]

    assert "/job?id=" not in await say("What skills have we listed?")
    assert "/job?id=" in await say("Give me the job link")
    assert (await say("go ahead and send him")).startswith("Nothing was sent")
