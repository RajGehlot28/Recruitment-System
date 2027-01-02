# HireFlow — Architecture, Four-Version Plan & Technology Specification

## 1. Product Vision & Scope
HireFlow is a recruitment platform consisting of:
1. **HR & Operations Workspace** (dedicated ChatGPT-style AI Recruitment Chatbot, active/past job management, human approvals, candidate intelligence, interview scheduling, communications, offers, and analytics).
2. **Branded Public Career Portal** (single-column job discovery, dedicated job detail & apply page, candidate registration, profile, single latest resume upload, application tracking, and FAQ assistant).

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
| **`admin`** | Single primary admin; creates `recruiter` and `interviewer` accounts (one role per user); views system-wide counts and runs the golden dataset evaluation. Does not open the recruiter workspace, chatbot or candidate list. |
| **`recruiter`** | Uses the ChatGPT-style Recruitment Chatbot (`/chatbot`) with auto-named threads to create jobs, gather requirements, generate/update the latest Job Description, publish jobs (with human approval), and close jobs; views Active/Past Jobs and updates applicant statuses. |
| **`interviewer`** | Views upcoming and past interviews (time, candidate name, email, resume link, Zoom link; `0` in V1 until V3 scheduling); cannot create jobs. |
| **`candidate`** | Browses public career portal jobs, opens job detail/apply pages, registers/logs in, maintains profile, uploads resume (single latest resume stored and reused automatically), applies with autofilled editable contact details, and tracks application status. |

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
- **`consent_records`:** The candidate's consent to have each application processed.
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
  - Branded public career portal (`/`) with single-column job search/filters, dedicated `/job` detail & apply page with autofilled editable candidate info, single latest resume upload (PDF/DOCX parsing & structured extraction), and application tracking.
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
  - Chatbot: best-candidate / best-resume ranking for a job, with evidence for each requirement (the recruiter still decides).
  - Candidate report (PDF) per applicant and a shortlist report per job from the chatbot.
  - Golden datasets & automated evals (extraction, retrieval, matching, routing/tool use, hallucination & evidence correctness), regression tests, model/prompt version tracking, golden dataset page.
  - Prompt injection protection, untrusted document isolation, Pydantic output validation, tool allowlisting, PII protection, security tests, privacy & retention workflows.

#### Version 2 milestones

| # | Milestone | State | Calendar time (team part-time) |
| :-- | :--- | :--- | :--- |
| 1 | Requirement-wise matching with verified evidence, ranking asked in the chatbot and shown on the HR page, injection filtering, first golden set | Built; awaiting review | Review and hardening: 2-3 days |
| 2 | Candidate report from the HR page and chatbot; shortlist report from the chatbot | Built; awaiting review | Review and hardening: 1-2 days |
| 3 | Central candidate database, duplicate detection, comparison view, shortlist metrics | Built; awaiting review | Review and hardening: 3-4 days |
| 4 | Communication drafts with approval | Built; awaiting review | Review and hardening: 3-4 days |
| 5 | Golden sets (matching, extraction, routing), golden dataset page, security tests, automatic erasure of inactive candidates | Built; awaiting review | Review and hardening: 1 week, plus the open items below |

Realistic time to accept Version 2: 2-3 weeks of part-time review, privacy sign-off and fixes. Reports are generated on demand and not stored; they use the saved assessment and never call the AI. Built-in PDF fonts cover Western European characters only. No dedicated QA, security or privacy role exists: Backend & Cloud owns evals and security, Full-Stack owns release testing, Frontend owns usability and accessibility checks, and someone must be named to review privacy.

**Open items (not done in Version 2):**

- Golden sets are small and synthetic. Grow them to 50+ reviewed cases per set, with anonymised real resumes and consent.
- Bias: the name and contact details are removed before matching, but there is no fairness evaluation across groups.
- There is no embedding or vector retrieval; only keyword retrieval of earlier jobs, covered by a regression test.
- Evaluations run inside the request. Move them to a background job with Version 4.
- Erasure does not reach database backups or names a recruiter typed into the chat.
- Candidates with no activity for a year, no open application and not hired are erased automatically (at startup, then daily). There is no screen for erasing one candidate on request.
- No external security test or legal review of consent and retention wording. Rediscovery of past candidates and future-opportunity consent were removed from scope.

**Matching rules (milestone 1):** the model reports a verdict and a quote per requirement; the API drops any quote not found in the resume, then computes the score itself (must-haves and experience weigh 1.0, nice-to-haves 0.4) and ranks by must-haves first. Contact details, the name and instruction-like sentences are removed before the resume is sent, for matching and for profile extraction. Matching never changes an application.

**Chatbot data access:** to answer questions, the chatbot sends the AI model a read-only list of the organization's jobs and applicants (names, status, skills, experience, location and resume excerpts, never email or phone). Version 3 replaces this with tools that fetch only what each question needs.

**Chatbot functions:** `backend/app/modules/assistant/tools.py` lists what the model can ask the system to do: propose a status change (applied only on Confirm), rank candidates, and offer candidate or shortlist reports. The model chooses; the backend validates and runs it. Job actions (create, requirements, description, publish, close) are still decided through separate fields in the model's answer. Version 3 moves them into the same file and adds a multi-step loop, email and interview functions.

**Privacy and message rules:** candidates are considered only for the jobs they apply to. Drafts send no candidate details to the model, need a person's approval and are never sent by HireFlow (sending is Version 3). Erasure removes resumes and personal data, keeps anonymous records, and is refused for hired candidates. Candidates inactive for a year are erased automatically.

**Evaluations:** the Golden Dataset page for the chatbot, and `python -m evals.run` from `backend/` for matching, resume reading and routing.

### Version 3 — Recruitment Operations & Automation *(Est. 11–14 weeks part-time, including web research and the evaluation fixes below)*

#### First milestone: fixes from the Version 2 evaluation

Version 2 result on the 50-question golden set (31 December 2026, one run, synthetic data): 90% fully correct and 95% weighted after checking every answer by hand (the AI judge reported 92% and 96%); actions 7/7; no unrequested record changes and no data from another organization.

| Failed or weak answer | Cause | Solution |
|---|---|---|
| Q27, Q28, Q30, Q31: filtering by skill, experience or location added or missed people | The model filters a text list itself | A `filter_applicants` function: the backend filters by job, years ("more than" excludes the number itself), location, skill and status, and the model only words the result |
| Q34: called a software developer's experience "as an AI Engineer"; Q33: said "3 must-have skills" and listed 2 | Facts not tied to the records | State job titles only as the resume words them; counts and matched skills come from backend results |
| Q08, Q12, Q19, Q24, Q33: used "he" or "she" | Gender guessed from names | Use the name or "they"; add an automatic check |
| Q44: gave a false reason for refusing; Q45: implied an unknown person exists | Model wrote the refusal itself | Status commands always go through the backend, which gives the real reason; unknown names get "no such applicant" |
| Q22: named one best candidate without the close second | Shows only the top result | Show the runner-up and the difference |
| Q32: asked about one job, answered for all | Job scope not applied | "This job" limits the answer to the selected job |

Making the evaluation itself trustworthy:
- Give the judge the source records; today it sees only the expected answer, so invented facts pass.
- Check required and excluded names in code, so an extra name cannot score full marks.
- Correct the questions: Q22 expects either of two people although one ranks higher; Q40 never reaches Cancel because the move it asks for is not allowed.
- Run three times and report the range; keep a set of unseen questions that is never used for tuning; pin a judge model different from the answering model.

Time: all of the above 2–3 weeks part-time; minimum (filter function, pronouns, name checks) about 1 week. Owners: Backend & Cloud for the functions and judge, Full-Stack for the questions and checks. With no QA person, a team member who did not write a question reviews its expected answer.

#### Status (31 December 2026)

Built and tested offline and in the browser: interviews (booking, candidate-chosen times, rounds, reschedule, cancel, clash check), interviewer workspace with feedback and summary, offers, messages sent once after approval, unsubscribe link and bounced-address status, final report, spreadsheet sync with requested changes, analytics, recruiter notes, templates, candidate question box, interview kits, web research (cached for a day, with a daily limit and check date), hybrid resume search with quoted evidence, and a bounded multi-step chat loop. Changes made from chat happen only after Confirm. Job actions have their own module (`assistant/job_actions.py`); the model still signals them through fields rather than functions.

Verified with live accounts: sending email, reading a reply and creating and deleting a Zoom meeting. Google Calendar and Sheets sign in, but their entries have not been checked end to end. Web research needs a Gemini plan that includes web search. Without an account configured, emails are recorded but not delivered, the sheet is a CSV file and meeting links are typed by hand.

Version 3 run of the 50-question golden set (1 January 2027, one run, synthetic data, hand-checked): 90% fully correct, 95% weighted, reasoning 86% (12/14), actions 7/7. The questions do not cover the Version 3 functions.

Email replies: the recruiter can ask the chatbot what applicants answered. It reads the mail account over IMAP without marking anything read, opens only messages sent from an applicant's address in the last 60 days, shows the candidate's own words with a summary, and takes no action from them. A sender address can be forged, so the recruiter checks before booking. Asked to book the time the candidate chose, it matches the reply against the offered times only and waits for Confirm. Interview emails carry an "Add to Google Calendar" button instead of an attached file; an entry someone saved does not move when the interview is rescheduled. Asking for several times on an offer that is not booked yet sends a new offer.

Still open:

| Item | Time, part-time | Owner |
|---|---|---|
| Check Google Calendar and Sheets entries end to end; web search access | 2 days | Backend & Cloud |
| Real-model checks of resume search and the multi-step loop | 2 days | Backend & Cloud |
| Bounces reported later by the mail server (needs mailbox access; only immediate refusals are recorded) | 3-5 days | Backend & Cloud |
| Streaming replies (the model answers in one structured block today) | 1 week | Backend & Cloud, Frontend |
| Unseen question set, three-run range, pinned judge model, questions for the new functions | 1 week | Full-Stack |
| Security review of the new pages and endpoints | 3 days | Whole team (no security specialist) |

All open items: about 4-5 weeks part-time. The minimum before real use is the live services and the security review.

- **Features:**
  - Interview questions, rubrics, assessments, coding/technical assignments.
  - Self-scheduling + **Google Calendar** + **Zoom** integration, availability, multiple rounds, rescheduling/cancellation; when `recruiter` schedules/confirms an interview, **both candidate and interviewer automatically receive email notifications** (human approval on schedule/confirm).
  - Active `interviewer` workspace (upcoming/past interviews with time, candidate name, email, resume link, Zoom link, feedback submission & AI summarization).
  - **Google Sheets** sync with natural-language queries, change detection, conflict handling, history & recovery.
  - Central communication engine (**Gmail**, templates, personalized drafts, approvals, delivery/bounce tracking, **sending by chat prompt** (the chatbot shows the draft and recipient, and sends only after the recruiter confirms), retries, duplicate-send prevention, follow-ups, unsubscribe).
  - Offer templates, generation, approval, delivery, accept/reject tracking, expiry.
  - **Final hiring report** per job and candidate (assessment, interview feedback, decision, offer outcome), from the HR page and the chatbot.
  - **Web research for the assistant** (see section 7): role skills, market information and interview topics, with sources.
  - Candidate FAQ assistant (verified status access, approved knowledge retrieval, communication preferences).
  - Analytics (job performance, time-to-hire, interview conversion, offer acceptance, drop-off, bottlenecks), recruitment memory, reusable templates & evaluation criteria; Admin overview includes interviews & selected counts.

### Version 4 — AWS Production Readiness *(Est. 16–20 weeks part-time for the full list; 9–11 for the minimum)*

Agreed order (1 January 2027): Langfuse, then the live judge, then the AWS deployment last.

- **Built:** tracing to Langfuse with tool calls, model calls and cost; a live answer judge; the audit log page (filters, CSV download, entries that PostgreSQL will not edit or delete); rate limits per address, on wrong passwords and on chat messages; prompt injection defences; tests for organization isolation; local checks for migration, restart, backup restore and load (`backend/ops/local_checks.py`); an 80 question evaluation.
- **Dropped:** a separate threat monitoring page. Security events appear in the audit log.
- **Still to do:** the AWS deployment. On AWS, also repeat the restart, backup restore and load checks, set request limits at the load balancer, and start the servers behind the proxy with `--proxy-headers` so limits see the visitor's address.
- **Not covered:** alerts, session revocation on sign-out, and recruiter review of the 30 new expected answers.
- **Limits:** request limits are counted per process. Injection detection matches patterns and can be got around; Confirm and fixed functions are the real safeguard. The load test ran on one machine with a mock model. The judge sees at most 30,000 characters of evidence.

- **Features:**
  - AWS infra via Terraform: ECS Fargate, Multi-AZ RDS PostgreSQL, S3, SQS + DLQs, ElastiCache (rate limiting/ephemeral cache), ECR, CloudFront, Secrets Manager, CloudWatch, VPC, IAM; automated `dev`/`staging`/`production` CI/CD & migrations.
  - **Live Job Links Reminder:** Update `PUBLIC_PORTAL_BASE_URL` in production env / Secrets Manager from `http://localhost:3000` to the live CloudFront/custom domain URL (e.g., `https://careers.yourcompany.com`) so the chatbot shares live candidate-facing job links.
  - Durable workflow state, LangGraph Postgres checkpoints, idempotency keys, exponential-backoff retries, job recovery, webhook verification, deduplication, transactional outbox, reconciliation jobs.
  - Auth hardening, encryption, secrets rotation, sandboxed document processing, signed S3 download links, rate limiting, tamper-evident audit logs, deletion workflows.
  - **Langfuse** + **OpenTelemetry** tracing, cost/error/latency/integration dashboards.
  - **Audit log page** and **security / threat monitoring page** (failed sign-ins, blocked prompts, alerts), like the company knowledge system.
  - Full E2E, integration, AI regression, prompt injection, data isolation, restart recovery, external failure & performance tests + complete documentation & final `README.md`.

## 6. AI Evaluation Standard (applies to every version)

Each version keeps its own basic tests and golden sets. The wider items below are built and run in the final evaluation, after Version 4 (section 8). The approach follows the company knowledge system project in the same parent folder.

| Practice | Company knowledge system | HireFlow today | To do |
| :--- | :--- | :--- | :--- |
| Golden dataset with expected answers, facts and a grading rubric | 80 questions, 35 on every pull request | Small synthetic sets: matching, extraction, routing | Add chat questions and grow each set to 50+ reviewed cases |
| LLM judge scoring 1 / 0.5 / 0 with a reason, checked by a person | Yes, with a review page | Exact checks only | Add the judge and human override |
| Attack prompts and harmless prompts that must not be blocked | Every pull request | A few injection tests | Add both sets, including instructions hidden in resumes and web pages |
| Access leaks | Counted on every run | Permission tests | Add chat questions that try to reach data the role must not see |
| Tokens and latency (p50 / p95) | Per run | Not measured | Record per run and per chat turn |
| Before and after comparison of saved runs | Yes | Latest run only | Save runs and compare before changing a model or prompt |
| Live tracing and judges (Langfuse) | Relevance, groundedness, context sufficiency | None (planned for Version 4) | Bring forward when the tool-using assistant ships; mask candidate data in traces |

- Free checks (no model calls) run on every pull request. Real-model runs happen before a release and whenever a model or prompt changes.
- HireFlow-specific measures: correct tool chosen, correct arguments, no claimed action that did not run, ranking claims backed by a resume quote, no write without confirmation.
- Basic tests stay in every version.
- Time for the team: 2-3 weeks part-time for the judge, review page, chat dataset and attack sets. Owner: Backend & Cloud; Frontend for the review page; a recruiter reviews the expected answers.

## 7. Planned: Intelligent Assistant and Web Research

### Tool-using assistant (proposed, awaiting approval)

The model chooses from a fixed list of backend tools (applicants, resumes, ranking, duplicates, job figures, reports, drafts) instead of keyword rules. The backend checks permissions on every call, changes need the recruiter's confirmation, and an action is reported only after it has run. Minimum level: 1-2 weeks part-time; with advice, interview questions and evaluations: 3-4 weeks. Web research depends on it. Version 3 builds it and makes it the best it can be, using:

- **Accuracy:** tool calling; few, well-described tools with strict inputs; an agent loop (act, read the result, decide); answering only from tool results; asking back when a request is unclear.
- **Speed:** fewer model calls (simple actions such as Confirm go straight to code); parallel tool calls; work done in advance (assess a resume when it arrives); streaming replies; a maximum number of steps per task.
- **Relevance:** conversation state (current job and last list shown); only the context the question needs; hybrid search and re-ranking as a tool over resumes.

### Web research (Version 3)

- **Use:** skills usually asked for a role, market information such as salary ranges, and interview topics, to help write requirements and job descriptions.
- **How:** a search tool and a page-reading tool, through a search provider chosen at build time after checking its terms and cost.
- **Rules:**
  - Every answer lists its source links and dates; with no good source it says so.
  - Web pages are untrusted: instructions inside them are ignored.
  - No candidate data goes into a search, and candidates are not looked up online.
  - Research only suggests: job requirements change after the recruiter agrees.
  - Protection against requests to internal addresses, plus per-day cost limits and caching.
- **Evaluation:** facts supported by the cited page, sources that open and are relevant, refusal when sources are weak, and resistance to instructions planted in pages.
- **Time:** minimum 1 week; realistic 2-3 weeks part-time with safeguards and evaluations. Owner: Backend & Cloud, with Full-Stack on the chat display.

## 8. Final Evaluation (after Version 4)

| Item | Done when |
| :--- | :--- |
| 80 test questions with grading rubrics | 80 recruiter questions with expected answers, facts and a rubric, reviewed by a recruiter; 35 of them run on every pull request |
| AI judge with human override | Each answer scored 1 / 0.5 / 0 with a reason; a review page where a person can change the score, and both scores are kept |
| Attack and harmless prompts on every pull request | Attacks (including ones planted in resumes and web pages) are blocked and harmless prompts are not |
| Tokens and response time | Tokens, p50 and p95 recorded per run and per chat turn, with before and after comparison |
| Live Langfuse checks | Relevance, groundedness and tool-choice checks on live traces, with candidate data masked |

- Built early (before Version 3): the golden dataset page in the admin portal with 50 questions about the recruiter's own jobs and applicants, the AI judge, human review, unsafe-answer checks, tokens and latency. It gives a baseline to compare Version 3 against. Still to do here: CI runs, saved before/after comparison and live Langfuse checks.
- Time for the team: 3-4 weeks part-time, including fixing what the evaluation finds.
- Risk of leaving this to the end: accuracy, safety and cost problems are found late, when changing the design costs more. The attack and harmless sets are cheap enough to start with the tool-using assistant.
