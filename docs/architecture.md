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
├── db/                Base (naming conventions), Database (engine + sessions), model registry
├── cache/             RedisClient (async redis-py pool)
└── modules/           business modules (Sprint 2+)
```

Every future business module follows the same internal shape:

| File | Responsibility | Analogy |
|---|---|---|
| `router.py` | HTTP endpoints | The waiter takes the order |
| `service.py` | Business rules | The chef decides how to cook |
| `repository.py` | Database queries | The pantry clerk fetches ingredients |
| `models.py` | SQLAlchemy tables | The pantry shelves |
| `schemas.py` | Pydantic input/output shapes | The menu: what can be ordered and served |

**Rule:** modules call each other's *services*, never each other's tables. This keeps the walls between rooms intact.

### Planned modules

| Module | Purpose | Sprint |
|---|---|---|
| `tenants`, `auth` | Workspaces, users, roles, login, tenant isolation | 2 |
| `companies`, `contacts` | Accounts, people, leads | 3 |
| `pipeline` | Opportunities, stages, activities | 4 |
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
3. FastAPI validates input with Pydantic, runs the endpoint, and validates the output schema.
4. Errors leave in one consistent JSON shape (see [api-documentation.md](api-documentation.md)).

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

```
frontend/src/
├── app/         config.ts (env), navigation.ts (sidebar + routes), routes.tsx, health provider
├── layouts/     AppLayout: sidebar + top bar + page outlet
├── components/  reusable UI (Panel, StatCard, Badge, EmptyState, SystemStatusPanel…)
├── pages/       OverviewPage, ComingSoonPage, NotFoundPage
├── services/    apiClient (Axios) + healthService: the only code that calls the API
├── hooks/       useSystemStatusPolling, useBackendHealth
└── types/       TypeScript types mirroring backend schemas
```

- **One source of truth for navigation**: `navigation.ts` drives both the sidebar and the routes, so they can never drift apart.
- **One health poller**: `BackendHealthProvider` polls every 30s and shares the result with the top bar and the dashboard.
- **API URL from environment**: `VITE_API_BASE_URL`. In Docker it is empty and nginx proxies `/api` to the backend (same origin, no CORS needed).

## 5. Runtime topologies

**Mode 1, hybrid (daily development):** PostgreSQL and Redis in Docker; backend and frontend run directly on Windows with hot reload.

| From | To PostgreSQL | To Redis |
|---|---|---|
| Windows (backend/.env) | `localhost:5433` | `localhost:6379` |
| Inside Docker network | `postgres:5432` | `redis:6379` |

*Why different?* Inside Docker, containers find each other by **service name** on a private network. Windows reaches them through **published ports**. We publish PostgreSQL on 5433 because this machine already runs a native PostgreSQL on 5432.

**Mode 2, full stack in Docker:** `--profile app` adds `migrate` (runs `alembic upgrade head` once, then exits), `backend`, and `frontend` (nginx). Startup order is enforced with health checks: postgres healthy → migrate done → backend healthy → frontend.

## 6. Cloud-readiness principles

| Principle | How REVNEX does it |
|---|---|
| Config from environment | pydantic-settings; no hard-coded hosts or secrets |
| Stateless processes | No local files or in-memory sessions; state lives in PostgreSQL/Redis |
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
