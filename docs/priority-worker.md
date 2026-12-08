# Priority worker (Sprint 4E-3b.2c)

The priority worker keeps the **stored** priority-v1 results (`company_priorities`,
`opportunity_priorities`) up to date in the background. It runs inside the existing
background worker process (`python -m app.worker`) as one extra task. **It is off by
default** (`PRIORITY_WORKER_ENABLED=false`).

> Since Sprint 4E-3b.3 every source-data write marks the affected rows dirty in the
> same transaction, and the company / opportunity list endpoints show the stored
> result (`priority` per item, `sort=priority`) with its `freshness`. Only `current`
> is up to date; `dirty` / `expired` show the last values; `pending`, `missing` and
> `outdated_model` show none. Without the worker running, nothing becomes current.
> The stored suggested actions are listed by `GET /intelligence/actions` (Sprint 5.2,
> read-only; see [api-documentation.md](api-documentation.md) section 5f).

## 1. What it does

Every `PRIORITY_POLL_SECONDS` (default 10 s) the worker runs one **cycle**, within a
time budget of 3 × the poll interval:

| Step | Discovery kind | Action |
|---|---|---|
| 1 | `fanout` | A currency's amount thresholds changed: mark every company with an open opportunity in that currency, and every open orphan in it, dirty. Then record the request's generation as processed. |
| 2 | `company_missing`, `orphan_missing` (every 300 s) | Create the missing rows as *pending* (short committed transactions). |
| 3 | `company_due` | Recompute dirty, pending, expired and outdated-model companies, in batches per organization (`PRIORITY_BATCH_SIZE`, default 25). |
| 4 | `orphan_due` | The same for opportunities without a company (4 × the batch size); obsolete orphan rows (closed, deleted, moved into a company) are deleted. |

- **Discovery** is the narrow `SECURITY DEFINER` function `revnex_priority_due_work`
  (migration 0014). It returns identifiers only.
- **Every read and write** then happens in a session for **one organization**, under
  Row-Level Security, as the worker's own role `revnex_worker`.
- **Fairness:** steps 3 and 4 keep an in-memory cursor. Each cycle continues after the
  last company the previous cycle handled and wraps around once, so a large backlog
  in one organization never starves the others, and a permanently busy company never
  blocks the rest.
- **Nothing is persisted outside PostgreSQL.** Rows stay due until a successful
  write, so a crash or restart loses no work; the next cycle simply finds it again.

Code: `app/modules/intelligence/loop.py` (cycle, discovery, safety check),
`app/modules/intelligence/refresh.py` (batch processors, fan-out),
`app/modules/intelligence/store.py` (locks, compare-and-swap writes, back-off).

## 2. Guarantees

- **A stale result never becomes current.**
  - Each batch first reads the last committed revision of every row, under the
    company's advisory lock, and only then loads the facts.
  - Every write is a compare-and-swap on that revision.
  - If any change is committed in between, the write is rejected and the row stays
    dirty.
  - The worker never marks rows itself.
- **The worker yields to the application.**
  - Every priority transaction sets `lock_timeout = PRIORITY_LOCK_TIMEOUT_MS`
    (default 500 ms), which must be **strictly below** the smallest `deadlock_timeout`
    that applies to the API's or the worker's transactions.
  - The main protection is the shared lock order below, which prevents such cycles.
    The timeout is a second layer: in a lock cycle with a user's transaction the
    worker almost always gives up first.
  - One narrow case remains. PostgreSQL's deadlock check runs in the backend that has
    waited `deadlock_timeout`. If the worker joins a user's lock wait late (between
    `deadlock_timeout − lock_timeout` and `deadlock_timeout` after the user started
    waiting), the user's check can fire first, and the user's transaction is aborted.
    A lower `PRIORITY_LOCK_TIMEOUT_MS` makes this window smaller.
- **Lock order** is always:
  1. advisory locks (try-locks that never wait);
  2. `company_priorities` rows;
  3. `opportunity_priorities` rows;

  each in ascending order. Rows are locked only for the short write phase, never
  while facts are loaded or priorities computed.
- **Failures stay small:**
  - An evaluation error affects one entity.
  - A database error rolls back its batch, which is then retried one entity at a
    time, each with freshly read revisions and facts.
  - Lock timeouts, deadlocks and serialization failures mean "busy, try next cycle",
    with no back-off.
  - Other failures are backed off: 60 s, doubling, at most 1 hour. Back-off never
    touches the revisions, and a newer change always cancels it.
- **Fan-out is generation-safe.**
  - The request's generation is read *before* the affected rows are marked.
  - A request that arrives during processing gets a newer generation and is
    processed again; none is lost.
  - A failed fan-out is backed off only if no newer request arrived.
- **Logs** contain identifiers, error codes, exception types and SQLSTATEs only:
  never names, summaries, SQL parameters or exception messages.

## 3. Settings (`backend/.env`, all optional)

| Variable | Default | Meaning |
|---|---|---|
| `PRIORITY_WORKER_ENABLED` | `false` | Runs the priority task in the worker. |
| `PRIORITY_POLL_SECONDS` | `10` | Pause between cycles (1–300). The cycle budget is 3× this. |
| `PRIORITY_BATCH_SIZE` | `25` | Companies per transaction (1–200); orphans: 4× this. |
| `PRIORITY_DISCOVERY_PAGE_SIZE` | `200` | Identifiers per discovery call (1–1000). |
| `PRIORITY_LOCK_TIMEOUT_MS` | `500` | Must be strictly below the effective `deadlock_timeout` (PostgreSQL default: 1 s). |
| `PRIORITY_STATEMENT_TIMEOUT_SECONDS` | `30` | Upper bound for any single statement of the priority task. |

## 4. Safe rollout

Do these in order. Each step must succeed before the next.

1. **PostgreSQL 16 or later.** The worker role's membership options need it.
2. **Back up the database**, then apply the migrations:
   `alembic upgrade head` (needs migration **0014**).
3. **Provision the worker's login:**
   - set `WORKER_DATABASE_URL` (user `revnex_worker`) in `backend\.env`;
   - set `POSTGRES_WORKER_PASSWORD` in the root `.env` for Docker;
   - then run `python -m app.db.provision`. Both "OK" lines must appear.
4. **Start the worker with the priority worker still disabled**
   (`python -m app.worker`). Check the log for `Worker database identity verified`
   and `Priority worker disabled`.
5. **Check `deadlock_timeout`.**
   - The worker checks it itself, but it is worth knowing: run `SHOW deadlock_timeout;`
     and check for per-database or per-role overrides (`ALTER DATABASE / ROLE …
     SET deadlock_timeout`).
   - `PRIORITY_LOCK_TIMEOUT_MS` must be below the smallest of them.
6. **Enable:** `PRIORITY_WORKER_ENABLED=true`, then restart the worker. The log must
   show `Priority worker enabled` with the verified `lock_timeout_ms` and
   `deadlock_timeout_ms`. If it shows `Priority worker refused to start`, the worker
   exits with code 2; fix the settings and restart.
7. **Watch the first cycles:**
   - `Priority cycle` log lines report counts (`company_written`, `company_busy`,
     `company_failed`, `pending_created`, `fanout_completed`, …);
   - after the backlog, most cycles log nothing;
   - many `*_failed` entries call for looking at `last_error_code` on the rows.
8. **Rollback** is simply `PRIORITY_WORKER_ENABLED=false` and a restart. Stored rows
   are derived data: nothing has to be undone. The lists, the Command Center and
   `GET /intelligence/actions` keep showing the last results with their freshness
   (they become dirty or expired until the worker runs again).

## 5. Operations and troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| Worker exits with code 2: `Priority worker refused to start: … must be strictly below …` | `PRIORITY_LOCK_TIMEOUT_MS` ≥ an effective `deadlock_timeout` | Lower `PRIORITY_LOCK_TIMEOUT_MS`, or raise `deadlock_timeout` (superuser) |
| `… deadlock_timeout could not be verified` | The worker could not read `pg_settings` / `pg_db_role_setting` | Check the connection and the role; the worker never runs the task unverified |
| `Priority cycle skipped: …` | The check failed at the start of a cycle (a setting changed at runtime) | As above; the cycle is skipped, not run unsafely |
| Many `company_busy` | User writes or CRM syncs hold the same companies | Normal under load; they are retried next cycle without back-off |
| Rows with `failed_attempts > 0` | Repeated evaluation or database errors | Read `last_error_code`; retries continue at most hourly |
| Backlog after midnight UTC | Every result with a close date expires at UTC midnight | Expected; it drains over a few cycles |

**Several worker instances** are safe:
- companies are divided by the advisory try-locks;
- an orphan may occasionally be computed twice, which is harmless;
- fan-out marks are idempotent.

**Shutdown** (Ctrl+C / SIGTERM):
- the task stops between batches;
- a batch in progress finishes (bounded by the statement timeout) or is rolled back
  when the grace period (`WORKER_SHUTDOWN_GRACE_SECONDS`) ends;
- nothing partial remains.
