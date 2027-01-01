"""Writes the application's settings from AWS Parameter Store into files only root can read."""

import json
import os
import subprocess
from pathlib import Path

ROOT = Path("/opt/hireflow")
PREFIX = "/hireflow/env/"
GOOGLE_KEY = "GOOGLE_SERVICE_ACCOUNT_JSON"


def parameters() -> dict[str, str]:
    output = subprocess.run(
        ["aws", "ssm", "get-parameters-by-path", "--path", PREFIX, "--with-decryption",
         "--output", "json"],
        check=True, capture_output=True, text=True,
    ).stdout
    return {p["Name"].removeprefix(PREFIX): p["Value"] for p in json.loads(output)["Parameters"]}


def quoted(value: str) -> str:
    """Single quotes stop Docker Compose from expanding "$" inside passwords."""
    return "'" + value.replace("'", "\\'") + "'"


def main() -> None:
    os.umask(0o077)
    values = parameters()
    secrets = ROOT / "secrets"
    secrets.mkdir(exist_ok=True)
    google = values.pop(GOOGLE_KEY, None)
    if google:
        key_file = secrets / "google.json"
        key_file.write_text(google, encoding="utf-8")
        os.chown(secrets, 1000, 1000)
        os.chown(key_file, 1000, 1000)
    lines = [f"{name}={quoted(value)}" for name, value in sorted(values.items())]
    (ROOT / "app.env").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
