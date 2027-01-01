"""Interviews, messages, offers and the chatbot functions that drive them."""

from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest
from httpx import AsyncClient

from app.core.clock import zone
from app.core.config import Settings
from app.modules.assistant.hiring_tools import slots_named
from app.modules.assistant.intents import asks_about_replies, asks_something, only_asks
from app.modules.evaluation.service import sandbox_settings
from app.modules.integrations.calendar import (
    CalendarEvent,
    NoCalendar,
    add_to_calendar_link,
    build_calendar,
)
from app.modules.integrations.email import build_email_sender
from app.modules.integrations.inbox import NoInbox, Reply, build_inbox, parse_reply
from app.modules.integrations.meetings import NoMeetings, build_meetings
from app.modules.integrations.sheets import CsvSheet, build_sheet, safe_cell
from app.modules.interviews.service import safe_link
from tests.integration.test_assistant_applicants import _apply
from tests.integration.test_v1_behaviour import ADMIN, _publish_job

PASSWORD = "Password123!"
INTERVIEWER = {"email": "ivy@example.com", "password": PASSWORD}
RECRUITER = {"email": "rita@example.com", "password": PASSWORD}
ASHA = {"email": "asha@example.com", "password": PASSWORD}


def _at(days: int, hour: int = 10) -> str:
    moment = datetime.now(UTC) + timedelta(days=days)
    return moment.replace(hour=hour, minute=0, second=0, microsecond=0).isoformat()


async def _login(client: AsyncClient, who: dict, candidate: bool = False) -> None:
    client.cookies.clear()
    path = "/api/v1/auth/candidate/login" if candidate else "/api/v1/auth/login"
    assert (await client.post(path, json=who)).status_code == 200


async def _setup(client: AsyncClient) -> tuple[str, str, str]:
    """A published job, one applicant moved to shortlisted, an interviewer and a recruiter."""
    job_id = await _publish_job(client)
    for person, role in ((INTERVIEWER, "interviewer"), (RECRUITER, "recruiter")):
        created = await client.post(
            "/api/v1/admin/users",
            json={**person, "full_name": person["email"].split("@")[0].title(), "roles": [role]},
        )
        assert created.status_code == 201
    await _apply(client, job_id, "Asha Rao", ASHA["email"])
    await _login(client, RECRUITER)
    application = (await client.get(f"/api/v1/jobs/{job_id}/applications")).json()[0]["id"]
    for status in ("under_review", "shortlisted"):
        await client.patch(f"/api/v1/applications/{application}/status", json={"status": status})
    interviewer = (await client.get("/api/v1/interviewers")).json()[0]["id"]
    return job_id, application, interviewer


async def _status(client: AsyncClient, job_id: str) -> str:
    return (await client.get(f"/api/v1/jobs/{job_id}/applications")).json()[0]["status"]


@pytest.mark.asyncio
async def test_interview_feedback_offer_and_acceptance(client: AsyncClient) -> None:
    job_id, application, interviewer = await _setup(client)
    interviews = f"/api/v1/applications/{application}/interviews"
    body = {"interviewer_id": interviewer, "start": _at(2)}

    past = await client.post(interviews, json={**body, "start": _at(-1)})
    assert past.status_code == 400
    insecure = await client.post(interviews, json={**body, "meeting_url": "http://x.example"})
    assert insecure.status_code == 400

    booked = await client.post(
        interviews, json={**body, "meeting_url": "https://meet.example.com/abc"}
    )
    assert booked.status_code == 201, booked.text
    # No mail account is connected, so nothing may claim to be delivered.
    assert any("NOT delivered" in note for note in booked.json()["notes"])
    assert await _status(client, job_id) == "interview_scheduled"
    assert (await client.post(interviews, json=body)).status_code == 400  # already open
    interview = booked.json()["id"]

    # Only the assigned interviewer sees it and records feedback.
    feedback = {"rating": 4, "recommendation": "hire", "notes": "Solid SQL and clear answers."}
    give = f"/api/v1/interviewer/interviews/{interview}/feedback"
    assert (await client.post(give, json=feedback)).status_code == 403
    await _login(client, INTERVIEWER)
    mine = (await client.get("/api/v1/interviewer/interviews")).json()
    assert mine["upcoming_count"] == 1
    resume = await client.get(f"/api/v1/interviewer/interviews/{interview}/resume")
    assert resume.status_code == 200 and resume.content.startswith(b"%PDF")
    assert (await client.get(f"/api/v1/jobs/{job_id}/applications")).status_code == 403
    assert (await client.post(give, json=feedback)).status_code == 200

    await _login(client, RECRUITER)
    assert await _status(client, job_id) == "under_evaluation"
    offer_url = f"/api/v1/applications/{application}/offer"
    offer_body = {"salary": "12 LPA", "start_date": str(date.today() + timedelta(days=30))}
    assert (await client.post(offer_url, json=offer_body)).status_code == 400  # not selected
    await client.patch(f"/api/v1/applications/{application}/status", json={"status": "selected"})
    offer = (await client.post(offer_url, json=offer_body)).json()
    assert "12 LPA" in offer["letter"] and offer["status"] == "draft"

    await _login(client, ASHA, candidate=True)
    assert (await client.get("/api/v1/candidate/offers")).json() == []  # a draft is private

    await _login(client, RECRUITER)
    assert (await client.post(f"/api/v1/offers/{offer['id']}/send")).status_code == 200
    assert (await client.post(f"/api/v1/offers/{offer['id']}/send")).status_code == 400
    assert await _status(client, job_id) == "offered"

    await _login(client, ASHA, candidate=True)
    mine = (await client.get("/api/v1/candidate/offers")).json()
    assert [o["status"] for o in mine] == ["sent"]
    visible = (await client.get("/api/v1/candidate/interviews")).json()
    assert "feedback_rating" not in visible[0]
    respond = f"/api/v1/candidate/offers/{offer['id']}/respond"
    assert (await client.post(respond, json={"accept": True})).json()["status"] == "accepted"
    assert (await client.post(respond, json={"accept": False})).status_code == 400
    await _login(client, RECRUITER)
    report = await client.get(f"/api/v1/applications/{application}/final-report")
    assert report.content.startswith(b"%PDF")
    figures = (await client.get("/api/v1/analytics")).json()
    assert figures["offer_acceptance_pct"] == 100.0
    assert figures["connected"]["email"] is False


@pytest.mark.asyncio
async def test_offered_times_are_answered_by_email_and_booked_by_the_recruiter(
    client: AsyncClient,
) -> None:
    job_id, application, interviewer = await _setup(client)
    proposed = await client.post(
        f"/api/v1/applications/{application}/interviews",
        json={"interviewer_id": interviewer, "slots": [_at(3, 9), _at(3, 14)]},
    )
    interview = proposed.json()["id"]

    await _login(client, ASHA, candidate=True)
    # Nothing to show or choose until the recruiter has booked a time.
    assert (await client.get("/api/v1/candidate/interviews")).json() == []

    await _login(client, RECRUITER)
    booked = await client.post(f"/api/v1/interviews/{interview}/reschedule", json={"start": _at(5)})
    assert booked.json()["status"] == "scheduled"
    await _login(client, ASHA, candidate=True)
    assert len((await client.get("/api/v1/candidate/interviews")).json()) == 1
    await _login(client, RECRUITER)
    cancelled = await client.post(f"/api/v1/interviews/{interview}/cancel")
    assert cancelled.json()["status"] == "cancelled"


@pytest.mark.asyncio
async def test_chatbot_proposes_and_acts_only_after_confirm(client: AsyncClient) -> None:
    job_id, application, _ = await _setup(client)
    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    ).json()["id"]

    async def say(message: str) -> dict:
        response = await client.post(
            f"/api/v1/assistant/conversations/{conv}/messages", json={"message": message}
        )
        assert response.status_code == 200, response.text
        return response.json()["assistant_message"]

    async def booked() -> list:
        return (await client.get(f"/api/v1/applications/{application}/interviews")).json()

    asked = await say("schedule an interview for Asha Rao")
    assert "When should" in asked["content"]  # no time is ever invented

    when = (datetime.now(UTC) + timedelta(days=4)).strftime("%Y-%m-%dT11:00")
    proposal = await say(f"schedule an interview for Asha Rao on {when} with Ivy")
    assert proposal["metadata_json"]["pending_status"][0]["type"] == "interview"
    assert await booked() == []
    done = await say("Confirm")
    assert "Interview scheduled" in done["content"]
    assert (await booked())[0]["status"] == "scheduled"

    mail = await say("send Asha Rao an email saying your documents are received, thank you")
    assert "Not sent yet" in mail["content"]
    drafts = f"/api/v1/applications/{application}/drafts"
    assert "draft" in {d["status"] for d in (await client.get(drafts)).json()}
    sent = await say("Confirm")
    assert "NOT delivered" in sent["content"]

    again = await say("send Asha Rao an email saying your documents are received, thank you")
    assert again["metadata_json"]["pending_status"]
    assert "already sent" in (await say("Confirm"))["content"]

    assert "Interview kit" in (await say("make interview questions"))["content"]
    assert "Hiring figures" in (await say("show hiring analytics"))["content"]
    research = await say("research skills for a data engineer")
    assert "https://example.com/" in research["content"]
    refused = await say("research Asha Rao")
    assert "do not search the web for candidates" in refused["content"]
    assert "Noted" in (await say("remember we prefer candidates who write tests"))["content"]
    none = await say("who has more than 4 years of experience?")
    assert "0 of 1" in none["content"]

    cancel = await say("cancel the interview with Asha Rao")
    assert cancel["metadata_json"]["pending_status"][0]["type"] == "cancel_interview"
    await say("cancel")
    assert (await booked())[0]["status"] == "scheduled"


@pytest.mark.asyncio
async def test_sheet_edits_are_requests_not_changes(client: AsyncClient, test_settings) -> None:
    job_id, _, _ = await _setup(client)
    first = (await client.post("/api/v1/sheets/sync")).json()
    assert first["rows"] == 1 and first["changes"] == []

    from pathlib import Path

    sheet = Path(test_settings.local_storage_path) / "sheets" / "hireflow.csv"
    sheet.write_text(sheet.read_text().replace("shortlisted", "hired"))
    second = (await client.post("/api/v1/sheets/sync")).json()
    assert [(c["from"], c["to"]) for c in second["changes"]] == [("shortlisted", "hired")]
    assert await _status(client, job_id) == "shortlisted"


@pytest.mark.asyncio
async def test_hiring_endpoints_need_the_right_role(client: AsyncClient) -> None:
    client.cookies.clear()
    for path in ("/api/v1/analytics", "/api/v1/offers", "/api/v1/candidate/offers"):
        assert (await client.get(path)).status_code == 401
    await client.post("/api/v1/auth/login", json=ADMIN)
    assert (await client.get("/api/v1/candidate/offers")).status_code == 403
    assert (await client.get("/api/v1/interviewer/interviews")).status_code == 403


def test_outside_formats_cannot_be_injected() -> None:
    assert safe_cell("=HYPERLINK('http://bad')").startswith("'=")
    start = datetime(2027, 1, 4, 5, 30, tzinfo=UTC)
    link = add_to_calendar_link(CalendarEvent("Role & more", start, 30))
    assert "text=Role+%26+more" in link and "20270104T053000Z%2F20270104T060000Z" in link
    for url in ("javascript:alert(1)", "http://example.com", "https://"):
        with pytest.raises(ValueError):
            safe_link(url)


@pytest.mark.asyncio
async def test_a_person_is_found_in_the_job_they_applied_to(client: AsyncClient) -> None:
    _, application, _ = await _setup(client)
    other = await _publish_job(client)
    await client.patch(f"/api/v1/jobs/{other}", json={"title": "Data Engineer"})
    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": other})
    ).json()["id"]
    when = (datetime.now(UTC) + timedelta(days=4)).strftime("%Y-%m-%dT11:00")
    response = await client.post(
        f"/api/v1/assistant/conversations/{conv}/messages",
        json={"message": f"schedule an interview for Asha Rao on {when} with Ivy"},
    )
    reply = response.json()["assistant_message"]
    assert reply["content"].startswith("For the **")
    assert reply["metadata_json"]["pending_status"][0]["application_id"] == application


@pytest.mark.asyncio
async def test_resume_search_quotes_the_resume(client: AsyncClient) -> None:
    job_id, _, _ = await _setup(client)
    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    ).json()["id"]

    async def say(message: str) -> str:
        response = await client.post(
            f"/api/v1/assistant/conversations/{conv}/messages", json={"message": message}
        )
        return response.json()["assistant_message"]["content"]

    found = await say("search resumes for python")
    assert "Asha Rao" in found and "Python developer" in found
    assert "no resume" in await say("search resumes for welding")


@pytest.mark.asyncio
async def test_unsubscribe_link_only_opts_out(
    client: AsyncClient, test_settings, db_session_factory
) -> None:
    job_id, application, _ = await _setup(client)
    await _login(client, ASHA, candidate=True)

    from app.modules.messaging.unsubscribe import create_token, read_token

    session_cookie = next(iter(client.cookies.values()))
    with pytest.raises(ValueError):
        read_token(test_settings, session_cookie)  # a sign-in token is not accepted here

    await _login(client, RECRUITER)
    organization_id = (await client.get("/api/v1/auth/me")).json()["organization_id"]
    rows = (await client.get(f"/api/v1/jobs/{job_id}/applications")).json()
    token = create_token(test_settings, UUID(organization_id), UUID(rows[0]["candidate_id"]))
    client.cookies.clear()
    url = "/api/v1/public/unsubscribe"
    assert (await client.post(url, json={"token": token + "x"})).status_code == 400
    assert (await client.post(url, json={"token": token})).status_code == 200
    from app.db.models import Candidate

    async with db_session_factory() as session:
        candidate = await session.get(Candidate, UUID(rows[0]["candidate_id"]))
        assert candidate.email_opt_out is True


@pytest.mark.asyncio
async def test_two_step_request_ranks_then_only_proposes(client: AsyncClient) -> None:
    job_id = await _publish_job(client)
    await client.patch(
        f"/api/v1/jobs/{job_id}", json={"requirements": {"must_have_skills": ["Python"]}}
    )
    await _apply(client, job_id, "Asha Rao", ASHA["email"])
    await _login(client, ADMIN)
    application = (await client.get(f"/api/v1/jobs/{job_id}/applications")).json()[0]["id"]
    await client.patch(
        f"/api/v1/applications/{application}/status", json={"status": "under_review"}
    )
    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    ).json()["id"]
    response = await client.post(
        f"/api/v1/assistant/conversations/{conv}/messages",
        json={"message": "shortlist the top 1"},
    )
    reply = response.json()["assistant_message"]
    pending = reply["metadata_json"]["pending_status"]
    assert [(p["type"], p["to"]) for p in pending] == [("status", "shortlisted")]
    assert await _status(client, job_id) == "under_review"  # nothing changed yet


@pytest.mark.asyncio
async def test_chat_never_swaps_the_interviewer_or_previews_an_old_address(
    client: AsyncClient, db_session_factory
) -> None:
    job_id, application, _ = await _setup(client)
    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    ).json()["id"]

    async def say(message: str) -> dict:
        response = await client.post(
            f"/api/v1/assistant/conversations/{conv}/messages", json={"message": message}
        )
        return response.json()["assistant_message"]

    when = (datetime.now(UTC) + timedelta(days=4)).strftime("%Y-%m-%dT11:00")
    wrong = await say(f"schedule an interview for Asha Rao on {when} with Bob")
    assert "no active interviewer called bob" in wrong["content"].lower()
    assert not wrong["metadata_json"].get("pending_status")

    await client.patch(f"/api/v1/applications/{application}/status", json={"status": "rejected"})
    refused = await say(f"schedule an interview for Asha Rao on {when} with Ivy")
    assert "which is final" in refused["content"]

    # The address shown is the one the candidate has now, not the one they applied with.
    from sqlalchemy import update

    from app.db.models import Candidate

    async with db_session_factory() as session, session.begin():
        await session.execute(
            update(Candidate)
            .where(Candidate.email == ASHA["email"])
            .values(email="new@example.com")
        )
    mail = await say("send Asha Rao an email saying your documents are received, thank you")
    assert "(new@example.com)" in mail["content"]


def test_the_tests_are_cut_off_from_real_services(test_settings) -> None:
    from app.core.config import get_settings

    for settings in (test_settings, get_settings()):
        assert settings.database_url.startswith("sqlite")
        assert not (settings.smtp_password or settings.zoom_client_secret)
        assert not (settings.google_service_account_file or settings.google_sheet_id)


def test_questions_and_orders_in_one_message_are_told_apart() -> None:
    assert only_asks("should we shortlist Asha? is Ravi better?")
    assert not only_asks("who is the strongest? shortlist them")
    assert asks_something("shortlist Asha, does that send an invite?")


@pytest.mark.asyncio
async def test_chat_reads_replies_from_applicants_only(
    client: AsyncClient, monkeypatch
) -> None:
    asked: list[str] = []

    class FakeInbox(NoInbox):
        connected = True

        async def replies_from(self, senders, since):
            asked.extend(senders)
            return {ASHA["email"]: [Reply(None, "Re: interview", "11am on Monday works.")]}

    monkeypatch.setattr(
        "app.modules.assistant.hiring_tools.build_inbox", lambda settings: FakeInbox()
    )
    job_id, _, _ = await _setup(client)
    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    ).json()["id"]
    response = await client.post(
        f"/api/v1/assistant/conversations/{conv}/messages",
        json={"message": "did Asha Rao reply to the email?"},
    )
    content = response.json()["assistant_message"]["content"]
    assert "> 11am on Monday works." in content and "No email was sent" not in content
    assert asked == [ASHA["email"]]


def test_a_reply_keeps_only_the_new_text_of_the_real_sender() -> None:
    raw = (
        b"From: Asha <asha@example.com>\r\nSubject: Re: interview\r\n\r\n"
        b"Monday works.\r\n\r\nOn Fri, 1 Jan 2027 HireFlow <hr@example.com> wrote:\r\n"
        b"> Pick one\r\n"
    )
    reply = parse_reply(raw, "asha@example.com")
    assert reply is not None and reply.text == "Monday works."
    assert parse_reply(raw, "sha@example.com") is None


@pytest.mark.asyncio
async def test_chat_offers_new_times_without_booking_one(client: AsyncClient) -> None:
    job_id, application, interviewer = await _setup(client)
    url = f"/api/v1/applications/{application}/interviews"
    await client.post(url, json={"interviewer_id": interviewer, "slots": [_at(3, 9), _at(3, 14)]})
    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    ).json()["id"]

    async def say(message: str) -> str:
        response = await client.post(
            f"/api/v1/assistant/conversations/{conv}/messages", json={"message": message}
        )
        return response.json()["assistant_message"]["content"]

    first, second = (
        (datetime.now(UTC) + timedelta(days=days)).strftime("%Y-%m-%dT11:00") for days in (6, 7)
    )
    asked = await say(f"schedule an interview for Asha Rao on {first} or {second}")
    assert "these times" in asked
    assert "offered times" in await say("Confirm")
    interviews = (await client.get(url)).json()
    assert [i["status"] for i in interviews] == ["proposed"]


@pytest.mark.asyncio
async def test_the_time_chosen_by_reply_is_booked_after_confirm(
    client: AsyncClient, monkeypatch
) -> None:
    job_id, application, interviewer = await _setup(client)
    url = f"/api/v1/applications/{application}/interviews"
    first, second = _at(3, 9), _at(4, 14)
    await client.post(url, json={"interviewer_id": interviewer, "slots": [first, second]})
    chosen = datetime.fromisoformat(second).astimezone(zone())

    class FakeInbox(NoInbox):
        connected = True

        async def replies_from(self, senders, since):
            text = f"{chosen.day} {chosen:%b} works for me."
            return {ASHA["email"]: [Reply(None, "Re: interview", text)]}

    monkeypatch.setattr(
        "app.modules.assistant.hiring_tools.build_inbox", lambda settings: FakeInbox()
    )
    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    ).json()["id"]

    async def say(message: str) -> str:
        response = await client.post(
            f"/api/v1/assistant/conversations/{conv}/messages", json={"message": message}
        )
        return response.json()["assistant_message"]["content"]

    asked = await say("schedule Asha Rao's interview at the time they chose")
    assert "works for me" in asked and "Book" in asked
    assert "Interview scheduled" in await say("Confirm")
    booked = (await client.get(url)).json()[0]
    assert booked["status"] == "scheduled"
    assert booked["scheduled_at"][:13] == datetime.fromisoformat(second).isoformat()[:13]


def test_only_the_offered_time_a_reply_names_is_matched() -> None:
    slots = [
        datetime(2027, 1, 4, 5, 30, tzinfo=UTC),  # Monday 11:00 in Kolkata
        datetime(2027, 1, 5, 9, 30, tzinfo=UTC),  # Tuesday 3 PM
    ]
    assert slots_named("Mon 04 Jan 2027, 11:00 AM works", slots) == slots[:1]
    assert slots_named("3pm is better", slots) == slots[1:]
    assert slots_named("Neither suits me", slots) == []
    assert len(slots_named("Not Monday, Tuesday please", slots)) == 2


@pytest.mark.asyncio
async def test_booking_a_cancelled_time_again_is_announced(client: AsyncClient) -> None:
    _, application, interviewer = await _setup(client)
    url = f"/api/v1/applications/{application}/interviews"
    body = {"interviewer_id": interviewer, "start": _at(3, 9)}
    first = await client.post(url, json=body)
    assert first.status_code in (200, 201), first.text
    await client.post(f"/api/v1/interviews/{first.json()['id']}/cancel")
    again = await client.post(url, json=body)
    assert "not sent" not in again.text, again.text


def test_reply_questions_always_read_the_mailbox() -> None:
    for text in ("has Asha replied?", "are there any email replies?", "did he respond"):
        assert asks_about_replies(text)
    for text in ("send a reply to Asha", "book the time she replied with", "who is best?"):
        assert not asks_about_replies(text)


def test_an_evaluation_run_is_cut_off_from_outside_accounts() -> None:
    live = Settings(
        smtp_host="smtp.example.com",
        smtp_user="u",
        smtp_password="p",
        google_calendar_id="c",
        google_service_account_file="k",
        google_sheet_id="s",
        zoom_account_id="a",
        zoom_client_id="b",
        zoom_client_secret="c",
    )
    safe = sandbox_settings(live)
    assert not build_email_sender(safe).delivers and not build_inbox(safe).connected
    assert isinstance(build_meetings(safe), NoMeetings)
    assert isinstance(build_calendar(safe), NoCalendar)
    assert isinstance(build_sheet(safe, "eval-sandbox"), CsvSheet)
