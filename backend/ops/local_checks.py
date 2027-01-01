"""Release checks on a throwaway local PostgreSQL: migration, audit protection, a full hiring
flow, restart recovery, agent outage, backup and restore, and load.

Usage, from backend/:  python ops/local_checks.py [--users 25] [--requests 40]

It creates its own database cluster in a temporary folder and removes it afterwards. The model
is the offline mock and every outside account is blanked, so nothing real is read or sent.
PostgreSQL's programs (initdb, pg_ctl, pg_dump, pg_restore) must be on PATH.
"""

import argparse
import asyncio
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

BACKEND = Path(__file__).resolve().parents[1]
AGENT = BACKEND.parent / "agent_backend"
sys.path.insert(0, str(BACKEND))

from tests.integration.test_portal_resume_consent import make_sample_pdf_bytes  # noqa: E402

DB_PORT, API_PORT, AGENT_PORT = 55432, 8100, 8301
API = f"http://127.0.0.1:{API_PORT}"
ADMIN = {"email": "admin@example.com", "password": "Local-check-123!"}
CANDIDATE = {"email": "asha@example.com", "password": "Password123!"}
OUTSIDE = (
    "SMTP_HOST SMTP_USER SMTP_PASSWORD IMAP_HOST EMAIL_FROM LANGFUSE_PUBLIC_KEY "
    "LANGFUSE_SECRET_KEY GOOGLE_SERVICE_ACCOUNT_FILE GOOGLE_CALENDAR_ID GOOGLE_SHEET_ID "
    "ZOOM_ACCOUNT_ID ZOOM_CLIENT_ID ZOOM_CLIENT_SECRET GEMINI_API_KEY"
).split()

results: list[tuple[bool, str]] = []


def check(ok: bool, what: str) -> None:
    results.append((ok, what))
    print(("PASS " if ok else "FAIL ") + what, flush=True)


def database_url(name: str) -> str:
    return f"postgresql+asyncpg://hireflow@127.0.0.1:{DB_PORT}/{name}"


def environment(folder: Path, database: str) -> dict[str, str]:
    env = dict(os.environ)
    env.update(dict.fromkeys(OUTSIDE, ""))
    env.update(
        APP_ENV="development",
        DATABASE_URL=database_url(database),
        LLM_PROVIDER="mock",
        STORAGE_BACKEND="local",
        LOCAL_STORAGE_PATH=str(folder / "storage"),
        AGENT_BACKEND_MODE="http",
        AGENT_BACKEND_URL=f"http://127.0.0.1:{AGENT_PORT}",
        AGENT_SERVICE_TOKEN="local-check-token",
        JWT_SECRET_KEY="local-check-secret-key-at-least-32-characters",
        COOKIE_SECURE="false",
        SEED_ADMIN_EMAIL=ADMIN["email"],
        SEED_ADMIN_PASSWORD=ADMIN["password"],
        # The load test comes from one address; limits have their own tests.
        RATE_LIMIT_PER_MINUTE="1000000",
        RATE_LIMIT_AUTH_PER_MINUTE="1000",
        CHAT_MESSAGES_PER_MINUTE="1000",
    )
    return env


def run(*command: str, **options) -> subprocess.CompletedProcess:
    return subprocess.run(command, check=True, capture_output=True, text=True, **options)


class Server:
    def __init__(self, app: str, port: int, cwd: Path, env: dict, log: Path) -> None:
        self.command = [sys.executable, "-m", "uvicorn", app, "--port", str(port)]
        self.cwd, self.env, self.log, self.port = cwd, env, log, port
        self.process: subprocess.Popen | None = None

    def start(self) -> None:
        with self.log.open("a") as out:
            self.process = subprocess.Popen(
                self.command, cwd=self.cwd, env=self.env, stdout=out, stderr=out
            )
        for _ in range(150):
            try:
                httpx.get(f"http://127.0.0.1:{self.port}/health", timeout=1).raise_for_status()
                return
            except httpx.HTTPError:
                time.sleep(0.2)
        raise RuntimeError(f"Server on port {self.port} did not start:\n{self.log.read_text()}")

    def stop(self) -> None:
        """Killed without warning, as a crashed or replaced container would be."""
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=20)


def client() -> httpx.Client:
    return httpx.Client(base_url=API, timeout=60)


def ok(response: httpx.Response) -> dict:
    if response.status_code >= 300:
        raise RuntimeError(f"{response.request.url}: {response.status_code} {response.text[:200]}")
    return response.json()


def hiring_flow(recruiter: httpx.Client, candidate: httpx.Client) -> tuple[str, str]:
    """Publish a job, apply as a candidate, and leave a change waiting for Confirm."""
    ok(recruiter.post("/api/v1/auth/login", json=ADMIN))
    job = ok(recruiter.post("/api/v1/jobs", json={"title": "Data Engineer"}))["id"]
    ok(recruiter.put(
        f"/api/v1/jobs/{job}/jd",
        json={"title": "Data Engineer", "content_markdown": "# Role\n\nBuild pipelines."},
    ))
    ok(recruiter.post(f"/api/v1/jobs/{job}/approve-publish", json={"publish_now": True}))
    ok(candidate.post(
        "/api/v1/auth/candidate/register", json={**CANDIDATE, "full_name": "Asha Rao"}
    ))
    pdf = make_sample_pdf_bytes("Python developer")
    ok(candidate.post("/api/v1/candidate/resumes", files={"file": ("cv.pdf", pdf,
                                                                   "application/pdf")}))
    ok(candidate.post(
        "/api/v1/candidate/applications", json={"job_id": job, "phone": "+91 9000000000"}
    ))
    chat = ok(recruiter.post("/api/v1/assistant/conversations", json={"job_id": job}))["id"]
    return job, chat


def say(recruiter: httpx.Client, chat: str, message: str) -> httpx.Response:
    return recruiter.post(
        f"/api/v1/assistant/conversations/{chat}/messages", json={"message": message}
    )


def status_of(recruiter: httpx.Client, job: str) -> str:
    return ok(recruiter.get(f"/api/v1/jobs/{job}/applications"))[0]["status"]


async def query(database: str, statement: str):
    engine = create_async_engine(database_url(database))
    try:
        async with engine.begin() as connection:
            result = await connection.execute(text(statement))
            return result.fetchall() if result.returns_rows else []
    finally:
        await engine.dispose()


def row_counts(database: str) -> dict[str, int]:
    tables = asyncio.run(query(
        database, "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1"
    ))
    return {
        name: asyncio.run(query(database, f'SELECT count(*) FROM "{name}"'))[0][0]
        for (name,) in tables
    }


async def load(users: int, requests: int) -> tuple[list[float], int, float]:
    latencies: list[float] = []
    errors = 0

    async def one_user() -> None:
        nonlocal errors
        async with httpx.AsyncClient(base_url=API, timeout=60) as http:
            (await http.post("/api/v1/auth/login", json=ADMIN)).raise_for_status()
            paths = ("/api/v1/jobs", "/api/v1/public/jobs", "/api/v1/admin/overview",
                     "/api/v1/admin/audit?limit=50")
            for number in range(requests):
                started = time.perf_counter()
                try:
                    response = await http.get(paths[number % len(paths)])
                    errors += response.status_code >= 400
                except httpx.HTTPError:
                    errors += 1
                latencies.append((time.perf_counter() - started) * 1000)

    started = time.perf_counter()
    await asyncio.gather(*(one_user() for _ in range(users)))
    return latencies, errors, time.perf_counter() - started


def percentile(values: list[float], share: int) -> float:
    return statistics.quantiles(values, n=100)[share - 1]


def checks(folder: Path, users: int, requests: int) -> None:
    env = environment(folder, "hireflow")
    run(sys.executable, "-m", "alembic", "upgrade", "head", cwd=BACKEND, env=env)
    check(True, "All migrations apply to an empty PostgreSQL database")
    run(sys.executable, "-m", "alembic", "downgrade", "0009_recruitment_operations",
        cwd=BACKEND, env=env)
    run(sys.executable, "-m", "alembic", "upgrade", "head", cwd=BACKEND, env=env)
    check(True, "The newest migration can be undone and applied again")

    agent = Server("agent_app.main:app", AGENT_PORT, AGENT, env, folder / "agent.log")
    api = Server("app.main:app", API_PORT, BACKEND, env, folder / "api.log")
    try:
        agent.start()
        api.start()
        with client() as recruiter, client() as candidate:
            job, chat = hiring_flow(recruiter, candidate)
            check(status_of(recruiter, job) == "submitted", "A candidate can register and apply")
            ok(say(recruiter, chat, "move Asha Rao to under review"))
            check(status_of(recruiter, job) == "submitted", "A chat change waits for Confirm")

            api.stop()
            api.start()
            check(recruiter.get("/api/v1/auth/me").status_code == 200,
                  "Restart: the signed-in session still works")
            ok(say(recruiter, chat, "confirm"))
            check(status_of(recruiter, job) == "under_review",
                  "Restart: the waiting change can still be confirmed")

            agent.stop()
            down = say(recruiter, chat, "what do you think about this role?")
            check(down.status_code == 502, f"Agent down: chat answers 502 ({down.status_code})")
            check(status_of(recruiter, job) == "under_review", "Agent down: records unchanged")
            agent.start()
            back = say(recruiter, chat, "what do you think about this role?")
            check(back.status_code == 200, "Agent back: chat works without restarting the API")

        for statement in ("DELETE FROM audit_logs", "UPDATE audit_logs SET action='x'"):
            try:
                asyncio.run(query("hireflow", statement))
                refused = False
            except Exception as exc:
                refused = "append-only" in str(exc)
            check(refused, f"The database refuses: {statement}")

        latencies, errors, seconds = asyncio.run(load(users, requests))
        summary = (
            f"{len(latencies)} requests from {users} users: {len(latencies) / seconds:.0f}/s, "
            f"p50 {percentile(latencies, 50):.0f} ms, p95 {percentile(latencies, 95):.0f} ms, "
            f"{errors} errors"
        )
        check(errors == 0, f"Load: {summary}")
    finally:
        api.stop()
        agent.stop()

    dump = folder / "backup.dump"
    connect = ("-h", "127.0.0.1", "-p", str(DB_PORT), "-U", "hireflow")
    run("pg_dump", *connect, "-Fc", "-f", str(dump), "hireflow")
    run("createdb", *connect, "restored")
    run("pg_restore", *connect, "--exit-on-error", "-d", "restored", str(dump))
    before, after = row_counts("hireflow"), row_counts("restored")
    check(before == after, f"Backup restores all {len(after)} tables with the same row counts")
    restored = Server("app.main:app", API_PORT, BACKEND, environment(folder, "restored"),
                      folder / "restored.log")
    try:
        restored.start()
        with client() as recruiter:
            ok(recruiter.post("/api/v1/auth/login", json=ADMIN))
            check(len(ok(recruiter.get("/api/v1/jobs"))) == 1,
                  "The app runs on the restored database")
    finally:
        restored.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--users", type=int, default=25)
    parser.add_argument("--requests", type=int, default=40)
    options = parser.parse_args()
    if not shutil.which("initdb"):
        print("PostgreSQL programs are not on PATH.")
        return 2

    folder = Path(tempfile.mkdtemp(prefix="hireflow-checks-"))
    data = folder / "db"
    started = False
    try:
        # Trust is safe here: the server listens only on this machine, for a few minutes.
        run("initdb", "-D", str(data), "-U", "hireflow", "--auth=trust", "-E", "UTF8")
        options_line = f"-p {DB_PORT} -h 127.0.0.1"
        if os.name != "nt":
            options_line += f" -k {folder}"
        with (folder / "pg.log").open("w") as log:
            subprocess.run(
                ["pg_ctl", "-D", str(data), "-o", options_line,
                 "-l", str(folder / "db.log"), "-w", "start"],
                check=True, stdout=log, stderr=log,
            )
        started = True
        run("createdb", "-h", "127.0.0.1", "-p", str(DB_PORT), "-U", "hireflow", "hireflow")
        checks(folder, options.users, options.requests)
    finally:
        if started:
            subprocess.run(["pg_ctl", "-D", str(data), "-m", "fast", "stop"],
                           capture_output=True, check=False)
        shutil.rmtree(folder, ignore_errors=True)
    failed = [what for passed, what in results if not passed]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks passed")
    return 1 if failed or not results else 0


if __name__ == "__main__":
    sys.exit(main())
