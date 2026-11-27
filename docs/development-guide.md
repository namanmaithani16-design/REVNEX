# REVNEX Development Guide

This guide takes you from a fresh Windows machine to a running REVNEX. Commands are for **PowerShell**, run from the **repository root** (the folder containing `compose.yaml`) unless stated otherwise.

## 1. Install the tools

| Tool | Version | Check with | Why |
|---|---|---|---|
| Python | 3.12+ (3.13 recommended) | `py --list` | Runs the backend |
| Node.js | 20.19+ (24 recommended) | `node --version` | Builds/runs the frontend |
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

### Set the PostgreSQL development password

1. Generate a strong password (letters and digits only, because it goes inside a URL):
   ```powershell
   -join ((48..57)+(65..90)+(97..122) | Get-Random -Count 32 | ForEach-Object {[char]$_})
   ```
2. In **`.env`** set `POSTGRES_PASSWORD=<that password>`.
3. In **`backend\.env`** put the **same** password into `DATABASE_URL`:
   `postgresql+asyncpg://revnex:<that password>@127.0.0.1:5433/revnex`

> ⚠️ PostgreSQL saves the password **the first time its data volume is created**. Changing `.env` later does **not** change it. See "password authentication failed" in Troubleshooting.

> ℹ️ Use **`127.0.0.1`**, not `localhost`, in `backend\.env`. On Windows, `localhost` is tried as IPv6 (`::1`) first. Docker only listens on IPv4, so each connection wastes about 2 seconds and the readiness check times out.

### Environment variables

**Root `.env` (Docker Compose, read by `compose.yaml`)**

| Variable | Default | Meaning |
|---|---|---|
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | `revnex` / *(required)* / `revnex` | Database credentials, applied when the volume is first created |
| `POSTGRES_HOST_PORT` | `5433` | Port Windows uses to reach Docker PostgreSQL |
| `REDIS_HOST_PORT` | `6379` | Port Windows uses to reach Docker Redis |
| `BACKEND_HOST_PORT` / `FRONTEND_HOST_PORT` | `8000` / `3000` | Ports for the containerized app (Mode 2) |
| `ENVIRONMENT`, `LOG_LEVEL`, `CORS_ORIGINS` | | Passed to the backend container |

Containers do **not** read `DATABASE_URL`/`REDIS_URL` from `.env`. `infrastructure/docker-compose.yml` builds them from the values above, using the Docker hostnames `postgres:5432` and `redis:6379`.

**`backend/.env`** (backend running on Windows)

| Variable | Default | Meaning |
|---|---|---|
| `ENVIRONMENT` | `development` | `development`, `test`, `staging` or `production` |
| `DEBUG` | `false` | Must be `false` in production (enforced) |
| `LOG_LEVEL` | `INFO` | `DEBUG`…`CRITICAL` |
| `LOG_FORMAT` | `json` | `json` (machines) or `console` (humans) |
| `DOCS_ENABLED` | `true` | Serve `/docs`, `/redoc`, `/openapi.json` |
| `CORS_ORIGINS` | *(empty)* | Comma-separated browser origins; `*` is rejected |
| `DATABASE_URL` | *(required)* | `postgresql+asyncpg://revnex:<password>@127.0.0.1:5433/revnex` |
| `DATABASE_POOL_SIZE` / `DATABASE_MAX_OVERFLOW` | `5` / `10` | Connection pool sizing |
| `DATABASE_CONNECT_TIMEOUT_SECONDS` | `5` | Give up connecting after this long |
| `DATABASE_ECHO` | `false` | Log all SQL (never in production; enforced) |
| `REDIS_URL` | *(empty)* | `redis://127.0.0.1:6379/0`. When set, the API connects and readiness requires Redis |
| `REDIS_CONNECT_TIMEOUT_SECONDS` | `2` | Give up connecting to Redis after this long |
| `READINESS_TIMEOUT_SECONDS` | `3` | Max wait for each readiness check |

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

**Backend** (terminal 1):
```powershell
cd backend
py -3.13 -m venv .venv                   # first time only
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt      # first time / after dependency changes
alembic upgrade head                     # apply database migrations (safe to repeat)
alembic current                          # should print: 0001 (head)
uvicorn app.main:create_app --factory --reload
```
Open http://localhost:8000/docs. `GET /api/v1/health/ready` should return `200` with `"database":"ok","redis":"ok"`.

> `--reload` restarts on **code** changes only. After editing `backend\.env`, stop the server (Ctrl+C) and start it again.

**Frontend** (terminal 2):
```powershell
cd frontend
npm ci                                   # first time / after dependency changes
npm run dev
```
Open http://localhost:5173. The top-right badge should say **API online**.

## 4. Mode 2: everything in Docker

```powershell
docker compose --profile app up -d --build --wait
```

- Frontend: http://localhost:3000 (nginx serves the app and forwards `/api` to the backend)
- API docs: http://localhost:8000/docs
- The `migrate` container runs `alembic upgrade head` once and **exits with code 0**. That is expected.

If your Windows backend from Mode 1 is still running on port 8000, stop it first, or publish the container on another port: `$env:BACKEND_HOST_PORT="8002"; docker compose --profile app up -d --build --wait`.

## 5. Everyday Docker commands

```powershell
docker compose ps                                     # status of PostgreSQL + Redis
docker compose --profile app ps -a                    # include migrate/backend/frontend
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
ruff format .           # auto-format
mypy                    # strict type checking
pytest                  # unit tests (no database or Redis needed)
pytest -m integration   # real PostgreSQL + Redis tests (skipped unless the URLs below are set)
```

Integration example (with Docker PostgreSQL and Redis running):
```powershell
$env:REVNEX_TEST_DATABASE_URL = "postgresql+asyncpg://revnex:<password>@127.0.0.1:5433/revnex"
$env:REVNEX_TEST_REDIS_URL = "redis://127.0.0.1:6379/15"    # DB 15 keeps test keys apart
pytest -m integration -rs                                  # -rs prints any skipped test and why
```

**Frontend** (`frontend/`):
```powershell
npm run lint        # ESLint (type-aware, React hooks rules)
npm run typecheck   # TypeScript strict
npm test            # Vitest + Testing Library
npm run build       # production build into dist/
```

CI (`.github/workflows/ci.yml`) runs all of the above plus migrations against a real PostgreSQL 17 and a full Docker Compose smoke test on every push and pull request.

## 7. Creating a database migration

See [database-design.md](database-design.md#4-migrations). Short version:
```powershell
alembic revision --autogenerate -m "add companies"   # then READ the generated file
alembic upgrade head
```

## 8. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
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
| Frontend badge says "API offline" | Backend not running or wrong `VITE_API_BASE_URL` | Start backend; check `frontend\.env.local`; restart `npm run dev` after env changes |
| Browser console shows a CORS error | Frontend origin not in `CORS_ORIGINS` | Add it to `backend\.env` and restart the backend |
| `Activate.ps1 cannot be loaded` | PowerShell execution policy | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| VS Code says packages are "not installed" | VS Code is using the wrong Python | Ctrl+Shift+P → "Python: Select Interpreter" → `backend\.venv` |
