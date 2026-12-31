import io

import docx
import pytest
from httpx import AsyncClient
from reportlab.pdfgen import canvas


def make_sample_pdf_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 720, text)
    c.save()
    return buf.getvalue()


def make_sample_docx_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    document = docx.Document()
    document.add_paragraph(text)
    document.save(buf)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_candidate_portal_latest_resume_application_and_consent(
    client: AsyncClient,
) -> None:
    await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@mail.com", "password": "admin@123"},
    )
    job = await client.post(
        "/api/v1/jobs",
        json={
            "title": "Full Stack Engineer",
            "department": "Product",
            "location": "Jaipur",
            "employment_type": "Full-time",
        },
    )
    job_id = job.json()["id"]
    await client.put(
        f"/api/v1/jobs/{job_id}/jd",
        json={"title": "Full Stack Engineer", "content_markdown": "# Join our Product team"},
    )
    await client.post(f"/api/v1/jobs/{job_id}/approve-publish", json={"publish_now": True})
    await client.post("/api/v1/auth/logout")

    # Candidate registers
    reg = await client.post(
        "/api/v1/auth/candidate/register",
        json={
            "email": "raj@example.com",
            "password": "StrongPassword123!",
            "full_name": "Raj Gehlot",
            "location": "Jaipur",
        },
    )
    assert reg.status_code == 201

    # Cannot apply without phone & resume
    no_phone_or_resume = await client.post(
        "/api/v1/candidate/applications",
        json={
            "job_id": job_id,
            "consent_application_processing": True,
            "consent_future_recruitment": False,
        },
    )
    assert no_phone_or_resume.status_code == 400

    # Reject malicious/spoofed resume upload (.exe or bad PDF magic bytes)
    bad_ext = await client.post(
        "/api/v1/candidate/resumes",
        files={"file": ("malware.exe", b"MZ...", "application/octet-stream")},
    )
    assert bad_ext.status_code == 400

    spoofed_pdf = await client.post(
        "/api/v1/candidate/resumes",
        files={"file": ("fake.pdf", b"NOT A REAL PDF", "application/pdf")},
    )
    assert spoofed_pdf.status_code == 400

    # Upload PDF resume then replace with DOCX resume -> ONLY 1 latest resume record kept
    pdf_bytes = make_sample_pdf_bytes("Raj Gehlot - Python FastAPI PostgreSQL Developer")
    pdf_resp = await client.post(
        "/api/v1/candidate/resumes",
        files={"file": ("raj_resume.pdf", pdf_bytes, "application/pdf")},
    )
    assert pdf_resp.status_code == 201
    pdf_doc = pdf_resp.json()
    assert pdf_doc["parse_status"] == "pending"
    parsed = (await client.get("/api/v1/candidate/resumes")).json()[0]
    assert parsed["parse_status"] == "completed"
    assert "Python" in parsed["structured_data"]["skills"]

    docx_bytes = make_sample_docx_bytes("Experienced React and TypeScript engineer with SQL skills")
    docx_resp = await client.post(
        "/api/v1/candidate/resumes",
        files={
            "file": (
                "raj_latest.docx",
                docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert docx_resp.status_code == 201
    docx_doc = docx_resp.json()
    assert docx_doc["id"] == pdf_doc["id"]  # single record replaced in place
    assert docx_doc["filename"] == "raj_latest.docx"

    resumes_list = await client.get("/api/v1/candidate/resumes")
    assert resumes_list.status_code == 200
    assert len(resumes_list.json()) == 1
    assert resumes_list.json()[0]["filename"] == "raj_latest.docx"

    # Must grant application_processing consent to apply
    no_consent = await client.post(
        "/api/v1/candidate/applications",
        json={
            "job_id": job_id,
            "consent_application_processing": False,
            "consent_future_recruitment": False,
        },
    )
    assert no_consent.status_code == 400

    # Apply WITHOUT passing resume_document_id -> automatically attaches latest resume!
    # Also test editable autofilled contact fields + applicant_snapshot
    apply_resp = await client.post(
        "/api/v1/candidate/applications",
        json={
            "job_id": job_id,
            "full_name": "Raj Gehlot",
            "email": "raj.contact@example.com",
            "phone": "+91-9999999999",
            "location": "Jaipur",
            "linkedin_url": "https://linkedin.com/in/rajgehlot",
            "cover_note": "Excited to build HireFlow!",
            "consent_application_processing": True,
            "consent_future_recruitment": True,
        },
    )
    assert apply_resp.status_code == 201
    app_data = apply_resp.json()
    assert app_data["status"] == "submitted"
    assert app_data["resume_document_id"] == docx_doc["id"]

    # Duplicate application blocked
    dup_resp = await client.post(
        "/api/v1/candidate/applications",
        json={
            "job_id": job_id,
            "consent_application_processing": True,
            "consent_future_recruitment": False,
        },
    )
    assert dup_resp.status_code == 400

    # Candidate tracks application and withdraws future_recruitment consent
    tracked = await client.get("/api/v1/candidate/applications")
    assert tracked.status_code == 200
    assert len(tracked.json()) == 1

    withdrawn = await client.post(
        "/api/v1/candidate/consents/future-recruitment",
        json={"granted": False},
    )
    assert withdrawn.status_code == 200
    assert withdrawn.json()["granted"] is False
    assert withdrawn.json()["withdrawn_at"] is not None

    # Admin inspects job applicants and updates status
    await client.post("/api/v1/auth/logout")
    await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@mail.com", "password": "admin@123"},
    )
    applicants = await client.get(f"/api/v1/jobs/{job_id}/applications")
    assert applicants.status_code == 200
    assert len(applicants.json()) == 1
    assert applicants.json()[0]["candidate_email"] == "raj.contact@example.com"
    assert (
        applicants.json()[0]["applicant_snapshot"]["linkedin_url"]
        == "https://linkedin.com/in/rajgehlot"
    )
    assert applicants.json()[0]["future_recruitment_consent"] is False
    app_id = applicants.json()[0]["id"]

    status_upd = await client.patch(
        f"/api/v1/applications/{app_id}/status",
        json={"status": "under_review"},
    )
    assert status_upd.status_code == 200
    assert status_upd.json()["status"] == "under_review"
