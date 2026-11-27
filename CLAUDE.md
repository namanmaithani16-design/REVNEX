# CLAUDE.md — REVNEX

Guidance for AI coding assistants working in this repository.

## Project

REVNEX is a multi-tenant B2B SaaS "GTM Revenue Intelligence" platform built as a **modular monolith**: one FastAPI backend, one React frontend. It is a greenfield project; do not import code from other projects.

The owner is learning GTM engineering. When explaining decisions, keep it short and beginner-friendly, but never lower the engineering quality.

## Layout

- `backend/app/main.py`: `create_app()` factory (run with `uvicorn app.main:create_app --factory`)
- `backend/app/core/`: config (pydantic-settings), logging (JSON to stdout), exceptions, middleware
- `backend/app/db/`: `Base` (naming conventions), `Database` (engine + sessions), `models.py` (Alembic model registry)
- `backend/app/cache/redis.py`: `RedisClient` (optional; built from `REDIS_URL`, injected via `get_redis`)
- `backend/app/api/v1/`: router aggregation (`build_api_router`), health and dev-only endpoints
- `backend/app/modules/`: business modules (`models/schemas/service/router`): `identity` (auth), `organizations` (tenancy, RBAC in `permissions.py`, tenant context in `dependencies.py`), `companies`, `contacts`, `leads`, `audit`, `dashboard`
- `backend/app/db/repository.py`: `OrganizationRepository`, the only way CRM code queries business tables
- `backend/alembic/`: async migrations; the URL comes from settings, never from `alembic.ini`
- `frontend/src/app/`: config, navigation (single source of truth for sidebar + routes), routes, providers
- `frontend/src/services/`: the only place that calls the API (`apiClient` adds the bearer token and `X-Organization-ID`, and refreshes once on 401)
- `frontend/src/app/AuthProvider.tsx`: session restore, login/logout, selected organization; `useAuth()`
- `infrastructure/docker-compose.yml`: postgres + redis by default; `--profile app` adds migrate/backend/frontend

## Commands

Backend (in `backend/`, venv activated):
```
ruff check . && ruff format --check . && mypy && pytest
alembic upgrade head
alembic revision --autogenerate -m "message"   # then read it; `alembic check` must pass
```
Integration tests need `REVNEX_TEST_DATABASE_URL` pointing at a database whose name ends in `_test` (local: `revnex_test` in Docker PostgreSQL) and `REVNEX_TEST_REDIS_URL` (`redis://127.0.0.1:6379/15`).
Frontend (in `frontend/`):
```
npm run lint && npm run typecheck && npm test && npm run build
```
Docker (from repo root):
```
docker compose up -d                 # db + redis
docker compose --profile app up -d --build
```

## Rules

- **No fake functionality.** Unbuilt screens show "Coming in a future sprint". Dashboard numbers come from the selected organization's real data, never invented.
- **Schema changes only via Alembic.** Never call `Base.metadata.create_all()` in app code. Register new models in `app/db/models.py`.
- **Every business table is tenant-scoped**: inherit `OrganizationScopedMixin` (`organization_id` NOT NULL), include `organization_id` in unique constraints, and link to other business tables with **composite** foreign keys `(organization_id, x_id) → x(organization_id, id)`.
- **Tenant context**: business endpoints take `Depends(require_permission(Permission.X))` (organization from `X-Organization-ID`); `/organizations/{id}` endpoints use `require_organization_permission`. Never trust an organization id or role from the client. Query through `OrganizationRepository`; never write unscoped queries on business tables.
- **RBAC**: permissions live only in `modules/organizations/permissions.py`. Do not compare role names in routes or services; use `ctx.require(...)` / `ctx.require_record_access(...)`.
- **Audit**: sensitive actions call `record_event()` before the single `commit()`. Never put passwords, tokens or secrets in audit metadata (enforced).
- **Auth**: access tokens are short-lived JWTs (identity only, no roles); refresh tokens are opaque, hashed, rotated, HttpOnly-cookie only. Never log or return tokens or password hashes.
- **Config via environment only.** Add new settings to `app/core/config.py` with validation, and document them in `backend/.env.example`.
- **Secrets**: use `SecretStr`; never log or return them. Never commit `.env` files.
- **Errors**: raise `AppError` subclasses for expected failures; the API always responds with `{"error": {...}}`.
- **CORS**: explicit origins only; `*` is rejected by config validation.
- **Clients**: `Database` and `RedisClient` live on `app.state`, are injected with `Depends`, and are closed in the lifespan. No module-level connections.
- **Integration tests**: `pytest -m integration` needs `REVNEX_TEST_DATABASE_URL` / `REVNEX_TEST_REDIS_URL`; CI fails if they skip.
- **Ports**: Docker PostgreSQL is on host port **5433** (the dev machine has a native PostgreSQL 18 on 5432).
- **Frontend**: no `any`; components never read `import.meta.env` directly (use `app/config.ts`); API calls go through `services/`. Never store tokens or passwords in `localStorage` (the access token lives in memory in `services/session.ts`). Route guards and permission checks in the UI are convenience only.
- **AI agents (future)**: tool calls must be allow-listed, traced, and require human approval for external side effects.
- Keep tests honest: do not weaken assertions to make tests pass.
- Integration tests refuse databases whose name does not end in `_test`; never point them at a real database.
- Do not start the next sprint without the owner's approval.
