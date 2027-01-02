"""The public demo: one-click sign-in, made-up data, nothing can be changed."""

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.providers import build_storage_provider
from app.db.models import Document, Job, Organization
from app.modules.demo.seed import seed_demo


@pytest.fixture
async def demo(test_settings: Settings, db_session_factory) -> Settings:
    test_settings.demo_mode = True
    test_settings.default_org_slug = "demo"
    async with db_session_factory() as session:
        assert await seed_demo(session, build_storage_provider(test_settings), test_settings)
        assert not await seed_demo(session, build_storage_provider(test_settings), test_settings)
    return test_settings


async def _enter(client: AsyncClient, portal: str = "recruiter"):
    client.cookies.clear()
    return await client.post("/api/v1/auth/demo", json={"portal": portal})


async def _demo_jobs(session) -> int:
    query = select(func.count(Job.id)).join(Organization).where(Organization.slug == "demo")
    return (await session.execute(query)).scalar()


async def test_there_is_no_demo_sign_in_unless_switched_on(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/demo")).json() == {"enabled": False, "active": False}
    assert (await client.post("/api/v1/auth/demo", json={})).status_code == 404


async def test_a_visitor_can_look_but_not_change(
    client: AsyncClient, demo: Settings, db_session_factory
) -> None:
    assert (await _enter(client)).status_code == 200
    jobs = (await client.get("/api/v1/jobs")).json()
    assert len(jobs) == 5
    refused = await client.post("/api/v1/jobs", json={"title": "New job"})
    assert refused.status_code == 403
    assert (await client.post("/api/v1/auth/login", json={})).status_code == 403
    assert (await client.get("/api/v1/admin/audit")).status_code == 403

    applicants = (await client.get(f"/api/v1/jobs/{jobs[0]['id']}/applications")).json()
    if applicants:
        resume = await client.get(f"/api/v1/applications/{applicants[0]['id']}/resume")
        assert resume.content.startswith(b"%PDF")

    async with db_session_factory() as session:
        assert await _demo_jobs(session) == 5
        assert (await session.execute(select(func.count(Document.id)))).scalar() == 12


async def test_chat_changes_nothing_and_is_limited(
    client: AsyncClient, demo: Settings, db_session_factory
) -> None:
    demo.demo_messages_per_hour = 2
    await _enter(client)
    chat = (await client.post("/api/v1/assistant/conversations", json={})).json()
    url = f"/api/v1/assistant/conversations/{chat['id']}/messages"

    first = await client.post(url, json={"message": "Create a job for a Data Engineer in Pune"})
    assert first.status_code == 200, first.text
    await client.post(url, json={"message": "How many jobs are open?"})
    assert (await client.post(url, json={"message": "And closed?"})).status_code == 429

    async with db_session_factory() as session:
        assert await _demo_jobs(session) == 5


async def test_visitors_do_not_see_each_others_chats(
    client: AsyncClient, demo: Settings
) -> None:
    await _enter(client)
    chat = (await client.post("/api/v1/assistant/conversations", json={})).json()
    client.cookies.clear()
    await _enter(client)
    assert (await client.get(f"/api/v1/assistant/conversations/{chat['id']}")).status_code == 404


@pytest.mark.parametrize(
    ("portal", "page"),
    [
        ("admin", "/api/v1/admin/audit"),
        ("interviewer", "/api/v1/interviewer/interviews"),
        ("candidate", "/api/v1/candidate/applications"),
        ("candidate", "/api/v1/candidate/interviews"),
    ],
)
async def test_every_portal_opens_with_examples(
    client: AsyncClient, demo: Settings, portal: str, page: str
) -> None:
    assert (await _enter(client, portal)).status_code == 200
    response = await client.get(page)
    assert response.status_code == 200, response.text
    body = response.json()
    assert any(body.values()) if isinstance(body, dict) else body


async def test_no_portal_can_change_anything(client: AsyncClient, demo: Settings) -> None:
    await _enter(client, "admin")
    assert (await client.patch("/api/v1/organization/settings", json={})).status_code == 403
    await _enter(client, "candidate")
    assert (await client.patch("/api/v1/candidate/profile", json={})).status_code == 403


async def test_the_real_instance_can_offer_the_demo_without_being_one(
    client: AsyncClient, test_settings: Settings
) -> None:
    test_settings.demo_offered = True
    assert (await client.get("/api/v1/demo")).json() == {"enabled": True, "active": False}
    assert (await client.post("/api/v1/auth/demo", json={})).status_code == 404
