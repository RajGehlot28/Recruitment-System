"""Puts HireFlow on the server that Terraform created.

Run from the project root with the backend's Python, after `aws login`:
    deploy.py settings              copy secrets from backend/.env to Parameter Store
    deploy.py data <backup folder>  upload an old database dump and resume files
    deploy.py release               upload the code and (re)start the application
    deploy.py backup-check          back up now and prove the backup restores

Secret values are read from files and sent to AWS directly; they are never printed.
"""

import argparse
import io
import json
import secrets
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

import boto3
import botocore.session
from botocore.credentials import RefreshableCredentials

ROOT = Path(__file__).resolve().parents[2]
REGION = "ap-south-1"
PREFIX = "/hireflow/env/"

# Copied from backend/.env when they have a value.
SETTINGS = (
    "DEFAULT_ORG_SLUG", "DEFAULT_ORG_NAME", "SEED_ADMIN_EMAIL",
    "SEED_ADMIN_NAME", "GEMINI_API_KEY", "GEMINI_CHAT_MODEL", "SMTP_HOST", "SMTP_PORT",
    "SMTP_USER", "SMTP_PASSWORD", "EMAIL_FROM", "IMAP_HOST", "GOOGLE_CALENDAR_ID",
    "GOOGLE_SHEET_ID", "ZOOM_ACCOUNT_ID", "ZOOM_CLIENT_ID", "ZOOM_CLIENT_SECRET",
    "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL",
)
# New for this server, so a development secret never works in production.
GENERATED = ("JWT_SECRET_KEY", "AGENT_SERVICE_TOKEN", "SEED_ADMIN_PASSWORD")


def aws_session() -> boto3.Session:
    """Use the CLI's sign-in, including the browser-based one boto3 cannot read itself.

    The CLI hands out short-lived keys, so they are renewed during long deployments.
    """
    cli = shutil.which("aws") or str(
        Path.home() / "AppData/Local/Programs/Amazon/AWSCLIV2/aws.exe"
    )

    def keys() -> dict[str, str]:
        output = subprocess.run(
            [cli, "configure", "export-credentials", "--format", "process"],
            check=True, capture_output=True, text=True,
        ).stdout
        data = json.loads(output)
        return {
            "access_key": data["AccessKeyId"],
            "secret_key": data["SecretAccessKey"],
            "token": data["SessionToken"],
            "expiry_time": data["Expiration"],
        }

    core = botocore.session.get_session()
    core._credentials = RefreshableCredentials.create_from_metadata(
        metadata=keys(), refresh_using=keys, method="aws-cli"
    )
    return boto3.Session(botocore_session=core, region_name=REGION)


def terraform_outputs() -> dict[str, str]:
    terraform = shutil.which("terraform")
    if not terraform:
        sys.exit("terraform is not on PATH; open a new terminal.")
    # Reads the local state file only.
    output = subprocess.run(
        [terraform, f"-chdir={ROOT / 'deploy/aws'}", "output", "-json"],
        check=True, capture_output=True, text=True,
    ).stdout
    return {name: item["value"] for name, item in json.loads(output).items()}


def read_env(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, separator, value = line.strip().partition("=")
        if separator and not name.startswith("#"):
            value = value.strip()
            if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[name.strip()] = value
    return values


def upload_settings(session: boto3.Session) -> None:
    ssm = session.client("ssm")
    local = read_env(ROOT / "backend/.env")

    def put(name: str, value: str) -> None:
        ssm.put_parameter(Name=PREFIX + name, Value=value, Type="SecureString", Overwrite=True)
        print("saved", name)

    for name in SETTINGS:
        if local.get(name):
            put(name, local[name])
    for name in GENERATED:
        try:
            ssm.get_parameter(Name=PREFIX + name)
        except ssm.exceptions.ParameterNotFound:
            put(name, secrets.token_urlsafe(48))
    key_file = local.get("GOOGLE_SERVICE_ACCOUNT_FILE")
    if key_file:
        path = Path(key_file) if Path(key_file).is_absolute() else ROOT / "backend" / key_file
        put("GOOGLE_SERVICE_ACCOUNT_JSON", path.read_text(encoding="utf-8"))


def upload_data(session: boto3.Session, folder: Path) -> None:
    s3 = session.client("s3")
    bucket = terraform_outputs()["bucket"]
    with zipfile.ZipFile(folder / "resumes.zip") as archive:
        files = [item for item in archive.infolist() if not item.is_dir()]
        for item in files:
            key = item.filename.replace("\\", "/")
            if not key.startswith("orgs/"):
                sys.exit(f"Unexpected file in resumes.zip: {key}")
            s3.put_object(Bucket=bucket, Key=key, Body=archive.read(item))
    s3.upload_file(str(folder / "hireflow_db.sql"), bucket, "migration/hireflow_db.sql")
    print(f"uploaded {len(files)} resume files and the database dump")


def package() -> bytes:
    """Exactly what Git would commit, so ignored files such as .env never leave this computer."""
    names = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard",
         "backend", "agent_backend", "frontend", "deploy/server"],
        cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout.split("\0")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name in filter(None, names):
            path = ROOT / name
            if not path.is_file():
                continue
            data = path.read_bytes()
            if name.startswith("deploy/"):
                data = data.replace(b"\r\n", b"\n")
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o644, int(path.stat().st_mtime)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def run_on_server(session: boto3.Session, instance: str, commands: list[str]) -> None:
    ssm = session.client("ssm")
    command = ssm.send_command(
        InstanceIds=[instance],
        DocumentName="AWS-RunShellScript",
        Parameters={"commands": commands, "executionTimeout": ["1800"]},
    )["Command"]["CommandId"]
    while True:
        time.sleep(5)
        try:
            result = ssm.get_command_invocation(CommandId=command, InstanceId=instance)
        except ssm.exceptions.InvocationDoesNotExist:
            continue
        if result["Status"] not in ("Pending", "InProgress", "Delayed"):
            break
    print(result["StandardOutputContent"])
    if result["Status"] != "Success":
        print(result["StandardErrorContent"], file=sys.stderr)
        sys.exit(f"The server reported: {result['Status']}")


def delete_migration_copy(session: boto3.Session, bucket: str) -> None:
    session.resource("s3").Bucket(bucket).object_versions.filter(Prefix="migration/").delete()


def release(session: boto3.Session) -> None:
    outputs = terraform_outputs()
    bucket = outputs["bucket"]
    # Without a public address yet, the application still starts so it can be checked.
    url = outputs.get("address", "http://localhost")
    session.client("s3").put_object(Bucket=bucket, Key="releases/app.tar.gz", Body=package())
    run_on_server(session, outputs["instance_id"], [
        "set -e",
        "cloud-init status --wait > /dev/null",
        "mkdir -p /opt/hireflow && cd /opt/hireflow",
        f"aws s3 cp s3://{bucket}/releases/app.tar.gz app.tar.gz --only-show-errors",
        "rm -rf app && mkdir app && tar -xzf app.tar.gz -C app",
        # Build output goes to a file: Systems Manager keeps only the start of long output.
        f"bash app/deploy/server/run.sh {bucket} {url} > release.log 2>&1 "
        "|| { tail -n 60 release.log; exit 1; }",
        "tail -n 40 release.log",
    ])
    delete_migration_copy(session, bucket)
    print("HireFlow is running at", url)


def backup_check(session: boto3.Session) -> None:
    server = "/opt/hireflow/app/deploy/server"
    run_on_server(session, terraform_outputs()["instance_id"], [
        "set -e", f"bash {server}/backup.sh", f"bash {server}/restore_check.sh",
    ])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["settings", "data", "release", "backup-check"])
    parser.add_argument("folder", nargs="?", type=Path)
    args = parser.parse_args()
    session = aws_session()
    if args.action == "settings":
        upload_settings(session)
    elif args.action == "data":
        if not args.folder:
            parser.error("data needs the backup folder")
        upload_data(session, args.folder)
    elif args.action == "release":
        release(session)
    else:
        backup_check(session)


if __name__ == "__main__":
    main()
