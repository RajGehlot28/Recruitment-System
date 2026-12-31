import pytest
from httpx import AsyncClient

from app.core.config import Settings


@pytest.mark.asyncio
async def test_seeded_admin_and_strict_four_role_rbac(
    client: AsyncClient,
    seeded_orgs: dict,
    test_settings: Settings,
) -> None:
    # 1. Seeded admin logs in via HTTP-only cookies
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@mail.com", "password": "admin@123"},
    )
    assert login.status_code == 200
    assert "hf_access_token" in login.cookies
    assert login.json()["roles"] == ["admin"]

    # 2. Admin creates a Recruiter and an Interviewer account
    rec_resp = await client.post(
        "/api/v1/admin/users",
        json={
            "email": "recruiter@example.com",
            "password": "RecruiterPass123!",
            "full_name": "Rita Recruiter",
            "roles": ["recruiter"],
        },
    )
    assert rec_resp.status_code == 201
    assert rec_resp.json()["roles"] == ["recruiter"]

    int_resp = await client.post(
        "/api/v1/admin/users",
        json={
            "email": "interviewer@example.com",
            "password": "InterviewerPass123!",
            "full_name": "Ian Interviewer",
            "roles": ["interviewer"],
        },
    )
    assert int_resp.status_code == 201
    assert int_resp.json()["roles"] == ["interviewer"]

    # Reject creating a second admin or invalid role on internal endpoint
    second_admin = await client.post(
        "/api/v1/admin/users",
        json={
            "email": "admin2@example.com",
            "password": "Password123!",
            "full_name": "Second Admin",
            "roles": ["admin"],
        },
    )
    assert second_admin.status_code == 422

    multi_role = await client.post(
        "/api/v1/admin/users",
        json={
            "email": "multi@example.com",
            "password": "Password123!",
            "full_name": "Multi Role",
            "roles": ["recruiter", "interviewer"],
        },
    )
    assert multi_role.status_code == 422

    bad_role = await client.post(
        "/api/v1/admin/users",
        json={
            "email": "hm@example.com",
            "password": "Password123!",
            "full_name": "No HM",
            "roles": ["hiring_manager"],
        },
    )
    assert bad_role.status_code == 422

    # Branding (company name & brand color) is fixed and cannot be edited
    bad_brand = await client.patch(
        "/api/v1/admin/settings",
        json={"branding": {"company_name": "Changed", "primary_color": "#000000"}},
    )
    assert bad_brand.status_code == 400

    # Admin overview reflects active recruiter & interviewer
    overview = await client.get("/api/v1/admin/overview")
    assert overview.status_code == 200
    data = overview.json()
    assert data["active_recruiters"] == 1
    assert data["active_interviewers"] == 1
    assert data["interviews_count"] == 0

    # 3. Recruiter cannot access Admin endpoints (403), CAN access campaigns
    await client.post("/api/v1/auth/logout")
    rec_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "recruiter@example.com", "password": "RecruiterPass123!"},
    )
    assert rec_login.status_code == 200
    assert (await client.get("/api/v1/admin/users")).status_code == 403
    assert (await client.get("/api/v1/admin/overview")).status_code == 403
    assert (await client.get("/api/v1/jobs")).status_code == 200

    # 4. Interviewer sees 0 incoming interviews placeholder, cannot access campaigns or admin
    await client.post("/api/v1/auth/logout")
    int_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "interviewer@example.com", "password": "InterviewerPass123!"},
    )
    assert int_login.status_code == 200
    assert (await client.get("/api/v1/jobs")).status_code == 403
    assert (await client.get("/api/v1/assistant/conversations")).status_code == 403
    int_view = await client.get("/api/v1/interviewer/interviews")
    assert int_view.status_code == 200
    assert int_view.json()["upcoming_count"] == 0
    assert int_view.json()["past_count"] == 0
    assert int_view.json()["upcoming_interviews"] == []
    assert int_view.json()["past_interviews"] == []

    # 5. Candidate cannot login via internal endpoint or access internal routes
    await client.post("/api/v1/auth/logout")
    cand_reg = await client.post(
        "/api/v1/auth/candidate/register",
        json={
            "email": "alice@example.com",
            "password": "CandidatePass123!",
            "full_name": "Alice Candidate",
        },
    )
    assert cand_reg.status_code == 201
    assert (await client.get("/api/v1/jobs")).status_code == 403
    assert (await client.get("/api/v1/admin/overview")).status_code == 403
    assert (await client.get("/api/v1/interviewer/interviews")).status_code == 403
    assert (await client.get("/api/v1/candidate/profile")).status_code == 200

    # 6. Sessions last 7 days from login/signup and force re-login after 7 days
    from datetime import UTC, datetime, timedelta

    from app.core.security import create_jwt_token, decode_jwt_token

    settings = test_settings  # the settings the app under test signs with
    access_cookie = cand_reg.cookies["hf_access_token"]
    claims = decode_jwt_token(access_cookie, settings)
    assert claims["exp"] - claims["auth_time"] == 7 * 24 * 60 * 60

    await client.post("/api/v1/auth/logout")
    expired_auth_time = int((datetime.now(UTC) - timedelta(days=7, seconds=10)).timestamp())
    expired_token = create_jwt_token(
        subject=claims["sub"],
        organization_id=claims["org_id"],
        account_type="candidate",
        token_kind="access",
        settings=settings,
        auth_time=expired_auth_time,
    )
    me_expired = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert me_expired.status_code == 401
