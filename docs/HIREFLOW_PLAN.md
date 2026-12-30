# HireFlow — Architecture, Four-Version Plan & Technology Specification

## 1. Product Vision & Scope
HireFlow is a recruitment platform consisting of:
1. **HR & Operations Workspace** (dedicated ChatGPT-style AI Recruitment Chatbot, active/past job management, human approvals, candidate intelligence, interview scheduling, communications, offers, and analytics).
2. **Branded Public Career Portal** (single-column job discovery, dedicated job detail & apply page, candidate registration, profile, single latest resume upload, application tracking, explicit future-recruitment consent, and FAQ assistant).

### Single Organization Now, Multi-Tenant Ready
- One seeded organization (`organizations` table) is active in production right now.
- No organization sign-up, switching, billing, per-tenant subdomains, or platform admin is built.
- Every business table carries `organization_id` (`UUID NOT NULL REFERENCES organizations(id)`, indexed, included in composite `UNIQUE` rules).
- `organization_id` is derived strictly on the server from the authenticated user's record or server configuration (for public portal routes) — **never** accepted from client payloads, headers, or query params.
- All repositories, background workers, storage keys (`orgs/{organization_id}/...`), Redis cache keys (`org:{organization_id}:...`), AI retrieval queries, and LangGraph tools enforce scoping through a central `TenantScope` / `ScopedRepository` layer.
- Branding (`HireFlow`, `#0F766E`), templates, retention policies, and integration credentials live in `organization_settings` (with company name & primary color fixed).
- Cross-organization isolation tests seed a second test organization to prove zero data crossover.

---

## 2. Roles & Permissions (Strictly 4 Roles)

Each created internal user (`users`) holds strictly **one** role (`recruiter` or `interviewer`), while a single primary `admin` manages the organization (`admin@mail.com` / `admin@123` in local/dev). A `candidate` uses a separate portal account (`candidate_accounts`) with strictly scoped candidate permissions.

| Role | Scope & Core Capabilities |
| :--- | :--- |
| **`admin`** | Single primary admin; creates `recruiter` and `interviewer` accounts (one role per user); views system-wide overview (jobs, applications, shortlists, interviews, selected candidates, AI quality). |
| **`recruiter`** | Uses the ChatGPT-style Recruitment Chatbot (`/chatbot`) with auto-named threads to create jobs, gather requirements, generate/update the latest Job Description, publish jobs (with human approval), and close jobs; views Active/Past Jobs and updates applicant statuses. |
| **`interviewer`** | Views upcoming and past interviews (time, candidate name, email, resume link, Zoom link; `0` in V1 until V3 scheduling); cannot create jobs. |
| **`candidate`** | Browses public career portal jobs, opens job detail/apply pages, registers/logs in, maintains profile, uploads resume (single latest resume stored and reused automatically), applies with autofilled editable contact details, tracks application status, and manages explicit future-recruitment consent. |

**Permission Rule:** Permissions are enforced exclusively by backend dependencies/guards. The LangGraph AI assistant inherits the exact `UserContext` (`user_id`, `organization_id`, `roles`) of the acting user and cannot invoke unauthorized tools.

---

## 3. Technology Stack & SOLID Architecture

### Core Stack
| Layer | Technology | Purpose |
| :--- | :--- | :--- |
| **Backend API (`backend/`)** | **FastAPI** (Python 3.11+, Pydantic v2, SQLAlchemy 2.0 async, Alembic) | Modular monolith REST API, auth/RBAC, organization scoping & DB authority |
| **Agent Backend (`agent_backend/`)** | **FastAPI + LangGraph** | Dedicated AI agent service containing LangGraph flows (HR assistant, JD drafting, untrusted resume extraction) |
| **LLM Provider** | **Google Gemini** (`google-genai`) behind `LLMProvider` interface | Requirement extraction, JD drafting, matching, summarization, FAQ |
| **Environment Config** | Separate `.env` per service (`backend/.env`, `agent_backend/.env`, `frontend/.env`) | Clean isolation of API, Agent, and UI configuration |
| **Database** | **PostgreSQL 16 + `pgvector`** | Authoritative relational store, audit logs, outbox, and vector retrieval |
| **Cache & Queue** | **Redis** (local) -> **ElastiCache + SQS** (V4) | Caching, rate limiting, and background worker queue |
| **Object Storage** | **S3-compatible** (MinIO/local locally -> AWS S3 in V4) behind `StorageProvider` | Encrypted resume & PDF report storage scoped by `organization_id` |
| **Frontend (`frontend/`)** | **HTML5, CSS3, Vanilla JavaScript** (served via Node static server `server.mjs`, replacing Next.js per user preference) | Branded career portal & HR/Admin/Interviewer/Chatbot workspace with zero build step |
| **Testing & CI** | **Pytest**, **HTTPX**, **Node check**, **GitHub Actions**, **Docker** | Automated unit, integration, cross-org isolation, security & AI eval tests |
| **V4 Cloud & Obs.** | **AWS (ECS Fargate, RDS, S3, SQS, ElastiCache, ECR, CloudFront, Secrets Manager, CloudWatch, VPC, IAM)**, **Terraform**, **Langfuse**, **OpenTelemetry** | Production deployment, IaC, tracing, cost/latency/error monitoring |

### SOLID Design Principles Applied
- **Single Responsibility (SRP):** Separate HTTP routers, domain services, repository classes, parsers, and prompt builders.
- **Open/Closed & Dependency Inversion (OCP/DIP):** Core services depend on interfaces (`LLMProvider`, `StorageProvider`, `CacheProvider`, `AgentClient`, `PasswordHasher`, `DocumentParser`) injected via FastAPI dependencies and worker container wiring.
- **Liskov Substitution & Interface Segregation (LSP/ISP):** Role-specific routers and small focused repository/provider protocols allow swapping Gemini, MinIO/S3, or mock test doubles cleanly.

---

## 4. Key Data Model Decisions
- **`jobs`:** Stores each job posting, status (`draft`, `pending_approval`, `published`, `closed`; a closed job can be reopened, there is no pause), and latest structured `requirements` JSONB (no requirement version history).
- **`job_descriptions`:** Stores **only the latest Job Description** per job (1 active record updated in place upon edits/regeneration; no JD version history).
- **`documents`:** Stores **only the latest uploaded resume record** per candidate (replaced in place on re-upload and reused automatically on subsequent applications).
- **`consent_records`:** Tracks separate, explicit candidate consent (`application_processing` vs. `future_recruitment`) with withdrawal timestamps.
- **`audit_logs`:** Records security-sensitive actions, human approvals, user creation, and document access.

---

## 5. Four-Version Delivery Plan & Team Allocation

**Team:** 1 Full-Stack, 1 Backend & Cloud, 1 Frontend/Designer (all part-time).
- **Product:** Full-Stack + Frontend/Designer (owner approves milestones).
- **QA:** Per-PR tests by authors; Full-Stack owns E2E smoke/release QA; Backend & Cloud owns AI evals (V2+).
- **DevOps & Security:** Backend & Cloud owns Docker, CI/CD, Terraform, AWS, tenancy/RBAC, secrets, and injection defenses; Full-Stack owns frontend XSS/CSRF/upload safety.

### Version 1 — Foundation, AI Assistant & Recruitment Core *(Est. 5–7 weeks part-time)*
- **Features:**
  - Modular monolith architecture + dedicated `agent_backend`, Alembic migrations, Docker Compose, GitHub Actions CI.
  - Email/password auth with JWT in HTTP-only cookies; 4-role RBAC (`admin`, `recruiter`, `interviewer`, `candidate`); single seeded `admin@mail.com`; Admin-only creation of `recruiter` & `interviewer` accounts (one role each); Admin overview dashboard.
  - Central `organization_id` scoping + 2-organization isolation test suite.
  - ChatGPT-style LangGraph conversational assistant (`/chatbot`) with unique backend-generated thread IDs, first-turn LLM thread naming, persistent conversation history, previous job retrieval, latest-only Job Description drafting, **mandatory human approval** before publishing, and local/live job URL sharing.
  - Branded public career portal (`/`) with single-column job search/filters, dedicated `/job` detail & apply page with autofilled editable candidate info, single latest resume upload (PDF/DOCX parsing & structured extraction), application tracking, and separate explicit future-recruitment consent, asked only on the application form and valid for 2 months.
  - Interviewer upcoming/past interviews workspace (`0` placeholder in V1).
  - Recruiter application management: view applicants and resumes per job, change status with an explicit confirmation step.
  - Application status flow, enforced by the backend: `submitted → under_review → shortlisted → interview_scheduled → under_evaluation → selected → offered → hired`.
    - `rejected` from under_review, shortlisted, interview_scheduled, under_evaluation or selected.
    - `under_evaluation → interview_scheduled` for another interview round.
    - `revoked` from offered only.
    - `offer_declined` from offered only, by the candidate only.
    - `withdrawn` any time before hired, by the candidate only (from their portal).
    - `hired`, `rejected`, `revoked`, `offer_declined` and `withdrawn` are final.
    - In V1 the recruiter records each step (except withdrawal and declining an offer); interview and offer automation (V3) will drive the same statuses.
  - Same in the chatbot: application counts and applicant lists, and status changes with a Confirm button. Answered from the database, not by the model.
- **MVP Tradeoffs (without dropping good practices):** Email/password auth first (SSO/MFA in V4); local/MinIO storage before AWS S3/SQS; keyword retrieval on `jobs` before hybrid reranking.

### Version 2 — Candidate Intelligence, Evaluation & Guardrails *(Est. 5–6 weeks part-time)*
- **Features:**
  - Central candidate database, duplicate detection, improved resume parsing.
  - Explainable role matching with requirement-wise evidence citations, candidate comparison matrix, shortlisting & status management (Admin overview adds shortlist metrics), PDF candidate reports, human-approved communication drafts.
  - Candidate rediscovery & future-role matching with strict consent validation & withdrawal.
  - Chatbot: best-candidate / best-resume ranking for a job, with evidence for each requirement (the recruiter still decides).
  - Candidate report (PDF) per applicant and a shortlist report per job, from the HR page and the chatbot.
  - Golden datasets & automated evals (extraction, retrieval, matching, routing/tool use, hallucination & evidence correctness), regression tests, model/prompt version tracking, AI quality dashboard.
  - Prompt injection protection, untrusted document isolation, Pydantic output validation, tool allowlisting, PII protection, security tests, privacy & retention workflows.

#### Version 2 milestones

| # | Milestone | State | Calendar time (team part-time) |
| :-- | :--- | :--- | :--- |
| 1 | Requirement-wise matching with verified evidence, ranking on the HR page and in the chatbot, injection filtering, first golden set | Built; awaiting review | Review and hardening: 2-3 days |
| 2 | Candidate and shortlist PDF reports, from the HR page and the chatbot | Built; awaiting review | Review and hardening: 1-2 days |
| 3 | Central candidate database, duplicate detection, comparison view, shortlist metrics | Not started | 1-1.5 weeks |
| 4 | Rediscovery with consent validation and withdrawal, communication drafts with approval | Not started | 1.5 weeks |
| 5 | Larger evals (extraction, routing, bias), AI quality dashboard, security tests, retention | Not started | 1.5-2 weeks |

Realistic total: 6-7 weeks. Reports are generated on demand and not stored; they use the saved assessment and never call the AI. Built-in PDF fonts cover Western European characters only. No dedicated QA, security or privacy role exists: Backend & Cloud owns evals and security, Full-Stack owns release testing, and someone must be named to review privacy.

**Matching rules (milestone 1):** the model reports a verdict and a quote per requirement; the API drops any quote not found in the resume, then computes the score itself (must-haves and experience weigh 1.0, nice-to-haves 0.4) and ranks by must-haves first. Contact details, the name and instruction-like sentences are removed before the resume is sent. Matching never changes an application.

### Version 3 — Recruitment Operations & Automation *(Est. 7–9 weeks part-time)*
- **Features:**
  - Interview questions, rubrics, assessments, coding/technical assignments.
  - Self-scheduling + **Google Calendar** + **Zoom** integration, availability, multiple rounds, rescheduling/cancellation; when `recruiter` schedules/confirms an interview, **both candidate and interviewer automatically receive email notifications** (human approval on schedule/confirm).
  - Active `interviewer` workspace (upcoming/past interviews with time, candidate name, email, resume link, Zoom link, feedback submission & AI summarization).
  - **Google Sheets** sync with natural-language queries, change detection, conflict handling, history & recovery.
  - Central communication engine (**Gmail**, templates, personalized drafts, approvals, delivery/bounce tracking, retries, duplicate-send prevention, follow-ups, unsubscribe).
  - Offer templates, generation, approval, delivery, accept/reject tracking, expiry.
  - **Final hiring report** per job and candidate (assessment, interview feedback, decision, offer outcome), from the HR page and the chatbot.
  - Candidate FAQ assistant (verified status access, approved knowledge retrieval, communication preferences).
  - Analytics (job performance, time-to-hire, interview conversion, offer acceptance, drop-off, bottlenecks), recruitment memory, reusable templates & evaluation criteria; Admin overview includes interviews & selected counts.

### Version 4 — AWS Production Readiness *(Est. 4–6 weeks part-time)*
- **Features:**
  - AWS infra via Terraform: ECS Fargate, Multi-AZ RDS PostgreSQL, S3, SQS + DLQs, ElastiCache (rate limiting/ephemeral cache), ECR, CloudFront, Secrets Manager, CloudWatch, VPC, IAM; automated `dev`/`staging`/`production` CI/CD & migrations.
  - **Live Job Links Reminder:** Update `PUBLIC_PORTAL_BASE_URL` in production env / Secrets Manager from `http://localhost:3000` to the live CloudFront/custom domain URL (e.g., `https://careers.yourcompany.com`) so the chatbot shares live candidate-facing job links.
  - Durable workflow state, LangGraph Postgres checkpoints, idempotency keys, exponential-backoff retries, job recovery, webhook verification, deduplication, transactional outbox, reconciliation jobs.
  - Auth hardening, encryption, secrets rotation, sandboxed document processing, signed S3 download links, rate limiting, tamper-evident audit logs, deletion workflows.
  - **Langfuse** + **OpenTelemetry** tracing, cost/error/latency/integration dashboards.
  - Full E2E, integration, AI regression, prompt injection, data isolation, restart recovery, external failure & performance tests + complete documentation & final `README.md`.
