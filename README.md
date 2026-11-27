# REVNEX

**AI-Powered GTM Revenue Intelligence Platform**
*From First Touch to Lasting Revenue.*

REVNEX is a multi-tenant B2B SaaS platform that will help revenue teams unify customer data (CRM, email, meetings, billing, support, product usage), prioritize leads and deals, spot churn risk early, and automate customer-lifecycle workflows with AI agents that always keep a human in the loop.

```
First Touch → Lead → Qualification → Opportunity → Customer → Onboarding → Adoption → Retention → Renewal
```

> **Status: Sprint 1 — Foundation.** This sprint builds the technical base only: API, database plumbing, migrations, frontend shell, containers, tests and CI. No business features exist yet. All dashboard numbers are real zeros, not sample data.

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

# 2. Start PostgreSQL + Redis in Docker
docker compose up -d

# 3. Backend
cd backend
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
alembic upgrade head
uvicorn app.main:create_app --factory --reload      # http://localhost:8000/docs

# 4. Frontend (new terminal)
cd frontend
npm ci
npm run dev                                          # http://localhost:5173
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
| Backend tests | `backend> pytest` |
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
- **Authentication and tenant isolation are not implemented yet** (Sprint 2). Do not deploy this build publicly or load real customer data into it.
