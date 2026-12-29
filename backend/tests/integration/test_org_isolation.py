from pathlib import Path

import pytest
from httpx import AsyncClient

from app.core.config import Settings
from app.core.providers import InMemoryCacheProvider, LocalStorageProvider
from tests.conftest import make_internal_auth_headers


@pytest.mark.asyncio
async def test_cross_organization_data_never_leaks(
    client: AsyncClient,
    seeded_orgs: dict,
    test_settings: Settings,
) -> None:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@mail.com", "password": "admin@123"},
    )
    assert resp.status_code == 200

    # Org 1 Admin creates a job in Org 1 (client-supplied organization_id is ignored)
    create_resp = await client.post(
        "/api/v1/jobs",
        json={
            "title": "Org1 Backend Engineer",
            "department": "Engineering",
            "location": "Jaipur",
            "employment_type": "Full-time",
            "organization_id": str(seeded_orgs["org2_id"]),
        },
    )
    assert create_resp.status_code == 201
    org1_job = create_resp.json()
    assert org1_job["organization_id"] == str(seeded_orgs["org1_id"])

    # Org 1 Admin listing jobs NEVER sees Org 2's published job
    list_resp = await client.get("/api/v1/jobs")
    assert list_resp.status_code == 200
    titles = [c["title"] for c in list_resp.json()]
    assert "Org1 Backend Engineer" in titles
    assert "Secret Org2 Staff Engineer" not in titles

    # Org 1 Admin attempting direct ID access to Org 2's job receives 404
    org2_job_id = seeded_orgs["org2_job_id"]
    direct_resp = await client.get(f"/api/v1/jobs/{org2_job_id}")
    assert direct_resp.status_code == 404

    # Public portal only exposes Org 1 jobs, never Org 2 jobs
    public_resp = await client.get("/api/v1/public/jobs")
    assert public_resp.status_code == 200
    public_titles = [j["title"] for j in public_resp.json()]
    assert "Secret Org2 Staff Engineer" not in public_titles

    # Org 2 Admin using Org 2 token sees Org 2 job and NOT Org 1 job
    client.cookies.clear()
    org2_headers = make_internal_auth_headers(
        seeded_orgs["org2_admin_id"], seeded_orgs["org2_id"], test_settings
    )
    org2_list = await client.get("/api/v1/jobs", headers=org2_headers)
    assert org2_list.status_code == 200
    org2_titles = [c["title"] for c in org2_list.json()]
    assert "Secret Org2 Staff Engineer" in org2_titles
    assert "Org1 Backend Engineer" not in org2_titles

    org2_cross = await client.get(f"/api/v1/jobs/{org1_job['id']}", headers=org2_headers)
    assert org2_cross.status_code == 404


@pytest.mark.asyncio
async def test_storage_and_cache_enforce_organization_isolation(
    tmp_path: Path,
    seeded_orgs: dict,
) -> None:
    storage = LocalStorageProvider(str(tmp_path / "isolated_store"))
    org1 = seeded_orgs["org1_id"]
    org2 = seeded_orgs["org2_id"]

    key = await storage.put_object(
        organization_id=org1,
        relative_path="resumes/sample.pdf",
        data=b"%PDF-1.4 sample",
        content_type="application/pdf",
    )
    assert key.startswith(f"orgs/{org1}/")
    assert await storage.get_object(organization_id=org1, storage_key=key) == b"%PDF-1.4 sample"

    with pytest.raises(PermissionError):
        await storage.get_object(organization_id=org2, storage_key=key)

    cache = InMemoryCacheProvider()
    await cache.set(organization_id=org1, key="branding", value="org1-val")
    assert await cache.get(organization_id=org1, key="branding") == "org1-val"
    assert await cache.get(organization_id=org2, key="branding") is None
