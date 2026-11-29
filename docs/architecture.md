# REVNEX Architecture

## 1. The big picture

```
            Browser
               │  HTTPS
               ▼
   ┌───────────────────────┐        ┌──────────────────────────────┐
   │ Frontend (React SPA)  │  /api  │ Backend API (FastAPI)        │
   │ served by nginx       ├───────►│  api → modules → db          │
   └───────────────────────┘        └──────┬──────────────┬────────┘
                                           │              │
                                   ┌───────▼──────┐ ┌─────▼──────┐
                                   │ PostgreSQL 17│ │  Redis 7   │
                                   │ (source of   │ │ (cache /   │
                                   │  truth)      │ │  queues)   │
                                   └──────────────┘ └────────────┘
```

**In plain words**

- **API**: a *messenger* between applications. The frontend asks "is the system healthy?"; the API answers in JSON.
- **PostgreSQL**: an *organized digital filing cabinet*. Every customer, deal and email will live in labelled drawers (tables).
- **Redis**: *fast temporary memory*, like sticky notes on your desk. Quick to read, used for caching and job queues later.
- **Docker**: a *portable box* holding an application and everything it needs, so it runs the same on any computer or cloud.
- **Alembic**: a *history book for database changes*. Every change to the filing cabinet's layout is a numbered chapter you can replay.

## 2. Why a modular monolith?

A **monolith** is one deployable application. A **modular** monolith keeps clear walls between business areas inside that one application.

| Option | Good | Bad for us now |
|---|---|---|
| Microservices | Teams deploy independently | Many moving parts, network failures, distributed data: too heavy for a small team |
| Plain monolith | Simple | Code tangles over time |
| **Modular monolith** ✅ | Simple to run, clear boundaries, and modules can be split out later if ever needed | Needs discipline at the boundaries |

Think of a house with separate rooms (modules) under one roof (one deployment), instead of separate houses connected by roads (microservices).

## 3. Backend layers

```
backend/app/
├── main.py            create_app() factory: wires config, logging, middleware, routers
├── core/              cross-cutting: config, logging, exceptions, middleware
├── api/v1/            HTTP routers (thin: validate input, call a service, return a schema)
├── schemas/           shared Pydantic response/request contracts
├── db/                Base + mixins, Database (engine + sessions), OrganizationRepository, model registry
├── cache/             RedisClient (async redis-py pool)
└── modules/
    ├── identity/      users, sessions, refresh/reset tokens, password hashing, JWT, /auth
    ├── organizations/ organizations, memberships, RBAC permissions, tenant context, /organizations
    ├── companies/     /companies
    ├── contacts/      /contacts
    ├── leads/         /leads (+ conversion)
    ├── audit/         audit_events + record_event()
    └── dashboard/     /dashboard/summary (real counts)
```

Cross-cutting helpers added in Sprint 2: `core/rate_limit.py` (Redis or in-memory limiter), `core/email.py` (email delivery abstraction), `schemas/common.py` (pagination, input normalization).

Every future business module follows the same internal shape:

| File | Responsibility | Analogy |
|---|---|---|
| `router.py` | HTTP endpoints | The waiter takes the order |
| `service.py` | Business rules | The chef decides how to cook |
| `repository.py` | Database queries | The pantry clerk fetches ingredients |
| `models.py` | SQLAlchemy tables | The pantry shelves |
| `schemas.py` | Pydantic input/output shapes | The menu: what can be ordered and served |

**Rule:** modules call each other's *services*, never each other's tables. This keeps the walls between rooms intact.

### Modules

| Module | Purpose | Sprint |
|---|---|---|
| `identity`, `organizations`, `audit` | Users, login, sessions, organizations, memberships, roles, tenant isolation, audit trail | 2 ✅ |
| `companies`, `contacts`, `leads`, `dashboard` | Accounts, people, leads and conversion; live dashboard counts | 2 ✅ |
| `opportunities` | Deals with status (open/won/lost), amount + currency, probability, close dates; manual (4A-1) and imported from HubSpot/Salesforce through the integrations ingestion (4A-2) | 4 (4A-1 ✅, 4A-2 ✅) |
| `activities` | Customer interactions (calls, meetings, emails, notes) with one optional company / contact / lead / opportunity link each; one paginated timeline API for every view; separate from the audit log | 4 (4B ✅) |
| `signals` | Buying signals: manual signals with an immutable fact record, lifecycle (dismiss / resolve / reactivate, expiry computed at read time) and append-only history; derived signals follow in 4D-3 ([signals.md](signals.md)) | 4 (4D-2) |
| `revenue` | Revenue intelligence: per-currency open pipeline, weighted pipeline, won and lost, by stage and by company; read-only aggregates over opportunities, never a cross-currency total ([revenue.md](revenue.md)) | 4 (4D-1) |
| `engagement` | Company engagement score engagement-v1: deterministic and explainable (Volume, Recency, Consistency, Breadth), computed fresh for display, append-only snapshots on change and by the worker's daily refresh ([engagement.md](engagement.md)) | 4 (4C) |
| `pipeline` | Pipeline board (Kanban), stage management | later |
| `integrations`, `ingestion` | HubSpot, Salesforce, Gmail, billing, support connectors and data pipelines | 5 |
| `customer360`, `intelligence` | Unified timeline, lead scoring | 6 |
| `agents` | AI research and outreach agents (LangGraph/OpenAI) with human approval | 7 |
| `workflows`, `workers` | Event-driven automation, background jobs on Redis | 8 |
| `risk`, `renewals` | Health scores, churn signals, renewal intelligence | 9 |
| `analytics` | Revenue reporting | 10 |

### Dependency injection

Endpoints *receive* what they need instead of creating it. For example, the readiness endpoint asks for a `Database` via `Depends(get_database)` and a `RedisClient` via `Depends(get_redis)`. In production those are the real connection pools; in tests we hand it fakes. That is how the unit tests run without any database or Redis.

Both clients are created once in `create_app()`, stored on `app.state`, and closed in the lifespan shutdown. There are no module-level global connections.

### Request lifecycle

1. `CORSMiddleware` checks that the browser origin is allowed.
2. `RequestContextMiddleware` assigns an `X-Request-ID`, times the request, logs it, and converts any crash into a safe 500 response.
3. FastAPI validates input with Pydantic.
4. **Dependencies** run before the endpoint: `CurrentAuthDep` (who are you?), then `require_permission(...)` (which organization, is your membership active, may you do this?).
5. The endpoint calls a **service**; the service uses an organization-scoped **repository**, records an **audit event**, and commits once.
6. Errors leave in one consistent JSON shape (see [api-documentation.md](api-documentation.md)).

## 3a. Identity and access (Sprint 2)

### Sign-in and tokens

```
 Browser                                   API                                  PostgreSQL
   | POST /auth/login {email,password}      |                                       |
   |--------------------------------------->| verify Argon2id hash                  |
   |                                        | create auth_session + refresh token ->| (hash only)
   |<---------------------------------------|                                       |
   |  body: access JWT (15 min)             |                                       |
   |  Set-Cookie: revnex_refresh (HttpOnly) |                                       |
   |                                        |                                       |
   | GET /companies  Authorization: Bearer  |                                       |
   |   X-Organization-ID: <org>             | verify JWT -> load user + session --->|
   |--------------------------------------->| load membership -> check permission ->|
   |                                        | query WHERE organization_id = <org> ->|
   | ... 15 minutes later: 401 token_expired|                                       |
   | POST /auth/refresh (cookie + CSRF hdr) | old token -> used_at; new token ----->|
   |<---------------------------------------| new JWT + rotated cookie              |
```

**Why two tokens?** A token that works for a long time is dangerous if stolen, and one that expires quickly would make you log in every 15 minutes. So the browser holds a short-lived **access token** in memory, plus a long-lived **refresh token** that JavaScript cannot read and that is sent only to `/api/v1/auth`. Every refresh *rotates* the refresh token; presenting an already-used one means it was copied, so the whole session is revoked (**reuse detection**).

**Why the database check on every request?** A JWT alone cannot be "taken back". By loading the session row (`sid` claim) and the user on each request, logout, password changes, disabled accounts and reuse detection take effect **immediately**.

**Frontend side:** `AuthProvider` restores the session on page load by calling `/auth/refresh`. The API client attaches the token and `X-Organization-ID`, and on `401 token_expired` refreshes **once** (concurrent requests share one refresh; browser tabs take turns via the Web Locks API) and retries.

### Multi-tenancy and RBAC

- **Tenant = organization.** Users and organizations are many-to-many through `organization_memberships` (role + status).
- **Organization selection:** the user picks an organization in the switcher; the frontend sends its id in `X-Organization-ID` (or in the path for `/organizations/{id}`). The server re-verifies the membership on every request; the id is never trusted on its own.
- **RBAC:** `modules/organizations/permissions.py` is the single table mapping roles (Owner ⊃ Admin ⊃ Manager ⊃ Member) to permissions. Endpoints declare the permission they need (`require_permission(Permission.COMPANIES_DELETE)`); no route compares role names. Resource-level rules ("Members edit only their own leads") live in `OrganizationContext.require_record_access`.
- **Isolation in depth:** request checks, then organization-scoped repositories, then composite foreign keys, then **PostgreSQL Row-Level Security** (Sprint 2.5). After verifying the membership, the API tells PostgreSQL the tenant for the current *transaction* (`app/db/tenancy.py`); the database then hides every other organization's rows even from a query that forgot its filter. The API connects as the restricted role `revnex_app` and refuses to run as a superuser/owner. See [database-design.md](database-design.md#3-tenant-isolation-how-organization-a-never-sees-organization-bs-data) (sections 3, 3a, 3b).

```
 request ─▶ verify JWT + session ─▶ SET app.current_user_id (transaction-local)
         ─▶ verify ACTIVE membership in X-Organization-ID ─▶ SET app.current_organization_id
         ─▶ permission check ─▶ query (WHERE organization_id = …)  ─▶ PostgreSQL RLS policy re-checks
         ─▶ COMMIT/ROLLBACK: settings vanish; the pooled connection carries no tenant
```

### Sessions, devices and cleanup (Sprint 2.5)

- **Devices:** each sign-in is an `auth_session`. Users can list their sessions and sign out one device or all others (`/auth/sessions`); revocation takes effect on the next request because every request checks the session row.
- **Login throttling:** repeated failed sign-ins for one email block that email for a short window (`LoginFailureThrottle`, Redis or in-memory), in addition to per-IP/per-email attempt limits.
- **Session cleanup:** `python -m app.modules.identity.cleanup` deletes sessions that ended (expired or revoked) more than `AUTH_CLEANUP_RETENTION_DAYS` (7) ago, their refresh tokens, and used/expired password-reset tokens. It works in **bounded batches** (`AUTH_CLEANUP_BATCH_SIZE`), each in its own short transaction with `FOR UPDATE SKIP LOCKED`, never touches an active session, never deletes the used tokens of a live session (they power reuse detection), and is safe to run repeatedly or concurrently. **Scheduling:** there is no background worker yet (Sprint 5), so run it from the OS scheduler, e.g. hourly:
  - Windows Task Scheduler: action `C:\…\REVNEX\backend\.venv\Scripts\python.exe`, arguments `-m app.modules.identity.cleanup`, start in `C:\…\REVNEX\backend`.
  - Linux cron: `0 * * * * cd /srv/revnex/backend && .venv/bin/python -m app.modules.identity.cleanup`
  - Docker: `docker compose --profile app run --rm backend python -m app.modules.identity.cleanup`
  - Kubernetes (later): a `CronJob` running the same command.

### Integrations and the background worker (Sprint 3)

See **[integrations.md](integrations.md)** for the full design. In short:

* **Provider adapters** (`providers/hubspot.py`, `providers/salesforce.py`) implement one interface (`providers/base.py`): OAuth URLs and token exchange/refresh/revoke, account discovery, paged record fetching, error normalization. They return records in a provider-neutral shape.
* **Shared ingestion** (`ingestion.py`) validates with the API's own schemas, deduplicates by strong identifiers (domain/email, never names), and merges with a three-way rule that keeps edits made in REVNEX.
* **Worker** (`python -m app.worker`): a separate process. PostgreSQL holds job state (`sync_jobs`); a Redis **stream** with a consumer group delivers "job X of organization Y is ready" (at-least-once; replays are harmless because the worker re-checks the job under RLS). A per-connection Redis lock, heartbeats, back-off retries and a sweeper (due retries, crashed jobs, schedules) make it reliable. ARQ was evaluated and not used: its current release pins `redis<6`, which conflicts with the project's Redis client.
* **Credentials** are AES-256-GCM encrypted with versioned keys; the browser never sees a provider token.

```
 API (request) ──insert job──▶ PostgreSQL ◀──claim / progress / result── worker
      │                                                                  ▲
      └──XADD──▶ Redis stream ──XREADGROUP──────────────────────────────┘
                  (+ per-connection lock)          provider APIs ◀──┘
```

### Audit trail

`record_event()` adds an `audit_events` row **in the same transaction** as the action (if the action rolls back, so does the event). Events cover registration, logins (success and failure), logout, refresh-token reuse, password reset/change, organization and membership changes, and create/update/delete/convert of companies, contacts and leads. Metadata holds only non-sensitive facts such as changed field *names*; keys like `password`, `token` or `secret` are refused.

### Configuration

`app/core/config.py` reads environment variables once at startup and **validates** them. A wrong `DATABASE_URL`, a `*` CORS origin, or `DEBUG=true` in production stops the app immediately with a clear message, instead of failing mysteriously later.

### Logging

Logs go to **standard output** as JSON (one line per event), which is what cloud platforms collect. Each line carries the request ID, so you can follow one request through the logs. Fields named like `password`, `token` or `secret` are automatically replaced with `[REDACTED]`. Query strings are never logged.

### Health vs readiness

| Endpoint | Question | Checks DB? | Used by |
|---|---|---|---|
| `/api/v1/health` | "Is the process alive?" | No | Container restart policy |
| `/api/v1/health/ready` | "Can it serve real traffic?" | Yes: PostgreSQL `SELECT 1` and Redis `PING` (if configured), run concurrently with timeouts | Load balancer routing |

They are kept separate on purpose. If the database blips, we want traffic paused (not ready), not the API container killed and restarted (not alive).

## 4. Frontend structure

*Sprint 3 adds `pages/integrations/` (overview with provider cards, connection detail with sync history, OAuth callback page), `services/integrationService.ts`, and a real integration-status panel on the dashboard.*


```
frontend/src/
├── app/         config, navigation (sidebar + routes), routes, AuthProvider, ToastProvider, health provider
├── layouts/     AppLayout (sidebar + top bar), AuthLayout (sign-in pages)
├── components/  ui/ (Button, fields, dialogs, pagination…), auth/ (route guards), crm/, layout/
├── pages/       auth/, companies/, contacts/, leads/, settings/, Overview, Onboarding, ComingSoon
├── services/    apiClient (token + org headers, refresh), session, auth/organization/crm services
├── hooks/       useAuth, useApiQuery, useListParams, useMembers, …
├── lib/         form validation, labels/formatting
└── types/       TypeScript types mirroring backend schemas
```

- **Route guards** (`RequireAuth`, `RequireOrganization`) are for user experience only; the API enforces access on every request.
- **List state in the URL**: page, search and filters live in the query string (`/companies?q=acme&page=2`).
- **Switching organizations** remounts the page, so no data from the previous organization stays on screen.

- **One source of truth for navigation**: `navigation.ts` drives both the sidebar and the routes, so they can never drift apart.
- **One health poller**: `BackendHealthProvider` polls every 30s and shares the result with the top bar and the dashboard.
- **API URL from environment**: `VITE_API_BASE_URL`. In Docker it is empty and nginx proxies `/api` to the backend (same origin, no CORS needed).

## 5. Runtime topologies

**Mode 1, hybrid (daily development):** PostgreSQL and Redis in Docker; backend and frontend run directly on Windows with hot reload.

| From | To PostgreSQL | To Redis |
|---|---|---|
| Windows (backend/.env) | `127.0.0.1:5433` | `127.0.0.1:6379` |
| Inside Docker network | `postgres:5432` | `redis:6379` |

*Why different?* Inside Docker, containers find each other by **service name** on a private network. Windows reaches them through **published ports**. We publish PostgreSQL on 5433 because this machine already runs a native PostgreSQL on 5432.

**Mode 2, full stack in Docker:** `--profile app` adds `migrate` (runs `alembic upgrade head` once, then exits), `backend`, and `frontend` (nginx). Startup order is enforced with health checks: postgres healthy → migrate done → backend healthy → frontend.

## 6. Cloud-readiness principles

| Principle | How REVNEX does it |
|---|---|
| Config from environment | pydantic-settings; no hard-coded hosts or secrets |
| Stateless processes | No local files or in-memory sessions; sessions and tokens live in PostgreSQL, rate-limit counters in Redis |
| Containers | Slim, non-root images for backend and frontend |
| External backing services | Database and Redis are reached by URL only, so they can be swapped for managed services |
| Health/readiness probes | `/api/v1/health`, `/api/v1/health/ready` |
| Logs to stdout | JSON logs |
| Portable code | No Windows-only code or absolute paths |
| Migrations as a release step | Separate `migrate` job, never on app startup |

## 7. Future AI architecture (reserved, not built)

AI agents (Sprint 7) will live in `modules/agents` and follow these guardrails:

- **Tool allow-lists**: an agent can only call tools explicitly registered for it.
- **Structured outputs**: every model response is validated against a Pydantic schema.
- **Tracing**: every agent run, prompt, tool call and result is stored for audit.
- **Human-in-the-loop**: anything with an external side effect (sending an email, updating a CRM) requires explicit user approval.
- **Tenant scoping**: agents only see the current tenant's data.
