import io

import pytest
from httpx import AsyncClient
from pypdf import PdfReader

from tests.integration.test_matching import _apply
from tests.integration.test_v1_behaviour import ADMIN, _publish_job


def _pdf_text(content: bytes) -> str:
    return " ".join(page.extract_text() for page in PdfReader(io.BytesIO(content)).pages)


@pytest.mark.asyncio
async def test_candidate_and_shortlist_reports(client: AsyncClient) -> None:
    job_id = await _publish_job(client)
    job = f"/api/v1/jobs/{job_id}"
    await client.patch(job, json={"requirements": {"must_have_skills": ["Python"]}})
    await _apply(client, job_id, "Asha <b>Rao</b>", "asha@example.com", "Python developer")
    await _apply(client, job_id, "Other Person", "other@example.com", "Graphic designer")
    shortlist = f"{job}/shortlist-report"
    assert (await client.get(shortlist)).status_code in (401, 403)  # a candidate

    client.cookies.clear()
    await client.post("/api/v1/auth/login", json=ADMIN)
    rows = (await client.get(f"{job}/applications")).json()
    app_id = next(r["id"] for r in rows if r["candidate_email"] == "asha@example.com")
    assert (await client.get(shortlist)).status_code == 400  # nobody shortlisted yet

    report = await client.get(f"/api/v1/applications/{app_id}/report")
    assert report.headers["content-type"] == "application/pdf"
    assert report.headers["cache-control"] == "no-store"
    text = _pdf_text(report.content)
    assert "Asha <b>Rao</b>" in text  # shown as text, not treated as markup
    assert "Not assessed" in text

    await client.post(f"{job}/ranking")
    for status in ("under_review", "shortlisted"):
        await client.patch(f"/api/v1/applications/{app_id}/status", json={"status": status})
    text = _pdf_text((await client.get(shortlist)).content)
    assert "Shortlist Report" in text
    assert "100% match" in text
    assert "Other Person" not in text

    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    ).json()["id"]
    reply = (
        await client.post(
            f"/api/v1/assistant/conversations/{conv}/messages",
            json={"message": "generate the shortlist report"},
        )
    ).json()["assistant_message"]
    assert reply["metadata_json"]["download"]["path"] == shortlist
