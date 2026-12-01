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
- `backend/app/db/tenancy.py`: transaction-local tenant context for PostgreSQL Row-Level Security (`set_current_user`, `set_current_organization`)
- `backend/app/db/provision.py`: `python -m app.db.provision` gives the runtime role `revnex_app` its password
- `backend/app/modules/identity/cleanup.py`: `python -m app.modules.identity.cleanup` (expired sessions/tokens)
- `backend/app/modules/integrations/`: CRM connectors. `providers/` (one file per provider + `base.py` interface + `registry.py`), `crypto.py` (AES-GCM), `credentials.py`, `ingestion.py` (provider-neutral), `jobs.py`/`sync.py`/`queue.py`/`worker.py` (Redis-stream worker), `webhooks.py`. See docs/integrations.md
- `backend/app/modules/opportunities/` (Sprint 4A) and `backend/app/modules/activities/` (Sprint 4B): deals and customer interactions. Activities are NOT the audit log; deleting a linked record must unlink activities (`activities/links.py`), never delete them
- `backend/app/modules/engagement/` (Sprint 4C): company engagement score `engagement-v1`. `scoring.py` is pure and deterministic (its parameters are versioned: change them only with a new model version); `service.py` computes fresh and appends `engagement_snapshots` only on change (never UPDATE/DELETE them); `refresh.py` is the worker's daily refresh. Every write path that changes a company's activities must call `refresh_companies` before its commit. See docs/engagement.md
- `backend/app/modules/revenue/` (Sprint 4D-1): read-only revenue aggregates over `opportunities`. Always per currency (never add currencies, never convert, never assume a currency for NULL), exact `NUMERIC`/`Decimal` with decimal strings in JSON, outcome from `status` only. See docs/revenue.md
- `backend/app/modules/signals/` (Sprint 4D-2): buying signals. Signal FACTS are immutable: `revnex_app` may UPDATE only `LIFECYCLE_COLUMNS` (column-level GRANT, migration 0011) and there is no update endpoint; `signals:update_own/any` authorize only dismiss / resolve / reactivate ("own" = creator or CURRENT company account owner). Expired is computed at read time, never stored. Every change writes a `buying_signal_events` row (append-only) and, for user actions, a label-only audit event (never the reason text or URL). Deleting an opportunity must unlink signals via `signals/links.py` in the same transaction. Deleting a company deletes its signals and history (deliberate retention policy). Sprint 4D-3: `rules.py` (signals-v1, pure, versioned PARAMETERS) + `detection.py` (runs INSIDE the changing transaction / CRM-record savepoint; only touches `source = 'derived'` rows; per-company advisory lock taken after the engagement lock or the opportunity row lock). Every write path that changes activities or opportunities must call detection. Event dedup keys use only stable identities (CRM record version, or `opportunities.change_revision`), NEVER the current time; no stable identity = skip and record the reason. `external_created_at` is filled once and never replaced by REVNEX's import time. See docs/signals.md section 10
- `backend/app/modules/intelligence/` (Sprint 4E): priority-v1. `rules.py` is pure and deterministic (versioned PARAMETERS; change only with a new model version); `service.py` loads facts with the shared 7-query loader. Sprint 4E-3b.1: `models.py` (`company_priorities`, `opportunity_priorities`, `priority_fanout_requests`, migration 0013) holds DERIVED data written ONLY through `store.py` (plain SQL, compare-and-swap on `dirty_revision`/`computed_revision`). Ranking columns are taken from `rules.company_sort_key`/`opportunity_sort_key`, never re-derived. A stored priority may be presented as current only when `store.company_freshness` / `store.opportunity_freshness` (or their `*_freshness_sql` versions) say `current` (pending / outdated_model / dirty / expired otherwise); validity is capped at 24 hours (CHECK). Caller contract: capture the revision FIRST (`capture_company_revisions`: advisory locks, then mark or read), THEN load facts and compute, THEN `write_*_result` with the captured revision; every change to a priority input marks the row dirty in the same transaction. Lock order: advisory locks, then `company_priorities` rows, then `opportunity_priorities` rows (ascending ids; use `mark_dirty` for both). In a write transaction capture/mark OUTSIDE the savepoint and recompute INSIDE `begin_nested()`. Sprint 4E-3b.2c worker primitives (`store.py`): `try_lock_companies` (never waits), `lock_and_read_*_revisions`, `lock_group_rows` (one ascending opportunity-row sequence per batch; `write_company_result` uses it too), `ensure_pending_*` (commit in their own short transaction), `record_failure` (pre-attempt committed revision + the discovery function's exact due condition; NEVER writes revisions or results), `delete_orphan_result` (CAS), `record_fanout_failure` (newest pending generation only). The worker never self-marks. Stored priorities are read ONLY through `intelligence/listing.py` (Sprint 4E-3b.3, the company / opportunity list endpoints: `priority` per item and `sort=priority`): always with `freshness`, metrics only for current / dirty / expired, null `priority` without companies + opportunities + signals read access (403 on `sort=priority`), one batch query per page. Sprint 5.2: the stored suggested actions are read ONLY through `intelligence/next_actions.py` (`GET /intelligence/actions`, read-only, same permissions; usable = current / dirty / expired, the rest counted in `not_computed`); `intelligence/actions.py` maps every `rules.ACTION_CATALOG` code to exactly one display category (checked at import) and builds the stable id `{code}:{entity_type}:{entity_id}`. Never add due dates or completion state to actions. No SECURITY DEFINER function for priorities without the separately reviewed migration 0014
- `backend/app/modules/intelligence/invalidation.py` (Sprint 4E-3b.3): `PriorityInvalidation`, the ONLY way write paths mark stored priorities. Every write that changes a priority input (the `*_INPUT_FIELDS` there; companies, opportunities, activities, signals, lead conversion, member removal, CRM ingestion, the daily engagement refresh) calls `apply` as the LAST step before its commit (mark-only, no advisory lock; a deletion calls `mark` BEFORE it and `request_fanouts` after). Opportunity changes to status / amount / currency `watch_currencies` BEFORE the change, so a currency fan-out is requested only when the effective thresholds change. CRM ingestion collects per record and marks once per page (`IngestionEngine.invalidate_priorities`), never inside a record savepoint
- `backend/app/worker.py`: `python -m app.worker` (background worker process; connects only with `WORKER_DATABASE_URL` as `revnex_worker`)
- `backend/app/modules/intelligence/refresh.py` + `loop.py` (Sprint 4E-3b.2c): the priority worker (batch processors, fan-out, the cycle). OFF unless `PRIORITY_WORKER_ENABLED=true`; `PRIORITY_LOCK_TIMEOUT_MS` must stay strictly below the effective `deadlock_timeout` (verified at startup and every cycle; fails closed). Never let the worker self-mark, never load facts before capturing revisions, never back off transient lock errors. See docs/priority-worker.md
- `backend/app/db/worker_identity.py` (Sprint 4E-3b.2b): `validate_worker_settings` / `verify_worker_connection`, the worker's startup and provisioning identity checks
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
Integration tests need `REVNEX_TEST_DATABASE_URL` (the owner) , `REVNEX_TEST_APP_DATABASE_URL` (role `revnex_app`) and `REVNEX_TEST_WORKER_DATABASE_URL` (role `revnex_worker`), all pointing at a database whose name ends in `_test` (local: `revnex_test` in Docker PostgreSQL), and `REVNEX_TEST_REDIS_URL` (`redis://127.0.0.1:6379/15`).
Alembic uses `MIGRATION_DATABASE_URL` (owner); the API uses `DATABASE_URL` (`revnex_app`). After migrating, run `python -m app.db.provision`.
Worker: `python -m app.worker` (needs `REDIS_URL`). Integration tests also need `REVNEX_TEST_REDIS_URL`.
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
- **Database roles**: the API connects ONLY as `revnex_app` (no DDL, subject to RLS) and refuses privileged logins, the worker login and any login that may run the priority discovery (`_API_ONLY_CHECK`, API pool only); never give it the owner URL, never weaken `_PRIVILEGE_CHECK` or `_API_ONLY_CHECK`. The worker's pool is built ONLY with `Database.from_settings(settings, worker=True)` (from `WORKER_DATABASE_URL`, no fallback). PostgreSQL 16+ is required from migration 0014 on. Every migration that adds a table must `GRANT` the minimum privileges to `revnex_app`. The worker connects ONLY as `revnex_worker` (migration 0014: NOINHERIT, member of `revnex_app` WITH INHERIT TRUE, SET FALSE, so the same grants and RLS) and never falls back to `DATABASE_URL`. Its only extra power is EXECUTE on `revnex_priority_due_work` (SECURITY DEFINER, owned by the NOLOGIN, member-less `revnex_priority_discovery` role, which has only column-level SELECT and discovery-only policies; identifiers only, cross-tenant by design). Never add members, table-level grants or new columns to `revnex_priority_discovery` without a reviewed migration; `test_worker_security.py` pins all of this.
- **Row-Level Security**: organization-owned tables need `ENABLE` + `FORCE ROW LEVEL SECURITY` and SELECT/INSERT/UPDATE/DELETE policies (append-only / no-delete tables such as `engagement_snapshots`, `buying_signals`, `buying_signal_events` get policies only for the commands they are granted) on `public.revnex_current_organization_id()` (copy migration `0003`), plus coverage in `tests/integration/test_rls.py`. Set tenant context only via `app/db/tenancy.py`, and only AFTER the application has verified access. RLS is a second layer: keep the application-level checks.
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
- **Integrations**: provider-specific code only in `providers/<name>.py`; shared code uses the neutral types in `providers/base.py`. Never store or log tokens in plaintext (use `credentials.py`), never return them from the API, never put provider response bodies into errors/logs. Long provider calls run in the worker, never in a request handler (exception: the short OAuth exchange and connection test). The worker must load jobs inside the organization named in the message (RLS); cross-tenant lookups only via the five identifiers-only `SECURITY DEFINER` functions: the four integration/engagement ones owned by the migration owner (`revnex_route_webhook`, `revnex_route_salesforce_webhook`, `revnex_integration_due_work`, `revnex_engagement_candidates`) and `revnex_priority_due_work` (migration 0014, owned by `revnex_priority_discovery`, EXECUTE for `revnex_worker` only; see Database roles). `test_rls.py` pins exactly these five; a sixth needs its own reviewed migration. Webhook URLs that contain secrets must stay redacted in logs (`loggable_path`). Tests use `tests/fake_crm.py` (mocked providers): never claim live-provider verification without a real account.
- **AI agents (future)**: tool calls must be allow-listed, traced, and require human approval for external side effects.
- Keep tests honest: do not weaken assertions to make tests pass.
- Integration tests refuse databases whose name does not end in `_test`; never point them at a real database.
- Do not start the next sprint without the owner's approval.
