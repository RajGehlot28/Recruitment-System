"""How the S3 storage connects: keys locally, the machine's role in production."""

import boto3
import pytest

from app.core.config import Settings
from app.core.providers import S3StorageProvider


@pytest.mark.parametrize(
    ("app_env", "key", "expected_key", "may_create_bucket"),
    [("development", "local-key", "local-key", True), ("production", "", None, False)],
)
def test_keys_and_bucket_creation_follow_the_environment(
    monkeypatch: pytest.MonkeyPatch,
    app_env: str,
    key: str,
    expected_key: str | None,
    may_create_bucket: bool,
) -> None:
    given: dict = {}
    monkeypatch.setattr(boto3, "client", lambda _name, **options: given.update(options))
    storage = S3StorageProvider(
        Settings(app_env=app_env, s3_access_key=key, s3_secret_key=key, s3_endpoint_url="")
    )
    assert given["aws_access_key_id"] == given["aws_secret_access_key"] == expected_key
    assert given["endpoint_url"] is None
    assert storage._bucket_checked is not may_create_bucket
