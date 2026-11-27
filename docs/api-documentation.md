# REVNEX API Documentation

The API is the *messenger* between the REVNEX frontend (and, later, integrations) and the backend. You send a request to a URL, and it replies with JSON.

## Interactive docs

When the backend is running (and `DOCS_ENABLED=true`):

- **Swagger UI**: http://localhost:8000/docs (click "Try it out" to call endpoints)
- **ReDoc**: http://localhost:8000/redoc
- **OpenAPI schema**: http://localhost:8000/openapi.json (machine-readable contract)

Set `DOCS_ENABLED=false` to hide all three in production.

## Versioning

Business endpoints live under **`/api/v1`**. If we ever need breaking changes, they will go under `/api/v2` while v1 keeps working.

## Endpoints (Sprint 1)

### `GET /`: service information

```json
{
  "name": "REVNEX",
  "description": "AI-Powered GTM Revenue Intelligence Platform",
  "version": "0.1.0",
  "environment": "development",
  "docs_url": "/docs",
  "health_url": "/api/v1/health"
}
```

### `GET /api/v1/health`: liveness

"Is the API process running?" It never touches the database.

`200 OK`
```json
{ "status": "ok", "service": "REVNEX", "version": "0.1.0", "timestamp": "2026-11-26T08:36:05.397915Z" }
```

### `GET /api/v1/health/ready`: readiness

"Can the API do real work?" It checks every dependency **at the same time**, each with a timeout (`READINESS_TIMEOUT_SECONDS`, default 3s):

| Check | How | When included |
|---|---|---|
| `database` | `SELECT 1` on PostgreSQL | Always |
| `redis` | `PING` (expects `PONG`) | Only when `REDIS_URL` is set |

`200 OK` when every check passes:
```json
{ "status": "ready", "checks": { "database": "ok", "redis": "ok" }, "timestamp": "…" }
```

`503 Service Unavailable` when any check fails:
```json
{ "status": "not_ready", "checks": { "database": "ok", "redis": "unavailable" }, "timestamp": "…" }
```

The response never includes hostnames, ports, usernames or driver error messages. The server log records only the error *type* (e.g. `TimeoutError`).

## Error format

Every error uses the same envelope, so clients only need one parser:

```json
{
  "error": {
    "code": "not_found",
    "message": "Not Found",
    "request_id": "72ecd4ecc9ee4a0da06bde455944d457"
  }
}
```

| HTTP | `code` | When |
|---|---|---|
| 400 | `bad_request` | Generic invalid request (`AppError`) |
| 404 | `not_found` | Unknown route or missing resource |
| 405 | `method_not_allowed` | Wrong HTTP method |
| 422 | `validation_error` | Input failed validation; `details` lists each field problem |
| 500 | `internal_error` | Unexpected crash. Generic message only; the full stack trace goes to server logs |
| 503 | `service_unavailable` | A dependency is down |

`details` is omitted when empty.

## Request IDs

Every response carries an **`X-Request-ID`** header (also in error bodies). Quote it when reporting a problem; it appears on every related log line. You can send your own `X-Request-ID` (letters, digits, `.`, `_`, `-`, max 64 chars); anything else is replaced with a generated ID.

## CORS

Browsers may only call the API from origins listed in `CORS_ORIGINS` (comma-separated). Wildcard `*` is rejected at startup, because the API allows credentialed requests.

## Authentication

**Not implemented yet (Sprint 2).** Every Sprint 1 endpoint is public and returns no business data.
