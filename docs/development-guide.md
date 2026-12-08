# REVNEX Development Guide

This guide takes you from a fresh Windows machine to a running REVNEX. Commands are for **PowerShell**, run from the **repository root** (the folder containing `compose.yaml`) unless stated otherwise.

## 1. Install the tools

| Tool | Version | Check with | Why |
|---|---|---|---|
| Python | 3.12+ (3.13 recommended) | `py --list` | Runs the backend |
| Node.js | 20.19+ or 22.12+ (24 recommended) | `node --version` | Builds/runs the frontend |
| Git | any recent | `git --version` | Version control |
| WSL 2 | | `wsl --status` | The Linux layer Docker Desktop runs on |
| Docker Desktop | latest | `docker version` (shows **Client and Server**) | Runs PostgreSQL, Redis and containers |
| VS Code | latest | | Editor |

### Installing Docker Desktop on Windows

1. Open PowerShell **as Administrator** and run `wsl --install`, then **reboot**.
2. Install Docker Desktop from docker.com (keep "Use WSL 2 based engine" ticked).
3. Start Docker Desktop and wait for **"Engine running"** (whale icon steady in the tray).
4. Open a **new** terminal and check: `docker version` must print both a *Client* and a *Server* section. If *Server* is missing, Docker Desktop is not running yet.

> If PowerShell blocks `Activate.ps1`, run once: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

## 2. Create your local configuration (once)

```powershell
Copy-Item .env.example .env                          # Docker Compose settings
Copy-Item backend\.env.example backend\.env          # backend running on Windows
Copy-Item frontend\.env.example frontend\.env.local  # frontend running on Windows
```

These copies are **git-ignored**. Never commit them.

You need **three different database passwords** and **two different JWT secrets**. The three sections below walk through the passwords; this is where each value ends up:

| Value | Root `.env` (Docker) | `backend\.env` (Windows) |
|---|---|---|
| Owner `revnex` (migrations only) | `POSTGRES_PASSWORD` | inside `MIGRATION_DATABASE_URL` (same password) |
| API role `revnex_app` | `POSTGRES_APP_PASSWORD` | inside `DATABASE_URL` (same password) |
| Worker role `revnex_worker` | `POSTGRES_WORKER_PASSWORD` | inside `WORKER_DATABASE_URL` (same password) |
| JWT signing secret | `JWT_SECRET_KEY` | `JWT_SECRET_KEY` (a **different** value) |

### Set the owner's password (`revnex`)

1. Generate a strong password (letters and digits only, because it goes inside a URL). Do this **before** starting PostgreSQL for the first time:
   ```powershell
   -join ((48..57)+(65..90)+(97..122) | Get-Random -Count 32 | ForEach-Object {[char]$_})
   ```
2. In **`.env`** set `POSTGRES_PASSWORD=<that password>`.
3. In **`backend\.env`** put the **same** password into `MIGRATION_DATABASE_URL` (the database *owner*, used only for migrations):
   `postgresql+asyncpg://revnex:<that password>@127.0.0.1:5433/revnex`

### Set the restricted API role's password (Sprint 2.5)

The API does **not** use the owner login. It connects as `revnex_app`, a role that cannot change the schema and that PostgreSQL Row-Level Security applies to (see [database-design.md](database-design.md#3a-database-roles-least-privilege-sprint-25)).

1. Generate a **second, different** password the same way (letters and digits, at least 16 characters).
2. In **`.env`** set `POSTGRES_APP_PASSWORD=<second password>`.
3. In **`backend\.env`** set `DATABASE_URL=postgresql+asyncpg://revnex_app:<second password>@127.0.0.1:5433/revnex`
4. After `alembic upgrade head` (section 3), run `python -m app.db.provision` once. It gives `revnex_app` that password and checks it is not privileged.

> The API **refuses** to use a superuser/owner login: readiness reports `"database":"unavailable"` and the log says "Refusing database connection". If you see that, `DATABASE_URL` still points at `revnex`.

> ⚠️ PostgreSQL saves the password **the first time its data volume is created**. Changing `.env` later does **not** change it. See "password authentication failed" in Troubleshooting.

### Set the worker role's password (Sprint 4E-3b.2b)

The background worker (`python -m app.worker`) has its **own** restricted login, `revnex_worker` (migration 0014). It is required: the worker never falls back to `DATABASE_URL` and refuses to start (exit code 2) without it.

1. Generate a **third, different** password (letters and digits, at least 16 characters).
2. In **`.env`** set `POSTGRES_WORKER_PASSWORD=<third password>` (the Docker `worker` and `migrate` containers need it; without it `docker compose up -d` still starts PostgreSQL and Redis, but the `--profile app` stack stops at the `migrate` job with `WORKER_DATABASE_URL has no password`).
3. In **`backend\.env`** set `WORKER_DATABASE_URL=postgresql+asyncpg://revnex_worker:<third password>@127.0.0.1:5433/revnex` (same host, port and database as `DATABASE_URL`).
4. After `alembic upgrade head`, run `python -m app.db.provision`. It sets both passwords and checks the worker's identity.

> Role passwords are shared by every database on the same PostgreSQL server (`revnex` and `revnex_test`): provisioning one sets it for both.

### Set the JWT signing secret (Sprint 2)

The backend refuses to start without `JWT_SECRET_KEY` (at least 32 characters). Generate one and put it in **`backend\.env`**, and a *different* one in the root **`.env`** (used by the Docker backend container):
```powershell
py -c "import secrets; print(secrets.token_urlsafe(48))"
```
Never reuse these values anywhere else, and never commit them.

> ℹ️ Use **`127.0.0.1`**, not `localhost`, in `backend\.env`. On Windows, `localhost` is tried as IPv6 (`::1`) first. Docker only listens on IPv4, so each connection wastes about 2 seconds and the readiness check times out.

### Environment variables

**Root `.env` (Docker Compose, read by `compose.yaml`)**

| Variable | Default | Meaning |
|---|---|---|
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | `revnex` / *(required)* / `revnex` | Database **owner** credentials, applied when the volume is first created; used only by the `migrate` job |
| `POSTGRES_APP_PASSWORD` | *(required)* | Password of the restricted runtime role `revnex_app` used by the backend container (same value as in `backend\.env`, because both talk to the same PostgreSQL) |
| `POSTGRES_WORKER_PASSWORD` | *(required)* | Password of the worker role `revnex_worker` used by the worker container (same value as in `WORKER_DATABASE_URL` in `backend\.env`) |
| `POSTGRES_HOST_PORT` | `5433` | Port Windows uses to reach Docker PostgreSQL |
| `REDIS_HOST_PORT` | `6379` | Port Windows uses to reach Docker Redis |
| `BACKEND_HOST_PORT` / `FRONTEND_HOST_PORT` | `8000` / `3000` | Ports for the containerized app (Mode 2) |
| `ENVIRONMENT`, `LOG_LEVEL`, `CORS_ORIGINS` | | Passed to the backend container |
| `JWT_SECRET_KEY` | *(required)* | Signing secret for the backend **container** (different from `backend\.env`) |
| `EMAIL_BACKEND`, `FRONTEND_BASE_URL` | `dev_outbox` / `http://localhost:3000` | Optional; passed to the backend container |
| `INTEGRATION_ENCRYPTION_KEYS`, `HUBSPOT_CLIENT_ID`, `HUBSPOT_CLIENT_SECRET`, `HUBSPOT_WEBHOOK_TARGET_URL`, `SALESFORCE_CLIENT_ID`, `SALESFORCE_CLIENT_SECRET`, `SALESFORCE_WEBHOOK_BASE_URL` | *(empty)* | Optional CRM integration settings passed to the backend and worker containers (see [integrations.md](integrations.md)) |
| `SALESFORCE_LOGIN_URL` | `https://login.salesforce.com` | Salesforce login host, passed to the containers |

Containers do **not** read `DATABASE_URL`, `WORKER_DATABASE_URL` or `REDIS_URL` from `.env`. `infrastructure/docker-compose.yml` builds them from the values above, using the Docker hostnames `postgres:5432` and `redis:6379`. `PRIORITY_*` and other settings that are not listed above are **not** passed to the containers, so the priority worker stays off in Mode 2. The same applies to the integration settings `INTEGRATION_ENCRYPTION_ACTIVE_KEY`, `INTEGRATION_OAUTH_REDIRECT_URL`, `HUBSPOT_SCOPES` and `SALESFORCE_API_VERSION`: only a backend running on Windows (reading `backend\.env`) uses them; the containers use their defaults.

**`backend/.env`** (backend running on Windows)

| Variable | Default | Meaning |
|---|---|---|
| `ENVIRONMENT` | `development` | `development`, `test`, `staging` or `production` |
| `DEBUG` | `false` | Must be `false` in production (enforced) |
| `LOG_LEVEL` | `INFO` | `DEBUG`…`CRITICAL` |
| `LOG_FORMAT` | `json` | `json` (machines) or `console` (humans) |
| `DOCS_ENABLED` | `true` | Serve `/docs`, `/redoc`, `/openapi.json` |
| `CORS_ORIGINS` | *(empty)* | Comma-separated browser origins; `*` is rejected |
| `DATABASE_URL` | *(required)* | The API's **runtime** login: `postgresql+asyncpg://revnex_app:<app password>@127.0.0.1:5433/revnex`. A privileged role is refused |
| `MIGRATION_DATABASE_URL` | *(required for migrations)* | The database **owner**: `postgresql+asyncpg://revnex:<password>@127.0.0.1:5433/revnex`. Used only by `alembic` and `python -m app.db.provision` |
| `WORKER_DATABASE_URL` | *(required for the worker)* | The worker's own login: `postgresql+asyncpg://revnex_worker:<worker password>@127.0.0.1:5433/revnex`. Same host, port and database as `DATABASE_URL`; the API never reads it |
| `PRIORITY_WORKER_ENABLED` | `false` | Runs the priority worker inside `python -m app.worker`. Enable only after the rollout checklist in [priority-worker.md](priority-worker.md); the other `PRIORITY_*` settings are documented there |
| `DATABASE_POOL_SIZE` / `DATABASE_MAX_OVERFLOW` | `5` / `10` | Connection pool sizing |
| `DATABASE_CONNECT_TIMEOUT_SECONDS` | `5` | Give up connecting after this long |
| `DATABASE_ECHO` | `false` | Log all SQL (never in production; enforced) |
| `REDIS_URL` | *(empty)* | `redis://127.0.0.1:6379/0`. When set, the API connects and readiness requires Redis |
| `REDIS_CONNECT_TIMEOUT_SECONDS` | `2` | Give up connecting to Redis after this long |
| `READINESS_TIMEOUT_SECONDS` | `3` | Max wait for each readiness check |
| `JWT_SECRET_KEY` | *(required)* | ≥32 random characters; signs access tokens. The `.env.example` placeholder is refused outside development |
| `JWT_ALGORITHM` | `HS256` | `HS256`, `HS384` or `HS512` |
| `ACCESS_TOKEN_TTL_MINUTES` | `15` | Access-token lifetime (1–60) |
| `REFRESH_TOKEN_TTL_DAYS` / `SESSION_MAX_AGE_DAYS` | `14` / `30` | Refresh-token lifetime / absolute session limit |
| `AUTH_COOKIE_SECURE` | `true` | `false` only for local `http://`; enforced `true` outside development/test |
| `AUTH_COOKIE_SAMESITE` | `strict` | `strict` or `lax` |
| `PASSWORD_HASH_TIME_COST` / `_MEMORY_KIB` / `_PARALLELISM` | `3` / `65536` / `4` | Argon2id cost; values below the OWASP minimum only allowed when `ENVIRONMENT=test` |
| `PASSWORD_RESET_TTL_MINUTES` | `30` | Reset-link lifetime |
| `EMAIL_BACKEND` | `disabled` | `disabled` (nothing is sent; the API says so) or `dev_outbox` (development/test only) |
| `FRONTEND_BASE_URL` | `http://localhost:5173` | Where links in emails point |
| `AUTH_RATE_LIMIT_ATTEMPTS` / `_WINDOW_SECONDS` | `10` / `300` | Attempts per window for login, register and password reset |
| `LOGIN_FAILURE_LIMIT` / `LOGIN_FAILURE_WINDOW_SECONDS` | `5` / `900` | Failed sign-ins per email before it is temporarily blocked (`429 login_throttled`) |
| `INTEGRATION_*`, `HUBSPOT_*`, `SALESFORCE_*`, `WORKER_CONCURRENCY`, `SYNC_*` | *(optional)* | CRM integrations and the sync worker: see `backend/.env.example` and [integrations.md](integrations.md) |
| `AUTH_CLEANUP_RETENTION_DAYS` / `AUTH_CLEANUP_BATCH_SIZE` | `7` / `1000` | Session/token cleanup: keep ended sessions this long; rows deleted per batch |

**`frontend/.env.local`**

| Variable | Example | Meaning |
|---|---|---|
| `VITE_API_BASE_URL` | `http://localhost:8000` | API origin. Empty = same origin (Docker/nginx). **Public**: never put secrets here |

## 3. Mode 1: databases in Docker, app on Windows (daily development)

**Start PostgreSQL + Redis** (repository root):
```powershell
docker compose up -d --wait        # --wait returns once both are healthy
docker compose ps                  # STATUS should say "(healthy)" for postgres and redis
```

**Backend** (terminal 1, from the repository root):
```powershell
cd backend
py -3.13 -m venv .venv                   # first time only
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt      # first time / after dependency changes
alembic upgrade head                     # apply database migrations as the owner (safe to repeat)
python -m app.db.provision               # give revnex_app and revnex_worker their passwords (safe to repeat)
alembic current                          # should print: 0014 (head)
uvicorn app.main:create_app --factory --reload
```
Open http://localhost:8000/docs. `GET /api/v1/health/ready` should return `200` with `"database":"ok","redis":"ok"`.

> `--reload` restarts on **code** changes only. After editing `backend\.env`, stop the server (Ctrl+C) and start it again.

**Frontend** (terminal 2, from the repository root):
```powershell
cd frontend
npm ci                                   # first time / after dependency changes
npm run dev
```
Open **http://localhost:5173** (use `localhost`, not `127.0.0.1`, so the page and the API at `localhost:8000` are the same *site* and the `SameSite=Strict` refresh cookie is sent). Click **Create an account**: you become the Owner of a new organization and land on the dashboard.

**Trying the password reset locally:** with `EMAIL_BACKEND=dev_outbox`, request a reset on the "Forgot password" page, then open **http://localhost:5173/dev/outbox** and click the link. No real email is sent.

**Background worker** (terminal 3, from the repository root): runs CRM syncs, webhook processing and the daily engagement refresh. It needs `REDIS_URL` and `WORKER_DATABASE_URL`.
```powershell
cd backend
.\.venv\Scripts\Activate.ps1
python -m app.worker
```
Stored priorities and next actions also need `PRIORITY_WORKER_ENABLED=true`, only after the rollout checklist in [priority-worker.md](priority-worker.md#4-safe-rollout). Until then they show as not computed yet.

**Integrations** (optional; see [integrations.md](integrations.md)): in `backend/` with the virtual environment active, create an encryption key and put it in `INTEGRATION_ENCRYPTION_KEYS` (`backend\.env`, and root `.env` for Mode 2):
```powershell
python -m app.modules.integrations.keys   # prints "v1:<key>"
```
Without HubSpot/Salesforce app credentials the Data & Integrations page honestly shows **Setup required**.

**Testing integrations locally.** Everything runs against mocked CRMs: `tests/fake_crm.py` imitates the HubSpot and Salesforce APIs (OAuth, PKCE, paging, rate limits, errors) and builds synthetic Salesforce Outbound Messages (`salesforce_outbound_message`). Run `pytest tests/test_integrations_unit.py` (no database) and `pytest tests/integration/test_integrations.py` (needs the test database and Redis, section 6). Webhooks need a **public HTTPS** URL, so a real HubSpot webhook or Salesforce Outbound Message cannot reach `localhost`; use a tunnel and set `HUBSPOT_WEBHOOK_TARGET_URL` / `SALESFORCE_WEBHOOK_BASE_URL` to the tunnel URL (see [integrations.md](integrations.md) sections 5, 6a and 9).

**Session cleanup** (run in `backend/` with the virtual environment active; expired sessions and tokens; schedule it hourly, see [architecture.md](architecture.md#sessions-devices-and-cleanup-sprint-25)):
```powershell
python -m app.modules.identity.cleanup   # prints how many rows were deleted; safe to repeat
```

**Trying multiple organizations / roles:** register a second account in a private window, then in the first account go to *Settings → Members & roles* and invite the second email. The second user accepts under *Settings → Organizations* and can then switch organizations in the top bar.

## 4. Mode 2: everything in Docker

From the repository root, with the root `.env` configured (section 2):

```powershell
docker compose --profile app up -d --build --wait
```

- Frontend: http://localhost:3000 (nginx serves the app and forwards `/api` to the backend). Use `localhost`, not `127.0.0.1`: session refresh accepts only the origins in `CORS_ORIGINS`.
- API docs: http://localhost:8000/docs
- The `migrate` container runs `alembic upgrade head` **as the owner**, then `python -m app.db.provision`, and **exits with code 0**. That is expected. Only `migrate` receives the owner login; the `backend` container gets only `revnex_app`, and the `worker` container connects as `revnex_worker`.

If your Windows backend from Mode 1 is still running on port 8000, stop it first, or publish the container on another port: `$env:BACKEND_HOST_PORT="8002"; docker compose --profile app up -d --build --wait`.

## 5. Everyday Docker commands

```powershell
docker compose ps                                     # status of PostgreSQL + Redis
docker compose --profile app ps -a                    # include migrate/backend/worker/frontend
docker compose logs -f postgres                       # follow logs (Ctrl+C to stop following)
docker compose exec redis redis-cli ping              # → PONG
docker compose exec postgres pg_isready -U revnex -d revnex
docker compose stop                                   # stop containers, keep all data
docker compose --profile app down                     # remove containers + network, KEEP volumes (data)
```

> ⛔ **Never** add `-v` (`docker compose down -v`) unless you really mean to **permanently erase** the database and Redis data. `-v` deletes the volumes.

> `docker compose -f infrastructure/docker-compose.yml …` alone will **not** find the root `.env`. Always run plain `docker compose …` from the repository root (or add `--env-file .env`).

## 6. Testing and code quality

**Backend** (`backend/`, venv active):
```powershell
ruff check .            # lint
ruff format --check .   # formatting (use `ruff format .` to fix)
mypy                    # strict type checking
pytest                  # everything; integration tests skip unless the URLs below are set
pytest -m integration   # only the real-PostgreSQL/Redis tests
```

Many tests (auth, organizations, RBAC, **tenant isolation**, CRM, integrations, revenue, signals, priorities, worker security) are integration tests: they run the real API against a real PostgreSQL. They use a **separate test database** so your development data is never touched.

**One-time setup** (Docker PostgreSQL running; this only *creates* a new database):
```powershell
"CREATE DATABASE revnex_test OWNER revnex;" | docker compose exec -T postgres psql -U revnex -d revnex
```

**Run them** (three logins, as in the running system: the owner sets up and inspects, the API runs as `revnex_app` and the worker as `revnex_worker`, both under Row-Level Security):
```powershell
$env:REVNEX_TEST_DATABASE_URL     = "postgresql+asyncpg://revnex:<password>@127.0.0.1:5433/revnex_test"
$env:REVNEX_TEST_APP_DATABASE_URL = "postgresql+asyncpg://revnex_app:<app password>@127.0.0.1:5433/revnex_test"
$env:REVNEX_TEST_WORKER_DATABASE_URL = "postgresql+asyncpg://revnex_worker:<worker password>@127.0.0.1:5433/revnex_test"
$env:REVNEX_TEST_REDIS_URL        = "redis://127.0.0.1:6379/15"    # Redis DB 15 keeps test keys apart
pytest -rs                                                       # -rs lists any skipped test and why
```

> 🛡️ The fixtures **refuse to run** unless the database name ends in `_test`, because they delete all rows between tests. They migrate it with Alembic automatically. The `revnex_app` and `revnex_worker` passwords must already be provisioned (`python -m app.db.provision` with `DATABASE_URL`/`MIGRATION_DATABASE_URL` pointing at any database of the same server); the tests never change roles or passwords.

**Frontend** (`frontend/`):
```powershell
npm run lint        # ESLint (type-aware, React hooks rules)
npm run typecheck   # TypeScript strict
npm test            # Vitest + Testing Library
npm run build       # production build into dist/
```

CI (`.github/workflows/ci.yml`) is configured to run all of the above plus migrations against a real PostgreSQL 17 and a full Docker Compose smoke test on every pull request and every push to `main`.

## 7. Creating a database migration

See [database-design.md](database-design.md#6-migrations). Short version (in `backend/`, virtual environment active):
```powershell
alembic revision --autogenerate -m "add companies"   # then READ the generated file
alembic upgrade head
```

## 8. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Backend exits: `jwt_secret_key Field required` / `at least 32 characters` | `JWT_SECRET_KEY` missing or short in `backend\.env` | Generate one (section 2) and restart the backend |
| `docker compose up`: `JWT_SECRET_KEY … not set` | Root `.env` lacks `JWT_SECRET_KEY` | Add it to the root `.env` (see `.env.example`) |
| After sign-in, a page reload signs you out | Browser opened `127.0.0.1:5173` while the API is `localhost:8000` (different sites, so the `SameSite=Strict` cookie is not sent), or `AUTH_COOKIE_SECURE=true` on plain http | Open `http://localhost:5173`; keep `AUTH_COOKIE_SECURE=false` locally |
| `429 Too many attempts` while testing login | Rate limit (10 attempts / 5 min per IP and email) | Wait for `Retry-After` seconds, or raise `AUTH_RATE_LIMIT_ATTEMPTS` locally |
| "Email delivery is not configured" on Forgot password | `EMAIL_BACKEND=disabled` | Expected without an email provider. Locally use `EMAIL_BACKEND=dev_outbox` and open `/dev/outbox` |
| `403 membership_inactive` | Your membership is suspended or the invitation is not accepted | Accept the invitation (Settings → Organizations) or ask an admin to reactivate you |
| Integration tests abort: "test database name … must end with '_test'" | `REVNEX_TEST_DATABASE_URL` points at a real database | Point it at `…/revnex_test` |
| Integration tests abort: `REVNEX_TEST_APP_DATABASE_URL is not set` | Sprint 2.5 tests the API as the restricted role | Set it (section 6) |
| Readiness `"database":"unavailable"`, log: "Refusing database connection … superuser" | `DATABASE_URL` uses the owner (`revnex`) | Use `revnex_app` in `DATABASE_URL`, the owner in `MIGRATION_DATABASE_URL` (section 2) |
| `password authentication failed for user "revnex_app"` | Role not provisioned yet, or the password differs from `DATABASE_URL` | `alembic upgrade head`, then `python -m app.db.provision` |
| `alembic`: `MIGRATION_DATABASE_URL is not set` | Migrations run as the owner, not the API role | Add `MIGRATION_DATABASE_URL` to `backend\.env` |
| API: `permission denied for table …` | A new table's migration forgot `GRANT … TO revnex_app` | Add the grant in the migration (database-design.md, "How to add a table") |
| `429 login_throttled` | 5 failed sign-ins for that email in 15 minutes | Wait for `Retry-After`, or reset the password (clears it) |
| Integrations page: **Setup required** | No OAuth app credentials or no `INTEGRATION_ENCRYPTION_KEYS` | See [integrations.md](integrations.md) sections 5–7 |
| Sync stays **Queued** | The worker is not running | `python -m app.worker` |
| Priorities or next actions show "Not computed yet" | The priority worker is off (the default) | Follow [priority-worker.md](priority-worker.md#4-safe-rollout) |
| Worker exits with code 2: `WORKER_DATABASE_URL is not set` / `must connect as 'revnex_worker'` | Worker login missing or wrong in `backend\.env` | Set `WORKER_DATABASE_URL` (section 2); it must use `revnex_worker` and the same host, port and database as `DATABASE_URL` |
| Worker exits with code 2: `password authentication failed for user "revnex_worker"` or `run 'alembic upgrade head'` | Migration 0014 not applied, or worker password not provisioned | `alembic upgrade head`, then `python -m app.db.provision` |
| Vitest: every file fails with "failed to find the current suite" (in `src/test/setup.ts`) | The terminal's current folder starts with a lowercase drive letter (`c:\…`), so Node loads two copies of Vitest | `cd C:\Users\…\REVNEX\frontend` (uppercase `C:`) and run `npm test` again |
| Vitest: "Failed to start forks worker" | Not enough free memory (for example with Docker and several apps open) | Close other apps, or run `npx vitest run --maxWorkers=2` |
| `alembic check` reports new operations | A model changed without a migration | `alembic revision --autogenerate -m "…"`, review, commit |
| `docker` is not recognized | Docker Desktop not installed, or terminal opened before install | Install it (section 1), start it, open a **new** terminal |
| `docker version` shows no *Server* / "cannot connect to the Docker daemon" | Docker Desktop is not running | Start Docker Desktop, wait for "Engine running" |
| `required variable POSTGRES_PASSWORD is missing a value` | Root `.env` missing, or you used `-f infrastructure/docker-compose.yml` (which ignores the root `.env`) | Create `.env` (section 2) and run plain `docker compose …` from the repository root |
| `/health/ready` slow (~2 s) then 503, but `alembic` works | `localhost` in `backend\.env` (IPv6 delay) | Use `127.0.0.1` in `DATABASE_URL` and `REDIS_URL`, then restart the backend |
| Readiness still wrong after editing `backend\.env` | The running server read the old file | Ctrl+C and start `uvicorn` again (`--reload` ignores `.env` changes) |
| Port 5432 "already in use" | A PostgreSQL installed on Windows uses 5432 | Expected: REVNEX uses **5433** for Docker PostgreSQL |
| `Bind for 127.0.0.1:8000 failed: port is already allocated` | Your Windows backend is running on 8000 | Stop it, or set `$env:BACKEND_HOST_PORT="8002"` for Mode 2 |
| `Bind for 127.0.0.1:6379 failed` | Another Redis already running | Set `REDIS_HOST_PORT=6380` in `.env` and update `REDIS_URL` in `backend\.env` |
| `password authentication failed for user "revnex"` | The volume was created with a different password than `.env` now has | Put the **original** password back in `.env` and `backend\.env`. Only if the data is disposable: `docker compose down -v` (**erases all data**) and start again |
| Container stuck "starting"/"unhealthy" | Startup error | `docker compose logs postgres` (or `redis`, `backend`) |
| `migrate` exited with code 1 | Migration error or DB unreachable | `docker compose logs migrate` |
| Backend exits: `database_url Field required` | `backend\.env` missing | `Copy-Item backend\.env.example backend\.env` |
| `DATABASE_URL must use the async driver` | URL starts with `postgresql://` | Change it to `postgresql+asyncpg://` |
| Readiness shows `"redis": "unavailable"` | Redis container not running, or wrong `REDIS_URL` | `docker compose ps`; or clear `REDIS_URL` in `backend\.env` to run without Redis |
| Frontend badge says "API offline" | The last check ran while nothing answered on the API URL (backend not started yet, restarting, or wrong `VITE_API_BASE_URL`) | Check `curl.exe http://127.0.0.1:8000/api/v1/health` first. If it answers, click **Refresh** in System Status or switch back to the tab (it re-checks on focus, and every 30 s). Otherwise start the backend; check `frontend\.env.local`; restart `npm run dev` after env changes |
| `http://127.0.0.1:5173` refuses to connect | Vite listens on `localhost` (IPv6 `::1` on Windows) only | Open **http://localhost:5173** (also required for the sign-in cookie, see above) |
| Browser console shows a CORS error | Frontend origin not in `CORS_ORIGINS` | Add it to `backend\.env` and restart the backend |
| `Activate.ps1 cannot be loaded` | PowerShell execution policy | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| VS Code says packages are "not installed" | VS Code is using the wrong Python | Ctrl+Shift+P → "Python: Select Interpreter" → `backend\.venv` |
