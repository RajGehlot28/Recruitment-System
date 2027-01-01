# HireFlow

A recruiting chatbot for one organization. Recruiters ask for what they need in plain words:
rank applicants, book interviews, prepare offers, read replies. Every change waits for Confirm.

## Services

| Folder | What it is | Port |
| :--- | :--- | :--- |
| `frontend/` | Plain HTML, CSS and JavaScript served by Node | 3000 |
| `backend/` | FastAPI, SQLAlchemy, PostgreSQL | 8000 |
| `agent_backend/` | FastAPI and LangGraph calls to the model | 8001 |

## Run locally

Copy each `.env.example` to `.env` and fill it in. Then, each in its own terminal:

```bash
cd backend && pip install -e ".[dev]" && alembic upgrade head && uvicorn app.main:app --port 8000 --reload
cd agent_backend && pip install -e ".[dev]" && uvicorn agent_app.main:app --port 8001 --reload
cd frontend && npm start
```

## Checks

| What | Command (from `backend/`) | Needs |
| :--- | :--- | :--- |
| Lint and tests | `ruff check app tests evals ops` and `pytest` | nothing |
| Agent tests | `pytest ../agent_backend/tests --rootdir ../agent_backend -c ../agent_backend/pyproject.toml` | nothing |
| Migration, restart, backup, audit and load | `python ops/local_checks.py` | PostgreSQL programs on PATH |
| Model quality, 80 questions | `python -m evals.golden_run --out report.json` | agent service and a model key |

Tests and checks use made-up data and never your database or outside accounts.

## Security

- Roles: admin, recruiter, interviewer, candidate. Every record is read within one organization.
- Request limits per address, plus limits on wrong passwords and chat messages. Several API
  processes each count separately, so set limits at the load balancer too.
- Chat messages that try to change the assistant's instructions or reveal secrets are refused.
  Applicant text that reads like an instruction is withheld from the model. Pattern matching can
  be got around, so the real safeguard is that the assistant only runs fixed functions and
  changes wait for Confirm.
- The audit log records who did what. PostgreSQL refuses to edit or delete its entries.
- Traces sent to Langfuse hide names, emails and phone numbers and never include prompts.

## Documents

- [Plan and status](docs/HIREFLOW_PLAN.md)
- [Evaluation results](docs/EVALUATION.md)
