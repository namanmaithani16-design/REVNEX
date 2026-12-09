# REVNEX
### AI-Powered GTM Revenue Intelligence Platform

*From First Touch to Lasting Revenue.*

REVNEX is a multi-tenant B2B SaaS platform designed to unify customer and revenue data, provide actionable sales intelligence, and help revenue teams manage the complete customer lifecycle.

It brings together CRM records, customer engagement, opportunities and buying signals so that teams can see which accounts and deals need attention, and why.

```text
First Touch → Lead → Qualification → Opportunity → Customer
             → Onboarding → Adoption → Retention → Renewal
```

> **Project status: active development.**
> The identity, multi-tenancy, CRM, integration and revenue-intelligence foundations are built and tested. REVNEX is not deployed to production, and no live CRM account has been connected yet.
>
> **About "AI-powered":** this is the product direction. Today's scores, priorities, signals and recommendations come from **deterministic, versioned rules** with visible reasons and evidence. AI agents are planned and not built.

---

## What REVNEX offers

1. **Unified customer context:** companies, contacts, leads, opportunities and activities in one place.
2. **Revenue intelligence:** pipeline, weighted, won and lost figures, always per currency and never mixed.
3. **Sales prioritization:** explainable priorities and suggested next actions for accounts and deals.
4. **Buying signal intelligence:** recorded and automatically detected signals with their evidence and history.
5. **Lifecycle automation** *(planned)*: AI-assisted workflows from acquisition to renewal, with human approval.

## What works today

| Area | Implemented capabilities |
|---|---|
| **Authentication** | Registration, sign-in and sign-out, password change, password reset (through a development-only outbox), device and session management |
| **Session security** | Argon2id password hashing, short-lived JWT access tokens, rotating HttpOnly refresh cookies with reuse detection, CSRF and Origin checks, rate limiting, failed-login throttling, audit log |
| **Organizations** | Several organizations per user, switching, invitations for registered users, suspension, four roles (Owner, Admin, Manager, Member), granting or removing the Owner role, last-owner protection |
| **Tenant isolation** | Membership checks, organization-scoped repositories, composite foreign keys and forced PostgreSQL Row-Level Security |
| **CRM** | Companies, contacts and leads with search, filters, sorting, pagination, duplicate checks and transactional lead conversion |
| **Opportunities and activities** | Deals and logged calls, meetings, emails and notes, entered manually or (deals) imported from a CRM |
| **Engagement** | Explainable company engagement score (`engagement-v1`) with its components and append-only snapshots |
| **Revenue figures** | Open, weighted, won and lost amounts, by stage and by company, with exact decimals and no currency conversion |
| **Buying signals** | Company-level signals, optionally linked to an opportunity: manual signals plus six automatic rules (`signals-v1`), with lifecycle and history |
| **Priorities and next actions** | Deterministic account and deal priorities (`priority-v1`) with reasons, evidence, freshness and suggested actions |
| **Background processing** | Redis-stream worker: CRM syncs with retries and crash recovery, webhook processing, daily engagement refresh, optional priority worker |
| **Application experience** | Responsive layouts, keyboard-accessible navigation, lazy-loaded pages with error recovery, honest loading, empty and error states |

### How far each part is verified

| Status | What it covers |
|---|---|
| **Implemented and tested** | Everything in the table above, except as noted below. Integration tests run the API against a real PostgreSQL under Row-Level Security |
| **Verified with mocked providers only** | HubSpot and Salesforce connectors: OAuth, paging, rate limits, token refresh, company, contact, lead (Salesforce) and deal sync, HubSpot webhooks and Salesforce change notifications |
| **Needs your own external credentials** | Connecting a real HubSpot or Salesforce account. Without app credentials the UI shows *Setup required* |
| **Off by default** | The priority worker (`PRIORITY_WORKER_ENABLED=false`). Until it runs, stored priorities and next actions show as not computed yet. The Docker Compose stack does not pass this setting to its worker |
| **Planned, not built** | AI agents, workflow automation, Customer 360 and Sales Pipeline screens, churn risk, renewals, analytics reports, email delivery, MFA. Unbuilt sections are marked *Soon* |

---

## Revenue Command Center

The Revenue Command Center is the landing page for deciding what deserves attention:

- **Revenue overview:** KPIs, pipeline by stage and top companies, for one currency at a time, with a won/lost period filter.
- **Priority accounts and opportunities:** stored rankings with tier, urgency, importance, confidence and a freshness label, plus an on-demand live "Why?".
- **Next actions:** suggested actions with reason and evidence, server-side filters and pagination. They are suggestions only: REVNEX does not execute or track them.
- **Buying signals:** an organization-wide, read-only list with filters and on-demand history.
- **Workspace:** CRM counts, lead pipeline, recent activity, and system and integration health.

Every panel reads the selected organization's real data through the API, checks its own permission and fails on its own.

---

## Architecture

REVNEX is a **modular monolith**: one FastAPI backend and one React frontend, with a separate worker process.

```mermaid
flowchart LR
    B[Browser] --> F["React SPA<br/>(Vite or nginx)"]
    F -->|/api/v1| A["FastAPI API<br/>role: revnex_app"]
    A --> P[("PostgreSQL 17<br/>Row-Level Security")]
    A --> R[("Redis 7")]
    R -->|job stream| W["Background worker<br/>role: revnex_worker"]
    W --> P
    W -->|OAuth and sync| C["HubSpot / Salesforce<br/>(mocked in tests)"]
    M["Alembic + provisioning<br/>role: revnex (owner)"] --> P
```

Three database logins keep privileges apart:

| Role | Used by | Limits |
|---|---|---|
| `revnex` (owner) | Migrations and provisioning only | Never used by the running API or worker |
| `revnex_app` | API | No schema changes; Row-Level Security applies. The API refuses privileged logins |
| `revnex_worker` | Background worker | Same table privileges and Row-Level Security as the API, plus one identifiers-only discovery function |

Details: [architecture](docs/architecture.md) and [database design](docs/database-design.md).

### Repository structure

| Path | Purpose |
|---|---|
| `backend/app/` | FastAPI application: `core`, `db`, `api/v1` and business `modules` |
| `backend/alembic/` | Database migrations |
| `backend/tests/` | Unit and integration tests, including the mocked CRM providers |
| `frontend/src/` | React and TypeScript application |
| `infrastructure/` | Docker Compose service definitions |
| `compose.yaml` | Docker Compose entry point (run it from the repository root) |
| `docs/` | Architecture, database, API, feature and setup documentation |
| `.github/workflows/` | GitHub Actions CI |

---

## Technology stack

| Layer | Technologies |
|---|---|
| Backend | Python 3.12+, FastAPI, Uvicorn, Pydantic v2, HTTPX |
| Database | PostgreSQL 17 (16+ required), SQLAlchemy 2 (async), asyncpg, Alembic |
| Cache and queue | Redis 7, redis-py |
| Frontend | React 19, TypeScript, Vite, React Router, Axios, Tailwind CSS v4, Lucide |
| Backend quality | Ruff, mypy (strict), pytest |
| Frontend quality | ESLint, TypeScript (strict), Vitest, Testing Library |
| Infrastructure and CI | Docker, Docker Compose, nginx, GitHub Actions |

---

## Getting started

Commands are for **Windows PowerShell**. Start in the **repository root** (the folder with `compose.yaml`) unless a step says otherwise. The [Development Guide](docs/development-guide.md) has the complete configuration reference and troubleshooting.

### Prerequisites

- Python 3.12 or newer (3.13 recommended; the commands below use it)
- Node.js 20.19+ or 22.12+ (24 recommended)
- Git
- Docker Desktop (WSL 2 engine), running

### 1. Clone the repository

```powershell
git clone https://github.com/namanmaithani16-design/REVNEX.git
cd REVNEX
```

### 2. Configure the environment files

```powershell
Copy-Item .env.example .env                          # Docker Compose
Copy-Item backend\.env.example backend\.env          # backend on Windows
Copy-Item frontend\.env.example frontend\.env.local  # frontend on Windows
```

Generate **three different** database passwords (letters and digits only, at least 16 characters). Each one goes in two files and must match:

| Role | Root `.env` | `backend\.env` |
|---|---|---|
| `revnex` (owner, migrations) | `POSTGRES_PASSWORD` | the password inside `MIGRATION_DATABASE_URL` |
| `revnex_app` (API) | `POSTGRES_APP_PASSWORD` | the password inside `DATABASE_URL` |
| `revnex_worker` (worker) | `POSTGRES_WORKER_PASSWORD` | the password inside `WORKER_DATABASE_URL` |

Then set `JWT_SECRET_KEY` (at least 32 characters) in **both** files, with a **different** value in each: `backend\.env` for the Windows backend, root `.env` for the Docker backend.

```powershell
# One database password (run three times)
-join ((48..57)+(65..90)+(97..122) | Get-Random -Count 32 | ForEach-Object {[char]$_})

# One JWT secret (run twice)
py -c "import secrets; print(secrets.token_urlsafe(48))"
```

- The worker has its **own** connection and never falls back to the API's login.
- Set the passwords **before** first starting PostgreSQL. It keeps the owner password from when its volume is created.
- `frontend\.env.local` needs no secrets: every `VITE_` variable is public.
- **Never commit real `.env` files.** They are git-ignored.

See [the configuration section](docs/development-guide.md#2-create-your-local-configuration-once) for the full variable reference.

### 3. Mode 1: databases in Docker, app on Windows

**PostgreSQL and Redis** (repository root):

```powershell
docker compose up -d --wait
```

**Backend** (terminal 1, from the repository root). If PowerShell refuses to run `Activate.ps1`, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once:

```powershell
cd backend
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt

alembic upgrade head
python -m app.db.provision
uvicorn app.main:create_app --factory --reload
```

`provision` sets the `revnex_app` and `revnex_worker` passwords. API documentation: http://localhost:8000/docs

**Frontend** (terminal 2, from the repository root):

```powershell
cd frontend
npm ci
npm run dev
```

Open **http://localhost:5173** (use `localhost`, not `127.0.0.1`) and create an account.

**Background worker** (terminal 3, from the repository root; needed for CRM syncs and scheduled refreshes):

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
python -m app.worker
```

To compute stored priorities, follow the [priority worker rollout](docs/priority-worker.md) before enabling it.

### 4. Mode 2: everything in Docker

From the repository root. Stop the Mode 1 backend first, because both use port 8000:

```powershell
docker compose --profile app up -d --build --wait
```

This runs the migrations and provisioning once, then starts the backend, worker and frontend.

- Application: http://localhost:3000 (use `localhost`, not `127.0.0.1:3000`: session refresh accepts only the origins in `CORS_ORIGINS`, `http://localhost:3000` by default)
- API documentation: http://localhost:8000/docs

---

## Testing and code quality

**Backend** (from `backend\`, virtual environment active):

```powershell
ruff check .
ruff format --check .
mypy
pytest
```

Integration tests are skipped unless the test databases are configured. They need a database whose name ends in `_test` and four variables: `REVNEX_TEST_DATABASE_URL`, `REVNEX_TEST_APP_DATABASE_URL`, `REVNEX_TEST_WORKER_DATABASE_URL` and `REVNEX_TEST_REDIS_URL`. See [the testing section](docs/development-guide.md#6-testing-and-code-quality).

**Frontend** (from `frontend\`):

```powershell
npm run lint
npm run typecheck
npm test
npm run build
```

GitHub Actions is configured to run these checks, the integration tests on PostgreSQL 17 and Redis 7, a migration round trip and a Docker Compose smoke test on pull requests and pushes to `main`.

---

## Documentation

| Document | Contents |
|---|---|
| [Development Guide](docs/development-guide.md) | Setup, configuration, testing, troubleshooting |
| [Architecture](docs/architecture.md) | System structure and design decisions |
| [Database Design](docs/database-design.md) | Schema, roles, Row-Level Security, migrations |
| [API Documentation](docs/api-documentation.md) | Endpoints, permissions and conventions |
| [Integrations](docs/integrations.md) | HubSpot and Salesforce connectors |
| [Engagement](docs/engagement.md) | Engagement score model |
| [Revenue](docs/revenue.md) | Revenue figures and currency rules |
| [Buying Signals](docs/signals.md) | Signal lifecycle and automatic rules |
| [Priority Worker](docs/priority-worker.md) | Stored priorities, rollout and operations |
| [Roadmap](docs/roadmap.md) | Plan and known gaps |

---

## Security and development status

Implemented controls include the authentication, tenant-isolation and database-role measures above, AES-256-GCM encryption of stored CRM credentials, verified webhooks, secret-safe logging and an audit log.

The frontend's nginx container sends security headers on every response, including error responses and proxied API answers: a same-origin Content-Security-Policy, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Cross-Origin-Opener-Policy` and `Cross-Origin-Resource-Policy` (defined once in `frontend/security-headers.conf`). CI checks them with `infrastructure/check-security-headers.sh`. They apply only to the Docker frontend (port 3000), not to the Vite development server.

The same container gzip-compresses pages, JavaScript, CSS, SVG and API JSON of 256 bytes or more for browsers that accept it. The responses that carry access or refresh tokens (`/api/v1/auth/register`, `/login`, `/refresh`) are never compressed. CI checks this with `infrastructure/check-compression.sh`.

**REVNEX is not ready for public deployment.** Known gaps include:

- No email delivery, email verification or multi-factor authentication.
- No HTTPS, secrets manager or production deployment configuration.
- No live HubSpot or Salesforce verification.
- The frontend's nginx image has no `Strict-Transport-Security` header (it belongs where HTTPS is terminated, which does not exist yet).
- No automated dependency vulnerability scanning in CI.

No SOC 2, GDPR or other compliance certification is claimed. The [roadmap](docs/roadmap.md) lists further gaps. No license has been published for this repository yet.

---

## Project vision

REVNEX aims to connect customer context with action, so that revenue teams can understand their customers, see what needs attention and manage relationships from first contact to renewal without switching between disconnected systems. Planned AI agents will be allow-listed and traced, and will require human approval before any external action.

**REVNEX: From First Touch to Lasting Revenue.**
