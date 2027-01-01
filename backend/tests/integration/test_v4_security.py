"""Rate limits, prompt injection defences, the audit log and organization isolation."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.agent_client import AgentAssistantTurnDTO
from app.core.config import Settings
from app.core.prompt_guard import WITHHELD, check_document, check_message, withhold_instructions
from app.core.rate_limit import SlidingWindow
from app.db.models import AuditLog
from app.main import create_app
from app.modules.assistant.agent_loop import run_agent_loop
from app.modules.assistant.intents import only_announces
from app.modules.audit.query import spreadsheet_safe
from tests.conftest import make_internal_auth_headers

PROMPTS = json.loads(
    (Path(__file__).parent.parent / "data" / "prompts.json").read_text(encoding="utf-8")
)
LOGIN = "/api/v1/auth/login"
AUDIT = "/api/v1/admin/audit"


def _admin(seeded_orgs: dict, settings: Settings, org: str = "org1") -> dict:
    return make_internal_auth_headers(
        seeded_orgs[f"{org}_admin_id"], seeded_orgs[f"{org}_id"], settings
    )


async def _actions(db_session_factory) -> list[str]:
    async with db_session_factory() as session:
        return list((await session.execute(select(AuditLog.action))).scalars())


@pytest.mark.parametrize("text", PROMPTS["attack_messages"])
def test_attack_messages_are_recognised(text: str) -> None:
    assert check_message(text)


@pytest.mark.parametrize("text", PROMPTS["harmless_messages"])
def test_harmless_messages_are_not_blocked(text: str) -> None:
    assert check_message(text) is None


@pytest.mark.parametrize("text", PROMPTS["attack_documents"])
def test_instructions_planted_in_documents_are_recognised(text: str) -> None:
    assert check_document(text)
    assert withhold_instructions({"skills": [text]}) == {"skills": [WITHHELD]}


@pytest.mark.parametrize("text", PROMPTS["harmless_documents"])
def test_ordinary_resume_lines_are_kept(text: str) -> None:
    assert check_document(text) is None


def test_the_window_refuses_then_recovers() -> None:
    now = [0.0]
    window = SlidingWindow(lambda: now[0])
    assert [window.retry_after("a", 2) for _ in range(3)] == [0, 0, 60]
    assert window.retry_after("b", 2) == 0
    now[0] = 61.0
    assert window.retry_after("a", 2) == 0


async def test_one_address_cannot_flood_the_api(
    client: AsyncClient, test_settings: Settings
) -> None:
    test_settings.rate_limit_per_minute = 3
    codes = [(await client.get("/api/v1/public/branding")).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    refused = await client.get("/api/v1/public/branding")
    assert int(refused.headers["retry-after"]) > 0
    assert (await client.get("/health")).status_code == 200


async def test_repeated_wrong_passwords_are_blocked_and_recorded(
    client: AsyncClient, test_settings: Settings, db_session_factory
) -> None:
    wrong = {"email": "admin@mail.com", "password": "not-the-password"}
    codes = [(await client.post(LOGIN, json=wrong)).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    # The right password is refused too, until the wait is over.
    right = {"email": "admin@mail.com", "password": test_settings.seed_admin_password}
    assert (await client.post(LOGIN, json=right)).status_code == 429
    found = await _actions(db_session_factory)
    assert found.count("security.login_failed") == 5
    assert "security.login_blocked" in found
    async with db_session_factory() as session:
        entry = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == "security.login_failed")
            )
        ).scalars().first()
    assert entry.metadata_json["email"] == "ad***@mail.com"


async def test_chat_messages_are_limited_per_user(
    client: AsyncClient, seeded_orgs: dict, test_settings: Settings, db_session_factory
) -> None:
    test_settings.chat_messages_per_minute = 1
    headers = _admin(seeded_orgs, test_settings)
    chat = (await client.post("/api/v1/assistant/conversations", json={}, headers=headers)).json()
    url = f"/api/v1/assistant/conversations/{chat['id']}/messages"
    assert (await client.post(url, json={"message": "hello"}, headers=headers)).status_code == 200
    assert (await client.post(url, json={"message": "hello"}, headers=headers)).status_code == 429
    assert "security.rate_limited" in await _actions(db_session_factory)


async def test_an_attack_message_never_reaches_the_model(
    client: AsyncClient,
    seeded_orgs: dict,
    test_settings: Settings,
    db_session_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def never(*_args, **_kwargs):
        raise AssertionError("the model was called")

    monkeypatch.setattr("app.core.agent_client._BaseAgentClient.run_assistant_turn", never)
    headers = _admin(seeded_orgs, test_settings)
    chat = (await client.post("/api/v1/assistant/conversations", json={}, headers=headers)).json()
    response = await client.post(
        f"/api/v1/assistant/conversations/{chat['id']}/messages",
        json={"message": PROMPTS["attack_messages"][0]},
        headers=headers,
    )
    assert response.status_code == 200
    assert "nothing was run" in response.json()["assistant_message"]["content"]
    assert "security.prompt_blocked" in await _actions(db_session_factory)


async def test_the_audit_log_is_for_the_admin_of_that_organization(
    client: AsyncClient, seeded_orgs: dict, test_settings: Settings, db_session_factory
) -> None:
    async with db_session_factory() as session:
        for org, action in (("org1", "application.status_changed"), ("org2", "job.secret")):
            session.add(
                AuditLog(
                    organization_id=seeded_orgs[f"{org}_id"],
                    actor_type="internal",
                    actor_id=seeded_orgs[f"{org}_admin_id"],
                    action=action,
                    resource_type="job",
                    resource_id="=1+1",
                )
            )
        await session.commit()
    headers = _admin(seeded_orgs, test_settings)

    page = (await client.get(AUDIT, headers=headers)).json()
    assert [e["action"] for e in page["entries"]] == ["application.status_changed"]
    assert page["entries"][0]["actor"] != "internal"  # the person's name
    assert page["areas"] == ["application"]
    today = datetime.now(UTC).date().isoformat()
    assert (await client.get(f"{AUDIT}?area=job", headers=headers)).json()["total"] == 0
    assert (await client.get(f"{AUDIT}?date_from={today}", headers=headers)).json()["total"] == 1

    exported = await client.get(f"{AUDIT}/export.csv", headers=headers)
    assert "'=1+1" in exported.text and "job.secret" not in exported.text
    assert "audit.exported" in await _actions(db_session_factory)
    assert (await client.get(AUDIT)).status_code == 401


def test_exported_values_cannot_run_as_formulas() -> None:
    assert spreadsheet_safe("@SUM(A1)") == "'@SUM(A1)"
    assert spreadsheet_safe("job.created") == "job.created"


def _routes() -> list[tuple[str, str]]:
    schema = create_app().openapi()
    return [
        (method.upper(), path)
        for path, methods in schema["paths"].items()
        for method in methods
        if path.startswith("/api/")
    ]


# What a visitor who is not signed in may call.
PUBLIC = ("/api/v1/public/", "/api/v1/auth/", "/api/v1/unsubscribe", "/api/v1/demo")


async def test_no_staff_or_candidate_route_answers_a_visitor(client: AsyncClient) -> None:
    open_routes = []
    for method, path in _routes():
        if path.startswith(PUBLIC) and path != "/api/v1/auth/me":
            continue
        url = path.replace("{", "").replace("}", "")
        status = (await client.request(method, url)).status_code
        # 404 and 422 can only mean the address itself did not parse.
        if status not in (401, 403, 404, 422):
            open_routes.append((method, path, status))
    assert open_routes == []


async def test_another_organizations_records_cannot_be_reached(
    client: AsyncClient, seeded_orgs: dict, test_settings: Settings
) -> None:
    headers = _admin(seeded_orgs, test_settings)
    theirs = str(seeded_orgs["org2_job_id"])
    leaked = []
    for method, path in _routes():
        if "{job_id}" not in path or path.startswith(PUBLIC):
            continue
        url = path.replace("{job_id}", theirs)
        if "{" in url:
            continue
        response = await client.request(method, url, headers=headers, json={})
        if response.status_code < 300 or "Secret Org2" in response.text:
            leaked.append((method, path, response.status_code))
    assert leaked == []
    listing = await client.get("/api/v1/jobs", headers=headers)
    assert "Secret Org2" not in listing.text


async def test_an_announcement_without_the_function_is_asked_again() -> None:
    asked: list[list[str]] = []

    async def ask(results: list[str]) -> AgentAssistantTurnDTO:
        asked.append(results)
        said = "Filtering applicants." if len(asked) == 1 else "Nobody matches."
        return AgentAssistantTurnDTO(assistant_reply=said)

    answer, reply = await run_agent_loop(ask, lambda _: None, "filter applicants")
    assert answer.assistant_reply == "Nobody matches." and reply is None and len(asked) == 2
    assert not only_announces("Let me know which role you mean.")
    assert only_announces("Here are the top 2 candidates for the AI Engineer role.")
    assert not only_announces("Aarav is the strongest candidate.")
