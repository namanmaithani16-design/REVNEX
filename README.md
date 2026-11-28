# REVNEX

**AI-Powered GTM Revenue Intelligence Platform**
*From First Touch to Lasting Revenue.*

REVNEX is a multi-tenant B2B SaaS platform that will help revenue teams unify customer data (CRM, email, meetings, billing, support, product usage), prioritize leads and deals, spot churn risk early, and automate customer-lifecycle workflows with AI agents that always keep a human in the loop.

```
First Touch → Lead → Qualification → Opportunity → Customer → Onboarding → Adoption → Retention → Renewal
```

> **Status: Sprint 3 — Data integrations** (awaiting owner review), on top of Sprint 2.5 (security hardening) and Sprint 2 (identity, multi-tenancy & core CRM). Users can register, sign in, create and switch organizations, invite colleagues with roles, and manage companies, contacts and leads (including lead conversion). Every number on the dashboard comes from the selected organization's real data. Integrations, pipeline, AI agents and analytics are honest "coming soon" screens.

## What works today

| Area | Highlights |
|---|---|
| **Accounts** | Register, sign in/out, password reset (dev outbox until an email provider is connected), change password |
| **Security** | Argon2id passwords; 15-minute JWT access tokens; rotating HttpOnly refresh cookie with reuse detection; CSRF header; rate limiting; audit log |
| **Organizations** | Many organizations per user, organization switcher, invitations, Owner/Admin/Manager/Member roles, suspension, ownership transfer, last-owner protection |
| **Tenant isolation** | Every request checks your membership; every query is scoped to the organization; PostgreSQL composite foreign keys reject cross-organization links; **PostgreSQL Row-Level Security** hides other organizations' rows from the API's restricted database role |
| **Sessions** | See and sign out your devices; throttling after repeated failed sign-ins; cleanup command for expired sessions and tokens |
| **Integrations** | Connect HubSpot or Salesforce (OAuth; tokens encrypted with AES-256-GCM); background worker imports companies, contacts, leads and deals without overwriting REVNEX edits; sync history, retries, scheduled syncs, verified HubSpot webhooks and Salesforce change notifications (Outbound Messages to a per-connection secret URL). Verified against **mocked** providers; see [docs/integrations.md](docs/integrations.md) to connect real accounts |
| **CRM** | Companies, contacts and leads with search, filters, sorting, pagination; duplicate detection by domain/email; transactional lead → contact (+ company) conversion |

---

## What is in this repository?

| Folder | What it is | In plain words |
|---|---|---|
| [backend/](backend/) | Python **FastAPI** service | The "kitchen": receives requests, does the work, talks to the database |
| [frontend/](frontend/) | **React + TypeScript** web app | The "dining room": what users see and click |
| [infrastructure/](infrastructure/) | **Docker Compose** file | Recipe to start PostgreSQL, Redis and the app in containers |
| [docs/](docs/) | Documentation | Architecture, database, API, setup guide, roadmap |
| [.github/workflows/](.github/workflows/) | **GitHub Actions** CI | A robot that tests every change automatically |

## Technology stack

| Layer | Technology |
|---|---|
| Backend | Python 3.13 (3.12+ supported), FastAPI, Uvicorn, Pydantic v2, pydantic-settings |
| Database | PostgreSQL 17, SQLAlchemy 2 (async), asyncpg, Alembic |
| Cache / queues | Redis 7 (async redis-py; connected and health-checked now, used for caching and queues later) |
| Frontend | React 19, TypeScript (strict), Vite, Tailwind CSS v4, React Router, Axios, Lucide icons |
| Quality | Ruff, mypy (strict), Pytest, ESLint, Vitest, Testing Library |
| Infrastructure | Docker, Docker Compose, GitHub Actions |

## Quick start (Windows / PowerShell)

Prerequisites: Python 3.12+, Node.js 20.19+ (24 recommended), Git, and **Docker Desktop** for the database.

```powershell
# 1. Configuration files (these copies are git-ignored)
Copy-Item .env.example .env
Copy-Item backend\.env.example backend\.env
Copy-Item frontend\.env.example frontend\.env.local
#    Then set POSTGRES_PASSWORD (.env + MIGRATION_DATABASE_URL in backend\.env), a different
#    POSTGRES_APP_PASSWORD (.env + DATABASE_URL in backend\.env, user revnex_app) and a
#    JWT_SECRET_KEY in both files; see docs/development-guide.md section 2.

# 2. Start PostgreSQL + Redis in Docker
docker compose up -d

# 3. Backend
cd backend
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
alembic upgrade head                                # as the database owner
python -m app.db.provision                          # restricted API role gets its password
# (optional) background worker for integrations, in another terminal: python -m app.worker
uvicorn app.main:create_app --factory --reload      # http://localhost:8000/docs

# 4. Frontend (new terminal)
cd frontend
npm ci
npm run dev                                          # http://localhost:5173 → "Create an account"
```

Or run **everything** in containers:

```powershell
docker compose --profile app up -d --build
# Frontend: http://localhost:3000   API docs: http://localhost:8000/docs
```

The full step-by-step guide, including troubleshooting, is in [docs/development-guide.md](docs/development-guide.md).

## Useful commands

| Task | Command (run inside the folder shown) |
|---|---|
| Backend tests | `backend> pytest` (set `REVNEX_TEST_DATABASE_URL` to the `revnex_test` database to run the integration tests) |
| Backend lint / format / types | `backend> ruff check . ; ruff format . ; mypy` |
| New migration | `backend> alembic revision --autogenerate -m "add companies"` |
| Frontend lint / types / tests | `frontend> npm run lint ; npm run typecheck ; npm test` |
| Frontend production build | `frontend> npm run build` |

## Documentation

- [Architecture](docs/architecture.md): how the system is organized and why
- [Database design](docs/database-design.md): PostgreSQL, migrations, multi-tenancy plan
- [API documentation](docs/api-documentation.md): endpoints and error format
- [Development guide](docs/development-guide.md): setup, environment variables, testing, troubleshooting
- [Roadmap](docs/roadmap.md): the 20-week plan

## Security notes

- No real credentials are committed. `.env` files are git-ignored; only `.env.example` templates are tracked.
- Authentication, RBAC, tenant isolation and PostgreSQL Row-Level Security are implemented and tested, and the API runs as a restricted database role. This build is still **not ready for public deployment**: there is no email provider (so no email verification or security emails), no multi-factor authentication, and no HTTPS setup. See [docs/roadmap.md](docs/roadmap.md#deferred-from-sprint-2-known-gaps-not-hidden). No compliance certification (SOC 2, GDPR…) is claimed.
