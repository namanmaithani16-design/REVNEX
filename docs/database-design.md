# REVNEX Database Design

## 1. What exists

The schema is built by 14 Alembic migrations, `0001` to `0014` (current head: `0014`), in `backend/alembic/versions/`:

| Migration | File |
|---|---|
| `0001` | `20261126_0001_initial_baseline.py` |
| `0002` | `20261127_0002_identity_organizations_crm_audit.py` |
| `0003` | `20261128_0003_least_privilege_role_and_rls.py` |
| `0004` | `20261128_0004_integrations.py` |
| `0005` | `20261128_0005_org_scoped_integration_keys.py` |
| `0006` | `20261128_0006_salesforce_outbound_endpoint.py` |
| `0007` | `20261128_0007_opportunities_and_company_owner.py` |
| `0008` | `20261128_0008_opportunity_mappings_and_pipeline.py` |
| `0009` | `20261128_0009_activities.py` |
| `0010` | `20261128_0010_engagement_snapshots.py` |
| `0011` | `20261129_0011_buying_signals.py` |
| `0012` | `20261129_0012_deterministic_signals.py` |
| `0013` | `20261130_0013_stored_priorities.py` |
| `0014` | `20261130_0014_priority_worker_security.py` |

The diagram shows the identity, tenancy and core CRM tables (migration `0002`). The table after it lists those and the later business tables, with the migration that added each. The integration tables are in [section 3c](#3c-integration-tables-sprint-3-migrations-00040006); the database roles and Row-Level Security in sections [3a](#3a-database-roles-least-privilege-sprint-25) and [3b](#3b-row-level-security-design).

```
                       ┌──────────────┐
                       │    users     │  (global: one row per person)
                       └──────┬───────┘
          ┌──────────────────┼────────────────────────┐
          │                  │                        │
┌─────────▼────────┐ ┌───────▼────────────────┐ ┌─────▼──────────────────┐
│  auth_sessions   │ │organization_memberships│ │ password_reset_tokens  │
│ (one per device) │ │ user ⇄ organization,   │ │ (hash, expiry, used_at)│
└─────────┬────────┘ │ role, status           │ └────────────────────────┘
┌─────────▼────────┐ └───────▲────────────────┘
│  refresh_tokens  │         │
│ (hash, used_at)  │ ┌───────┴───────┐
└──────────────────┘ │ organizations │  (the tenant)
                     └───────┬───────┘
     organization_id on every row below (NOT NULL, indexed, part of unique keys)
          ┌──────────────────┼──────────────────┬───────────────┐
   ┌──────▼─────┐     ┌──────▼─────┐     ┌──────▼─────┐   ┌─────▼────────┐
   │ companies  │◄────┤  contacts  │◄────┤   leads    │   │ audit_events │
   └────────────┘     └────────────┘     └────────────┘   └──────────────┘
          ▲                                     │
          └─────────────────────────────────────┘   (leads → companies, contacts)
```

| Table | Purpose | Key constraints |
|---|---|---|
| `users` | People who can sign in | `UNIQUE(email)` (stored lower-case); Argon2id `password_hash` only |
| `auth_sessions` | One signed-in device; groups a family of refresh tokens | FK `user_id` CASCADE; `expires_at`, `revoked_at`, `revoked_reason` |
| `refresh_tokens` | Single-use refresh tokens (rotation) | `UNIQUE(token_hash)` (SHA-256); `used_at` marks rotation |
| `password_reset_tokens` | One-time password-reset tokens | `UNIQUE(token_hash)`; `expires_at`, `used_at` |
| `organizations` | Tenants | `UNIQUE(slug)` |
| `organization_memberships` | Which user belongs to which organization, with what role | `UNIQUE(organization_id, user_id)`; CHECK role ∈ owner/admin/manager/member; CHECK status ∈ active/invited/suspended |
| `companies` | Accounts an organization sells to | `UNIQUE(organization_id, domain)`; `UNIQUE(organization_id, id)`; CHECK stage, non-negative numbers; money `NUMERIC(18,2)` + currency; optional account owner `owner_user_id` → composite FK to `organization_memberships` (Sprint 4, migration 0007) |
| `contacts` | People | `UNIQUE(organization_id, email)`; composite FKs to company and owner (below) |
| `leads` | Potential buyers | composite FKs to company, contact, owner; CHECK status/source/rating; CHECK converted ⇒ `converted_at` set |
| `opportunities` | Potential deals (Sprint 4, migration 0007) | composite FKs to company, contact, owner (member) and integration connection; CHECK status ∈ open/won/lost, source ∈ manual/hubspot/salesforce, amount ≥ 0, probability 0–100, currency `^[A-Z]{3}$`, open ⇒ no `actual_close_date`, `source = manual` ⇔ no connection; money `NUMERIC(18,2)` + its own currency; indexes on (org, company / contact / owner / status / expected_close_date / created_at); `pipeline` label (0008). CRM deals map to rows here through `external_record_mappings` (`internal_record_type = 'opportunity'`, migration 0008) |
| `buying_signals` | Buying signals (Sprint 4D-2, migration 0011; see [signals.md](signals.md)) | composite FK to company **ON DELETE CASCADE** (deliberate retention policy: a company's signals and their history are deleted with it); optional composite FK to opportunity (no cascade: the service unlinks in the same transaction); CHECKs: enums, manual ⇒ no `model_version` / `dedup_key` and empty `evidence`, derived ⇒ `model_version` and no creator, `evidence` is an object, http(s) `evidence_url`, non-blank reason, expiry after observation; unique (org, `dedup_key`). Runtime role: SELECT, INSERT, UPDATE on the **lifecycle columns only** |
| `buying_signal_events` | Append-only history of each signal (migration 0011; event types `detected` / `refreshed` / `auto_resolved` added in 0012) | composite FK to its signal ON DELETE CASCADE; runtime role SELECT and INSERT only |
| *(0012)* `opportunities.external_created_at`, `opportunities.change_revision`; `buying_signals.last_observed_at` | Sprint 4D-3 (see [signals.md](signals.md) section 10) | `external_created_at`: CRM creation time, filled once, NULL for manual rows (CHECK); `change_revision`: +1 per applied change (>= 0); signal type must match the source (manual types vs rule names); unique partial index: one active derived pattern signal per (organization, company, rule); downgrade refuses while derived signals exist |
| `engagement_snapshots` | Append-only history of company engagement results (Sprint 4C, migration 0010; see [engagement.md](engagement.md)) | composite FK to company **ON DELETE CASCADE** (derived data); `model_version`; CHECK status ∈ scored/insufficient_data, trigger ∈ activity_change/daily_refresh, category ∈ low/medium/high, score 0–100, score and category present exactly when `scored`; `factors`/`coverage` JSONB; index (org, company, model_version, computed_at). Runtime role: **SELECT and INSERT only** |
| `company_priorities` | Stored priority-v1 result per company (Sprint 4E-3b.1, migration 0013). **Derived data**, written only by `app/modules/intelligence/store.py` | composite FK to company **ON DELETE CASCADE**; UNIQUE (org, company); a pending row has no result and a result is all-or-nothing (`computed_state`); labels belong to the rules' vocabularies AND match their rank columns; the ranking columns are exactly the elements of `rules.company_sort_key` (`latest_fact_key` = the same float, `name_casefold` TEXT COLLATE "C" = Python's code-point order); validity window `evaluated_at < valid_until <= evaluated_at + 24 hours` (the 24-hour cap); `dirty_revision` / `computed_revision` for compare-and-swap, `dirty` is a stored generated column; `owner_user_id` copy for owner filters (no FK). Indexes: ranking order (partial on computed rows), owner, `valid_until`, dirty. Runtime role: SELECT, INSERT, DELETE and UPDATE on every column **except** `id`, `organization_id`, `company_id`, `created_at` |
| `opportunity_priorities` | Stored priority-v1 result per **open** opportunity (migration 0013) | composite FKs to opportunity and (optional; NULL = orphan without company) company, both **ON DELETE CASCADE**; UNIQUE (org, opportunity); ranking columns = `rules.opportunity_sort_key` (`close_key` = close date or `date.min`, which asyncpg stores as `-infinity`); a group row (company set) is never dirty on its own: its freshness is its company row's (`group_state`, `company_revision`); same validity / revision / summary CHECKs. Runtime role: as `company_priorities` but `company_id` stays updatable and `opportunity_id` does not |
| `priority_fanout_requests` | "This currency's amount thresholds changed: re-evaluate the affected companies" (migration 0013; processed asynchronously from Sprint 4E-3b.2) | one row per (org, currency), UNIQUE; pending while `processed_generation < generation`; repeated requests coalesce by incrementing `generation`; completion is compare-and-swap and never moves backwards. Runtime role: SELECT, INSERT, UPDATE of the generation / processing columns; **no DELETE** |
| `activities` | Customer interactions: calls, meetings, emails, notes (Sprint 4B, migration 0009) | composite FKs to company, contact, lead, opportunity, owner (member) and integration connection, **no cascades** from linked records (the services clear the link on delete); CHECK type, source, direction only for call/email, duration 0–1440 only for call/meeting, `source = manual` ⇔ no connection; `occurred_at` timestamptz (may be future = scheduled); timeline indexes (org, [link,] occurred_at). Separate from `audit_events` |
| `audit_events` | Who did what, when | indexes `(organization_id, created_at)`, `(actor_user_id, created_at)`; JSONB `metadata` |

### Why separate *membership*, *contact* and *lead* tables?

- **Membership:** a person can work in several organizations with a different role in each, e.g. Owner of their own startup and Member of a client's workspace. A single `organization_id` column on `users` could not express that. The membership row is the "employee badge" for one building.
- **Lead vs. contact:** a *lead* is "someone who might buy", often captured from a web form before anyone has spoken to them, and it may be junk. A *contact* is "a person we have a real relationship with". Keeping them apart keeps the contact list clean, and converting a lead **keeps** the lead row, so you can always see where a customer came from (first touch → revenue).
- **Company vs. contact:** one company has many people. Contacts can also exist without a company (freelancers, unknown employer).

## 2. Key concepts in plain words

- **Table**: a drawer in the filing cabinet (e.g. `companies`). **Row**: one folder. **Column**: a labelled field on every folder.
- **Primary key**: the unique number on each folder (a UUID here: random, so ids cannot be guessed or counted).
- **Foreign key**: a note in one folder pointing to another ("this contact works at company #42"). The database refuses notes that point at nothing.
- **Unique constraint**: "no two folders may have the same X", e.g. two companies with the same domain in one organization.
- **Index**: the tabs on the drawer that make finding folders fast.
- **Migration**: a written instruction for changing the cabinet layout, saved so every copy of the cabinet changes the same way.

## 3. Tenant isolation (how organization A never sees organization B's data)

REVNEX uses a **shared database with a shared schema**: every business row carries `organization_id`. There are four layers of protection; any one of them alone would stop a cross-tenant read:

1. **Request layer:** the tenant-context dependency verifies the user's *active membership* in the organization named by the request, and the permission the endpoint needs (see [api-documentation.md](api-documentation.md#2-organization-context-multi-tenancy)).
2. **Query layer:** all CRM queries go through `OrganizationRepository` (`app/db/repository.py`). It is constructed with one organization id and adds `WHERE organization_id = :org` to every query. It has no "fetch by id from any organization" method, so another tenant's id simply returns nothing (→ 404).
3. **Database layer: composite foreign keys.** Links between records include the organization id, so PostgreSQL itself refuses cross-tenant links even if application code had a bug:

   | Constraint | Meaning |
   |---|---|
   | `contacts (organization_id, company_id) → companies (organization_id, id)` | A contact's company must be in the same organization |
   | `leads (organization_id, company_id) → companies (organization_id, id)` | Same for leads |
   | `leads (organization_id, contact_id) → contacts (organization_id, id)` | A lead's contact must be in the same organization |
   | `contacts/leads (organization_id, owner_user_id) → organization_memberships (organization_id, user_id)` | A record's owner must be a member of that organization |

   The integration test `test_database_rejects_cross_tenant_links_even_without_the_api` inserts such rows directly and proves PostgreSQL rejects them.
4. **Database layer: Row-Level Security (Sprint 2.5).** PostgreSQL itself only shows the API the rows of the organization named in the current transaction. A query that *forgets* `WHERE organization_id = …` still sees one tenant only. See section 3b.

## 3a. Database roles (least privilege, Sprint 2.5)

Three logins, three jobs: the **owner** changes the schema and provisions the other roles; the **API** role `revnex_app` serves requests; the **worker** role `revnex_worker` runs background jobs. The table compares the owner and the API role; the worker's login is described after it.

| | Owner (`revnex`, from `POSTGRES_USER`) | Runtime role (`revnex_app`) |
|---|---|---|
| Used by | Alembic migrations, `python -m app.db.provision`, the Docker `migrate` job | The API (`DATABASE_URL`) and the cleanup command |
| Configured in | `MIGRATION_DATABASE_URL` (never given to the API container) | `DATABASE_URL` |
| Superuser / CREATEDB / CREATEROLE / REPLICATION / BYPASSRLS | yes (Docker image default) | **no** (re-asserted by every `alembic upgrade`) |
| Owns tables, can run DDL (`CREATE`, `ALTER`, `DROP`) | yes | **no** |
| `TRUNCATE` | yes | **no** (TRUNCATE ignores RLS, so it is not granted) |
| Table privileges | all | only what the API needs: `users`/`organizations` SELECT, INSERT, UPDATE (no DELETE); `audit_events` SELECT, INSERT only (append-only); CRM tables, memberships, sessions and tokens SELECT, INSERT, UPDATE, DELETE; `alembic_version` SELECT |
| Row-Level Security | bypassed (superuser) | **always applies** |

* The role is created by migration `0003` **without a password**. `python -m app.db.provision` (run by the `migrate` job) gives it LOGIN and the password from `DATABASE_URL`. The password is hashed to a SCRAM-SHA-256 verifier in Python first, so the plain password never reaches PostgreSQL or its logs.
* **The API refuses privileged logins.** Every new pooled connection runs a check (`app/db/session.py`); if the role is (or can become) a superuser, can bypass RLS, create roles/databases, or owns application tables, the connection is refused and readiness reports the database as unavailable. You cannot "accidentally" run the API as the owner. Since Sprint 4E-3b.2b the API's pool (only the API's, not the worker's) also refuses the worker login `revnex_worker` (or any role that can become it) and any role that may EXECUTE the cross-tenant priority discovery function, so the API can never run as the worker either.
* Roles are cluster-wide: `revnex` and `revnex_test` share `revnex_app` (and its password); grants are per database.
* In a managed cloud database the owner would itself be a non-superuser; with `FORCE ROW LEVEL SECURITY` it then also sees no rows unless it sets a tenant, which data migrations must do explicitly.

**The worker's own login (Sprint 4E-3b.2b, migration 0014).** The background worker connects ONLY as **`revnex_worker`** (`WORKER_DATABASE_URL`, required; it never falls back to `DATABASE_URL`). That role is NOSUPERUSER / NOBYPASSRLS / NOCREATEDB / NOCREATEROLE / NOREPLICATION / NOINHERIT and a member of `revnex_app` **WITH INHERIT TRUE, SET FALSE**: it inherits exactly the API's privileges and Row-Level Security policies (proven by tests), cannot `SET ROLE revnex_app`, and `revnex_app` is never a member of it. Its only extra right is EXECUTE on the priority discovery function (below). At startup the worker checks the configuration (user `revnex_worker`, not the API login, same host / port / database as `DATABASE_URL`) and the live login (`app/db/worker_identity.py`) and exits with code 2 if anything differs; `python -m app.db.provision` sets its password from `WORKER_DATABASE_URL`. A second server-wide role, **`revnex_priority_discovery`**, only OWNS the discovery function: NOLOGIN, no members, no CONNECT / TEMP / CREATE, no write privilege; column-level SELECT on exactly the identifier and due columns the function reads, plus `<table>_discovery_select` policies that apply to it alone. Downgrading 0014 removes the function, those policies and grants, but keeps both roles and the membership (server-wide). **PostgreSQL 16 or later is required** from migration 0014 on: per-membership options (`WITH INHERIT TRUE, SET FALSE`) do not exist before 16 (local and CI use 17). **Managed PostgreSQL:** with a non-superuser migration owner, `ALTER FUNCTION ... OWNER TO revnex_priority_discovery` needs that owner to be able to `SET ROLE` to it and the role to have `CREATE` on `public`; neither is granted here (the local and CI owners are superusers).

## 3b. Row-Level Security design

**Tables with RLS (ENABLE + FORCE):** `companies`, `contacts`, `leads`, `organizations`, `organization_memberships`, `audit_events`; the nine integration tables (section 3c); `opportunities` and `activities` (Sprint 4, same four per-command policies as `companies`); `engagement_snapshots` (Sprint 4C: SELECT and INSERT policies only, append-only); `buying_signals` (Sprint 4D-2: SELECT, INSERT, UPDATE policies; UPDATE granted on lifecycle columns only, plus `evidence` and `last_observed_at` since 0012 for refreshing automatic signals - manual rows stay protected by CHECKs) and `buying_signal_events` (SELECT and INSERT only); `company_priorities` and `opportunity_priorities` (Sprint 4E-3b.1: all four per-command policies, column-level UPDATE that excludes the identity columns) and `priority_fanout_requests` (SELECT, INSERT, UPDATE policies; no DELETE). Migration 0013 adds **no** SECURITY DEFINER function and no owner policies: the cross-tenant lookup of due priority work is a separately reviewed migration (0014).

**Stored priorities are never presented as current unless they are.** Freshness is computed at read time (`store.company_freshness` / `store.opportunity_freshness` in Python and `store.company_freshness_sql` / `store.opportunity_freshness_sql` in SQL, which agree): `pending` (never computed) > `outdated_model` > `dirty` (an input changed since) > `expired` (`valid_until` passed) > `current`. Writes are compare-and-swap: `mark_*_dirty` increments `dirty_revision` and `write_*_result(seen_revision=R)` stores a result only while `dirty_revision` is still R. **Caller contract:** capture the revision first (`capture_company_revisions`, which takes the advisory locks and then marks or reads), then load the facts and compute, then write with the captured revision; and every change to a priority input marks the affected row dirty in the same transaction - so a change committed after the capture makes the write return False instead of storing a stale result as current. **Global lock order:** advisory locks, then `company_priorities` rows (ascending company id), then `opportunity_priorities` rows (ascending opportunity id), never an earlier category after a later one; `mark_dirty` marks companies and orphan opportunities in that order. In a user's write transaction the data change, the advisory lock `revnex:priority:{org}:{company}` and the dirty mark happen **outside** a savepoint and the recomputation **inside** it: a failed recomputation rolls back only the savepoint, so the write commits and the row is reported `dirty`.

**Tenant context** lives in two *transaction-local* settings, set by the API (`app/db/tenancy.py`) with `set_config(name, value, is_local => true)`:

| Setting | Set when | Read by |
|---|---|---|
| `app.current_user_id` | the access token and session are verified (`get_current_auth`) | `revnex_current_user_id()` |
| `app.current_organization_id` | the user's **active membership** in the requested organization is verified (`load_organization_context`), or a new organization is being created by its owner, or an invitation was confirmed to exist | `revnex_current_organization_id()` |

The helper functions turn "not set" and `''` into `NULL`, and anything that is not a UUID into an error, so a missing context matches **no rows** and a malformed one **fails the query** (fail closed).

**Policies** (all `TO revnex_app`; other roles get no policy, i.e. no rows):

| Table | SELECT | INSERT (WITH CHECK) | UPDATE (USING + WITH CHECK) | DELETE |
|---|---|---|---|---|
| companies, contacts, leads | `organization_id = current org` | same | same (a row cannot be moved to another tenant) | same |
| organizations | `id = current org` **or** the current user has a membership in it | `id = current org` | `id = current org` | no policy, no privilege |
| organization_memberships | `organization_id = current org` **or** `user_id = current user` (your own organization list and invitations) | `organization_id = current org` | `organization_id = current org` | `organization_id = current org` |
| audit_events | `organization_id = current org` | `organization_id IS NULL` (e.g. failed logins) **or** current org | no policy, no privilege (append-only) | no policy, no privilege |

**Connection pooling cannot leak a tenant.** The settings are transaction-local: COMMIT or ROLLBACK erases them, and SQLAlchemy rolls back every connection when it returns to the pool. The ids are also remembered on the request's `Session` (`session.info`) and re-applied by an `after_begin` hook at the start of every new transaction *of that request only*, so a service that commits and keeps working stays in the right tenant. Proven by `test_pooled_connections_never_leak_tenant_context` (one physical connection, reused across "requests", including one that crashed).

**Not covered by RLS (by design):** `users`, `auth_sessions`, `refresh_tokens`, `password_reset_tokens` are *global identity* tables: sign-in must look a user up by email before any tenant is known. They are protected by application logic (every query is by the authenticated user's id, or by a 256-bit token hash) and by the restricted role's privileges.

**What RLS does and does not protect against.** It turns a *forgotten filter* or a *wrong id* in application code into "no rows" instead of a data leak, and it makes SQL injection far less damaging (no DDL, no TRUNCATE, no other tenants' rows unless the attacker also forges the context). It does **not** protect against an attacker who can run arbitrary SQL as `revnex_app` *and* calls `set_config` themselves: the API is trusted to set the context only after checking membership. That is why application-level checks (layers 1–2) remain in place.

**Evidence:** `tests/integration/test_rls.py` (25 tests, run as `revnex_app` with raw SQL that bypasses every application filter), plus the whole integration suite, which runs the API under RLS.

## 3c. Integration tables (Sprint 3, migrations 0004–0006)

All nine are organization-owned, have **forced RLS** with per-command policies, and link to their connection with a composite foreign key `(organization_id, integration_connection_id) → integration_connections(organization_id, id)` (ON DELETE CASCADE). Like every business table, their unique keys **start with `organization_id`** (migration 0005; "connection" below means `organization_id, integration_connection_id`). The one deliberate exception is `integration_oauth_states.state_hash`, which is globally unique like the refresh/reset token hashes: a random secret's hash must identify exactly one pending flow in the whole system.

| Table | Purpose | Notable constraints / privileges for `revnex_app` |
|---|---|---|
| `integration_connections` | One org's link to one external account; for Salesforce also the SHA-256 **hash** of its change-notification URL secret (`webhook_secret_hash`, migration 0006) | unique (org, provider, external_account_id): reconnecting reuses it; `webhook_secret_hash` globally unique (like token hashes); no DELETE |
| `integration_credentials` | **AES-256-GCM ciphertext** of access/refresh tokens, expiry, key version | unique per connection; never returned by the API |
| `integration_oauth_states` | Pending "Connect" clicks: state **hash**, encrypted PKCE verifier, expiry, used_at | RLS also requires `user_id = current user` |
| `sync_jobs` | Durable job state, counters, attempts, back-off (`run_after`), heartbeat | partial unique index: one pending/running job per connection + object type |
| `sync_cursors` | Incremental position per connection + object type | unique (connection, object type) |
| `external_record_mappings` | External id → REVNEX record, plus `synced_values` for the three-way merge | unique (connection, object type, external id) |
| `external_objects` | Legacy (Sprint 3) staged deals/opportunities, kept; new deals become `opportunities` (Sprint 4A-2) | unique (connection, object type, external id) |
| `integration_events` | Integration timeline | SELECT + INSERT only (append-only) |
| `webhook_events` | Verified webhook events (SHA-256 of the event, no payload) | unique (connection, external event id): replay protection |

**Cross-tenant lookups (the only four).** Some questions span organizations by nature: "which connection does HubSpot portal 12345 belong to?" and "which connection owns this Salesforce notification URL?" (webhooks), and "which jobs are due / stuck?" (the worker's sweeper). They are answered by `SECURITY DEFINER` functions that return **identifiers only**:

* `revnex_route_webhook(provider, external_account_id) → (connection_id, organization_id)` for active connections;
* `revnex_integration_due_work(stale_before, now) → (kind, record_id, organization_id)` (due jobs, stale running jobs, scheduled connections, unqueued webhook events; max 500 each);
* `revnex_route_salesforce_webhook(secret_hash) → (connection_id, organization_id, external_account_id)` for active Salesforce connections whose notification URL is enabled (migration 0006). The caller must already hold the secret; the Salesforce org id is returned so the message's `OrganizationId` can be checked;
* `revnex_engagement_candidates(model_version, since, now, after_organization, after_company, limit) → (organization_id, company_id)` (migration 0010): companies the daily engagement refresh must re-score (a counted activity in the window, or a latest snapshot still `scored`), keyset-paged, at most 1000 per call.

Every actual read or write then happens in a session for that one organization, under RLS. All four functions have a fixed `search_path`, `EXECUTE` revoked from `PUBLIC` and granted only to `revnex_app`. The migration owner gets SELECT-only policies on the tables they read, so they also work with a non-superuser owner.

**Priority discovery (Sprint 4E-3b.2b, migration 0014).** `revnex_priority_due_work(kind, model_version, now, after_organization, after_id, limit) → (organization_id, entity_id)` lists due priority work for the worker: `company_due` / `orphan_due` (dirty, pending, `valid_until <= now` or another model version, and not backing off - the four-part due condition that Phase 2b-2's planned `store.record_failure` must reuse exactly; that function does not exist yet), `company_missing` / `orphan_missing` (entities without a priority row) and `fanout` (pending requests). PL/pgSQL, SECURITY DEFINER **owned by `revnex_priority_discovery`** (so even a flaw could only read identifier columns), `search_path = pg_catalog, public, pg_temp`, schema-qualified, no dynamic SQL; keyset-paged on `(organization_id, entity_id)`: both cursor values NULL = first page, both set = after the cursor, exactly one NULL = error `22023`; unknown kinds and NULL arguments also raise `22023`; at most 1000 rows per call. `EXECUTE` is revoked from `PUBLIC` and granted only to **`revnex_worker`** (not `revnex_app`).

## 4. Conventions

| Convention | Choice |
|---|---|
| Primary keys | UUID, generated in Python (`uuid4`) with a `gen_random_uuid()` server default |
| Timestamps | `created_at`, `updated_at` as `TIMESTAMPTZ` (UTC), set by the database |
| Enumerations | `VARCHAR` + `CHECK` constraint (adding a value is one small migration) |
| Money | `NUMERIC(18,2)` + ISO-4217 currency, never floats |
| Emails, domains | Normalized (lower-case, trimmed; domains without scheme/`www.`/path) before storage |
| Names of constraints | Naming convention in `app/db/base.py`, e.g. `uq_companies_organization_id_domain`, `fk_contacts_company_same_org` |
| Deletes | Hard deletes in Sprint 2. Deleting a company/contact unlinks children (`SET NULL` in the service). Removing a member unassigns their records. |

## 5. Connection management

- **Async engine (asyncpg)** with a pool: `DATABASE_POOL_SIZE` (5) + `DATABASE_MAX_OVERFLOW` (10), `pool_pre_ping`. Every new connection is checked for a privileged role (section 3a).
- **Tenant context per transaction** (`app/db/tenancy.py`, section 3b).
- **One session per request** (`get_db_session`). Services `commit()` at the end of a unit of work; any exception before that rolls everything back. Lead conversion and registration rely on this for atomicity.
- **Row locks** (`SELECT … FOR UPDATE`) where races matter: refresh-token rotation, the "last owner" check, lead conversion, reset tokens.
- **Timeouts:** connect (`DATABASE_CONNECT_TIMEOUT_SECONDS`) and readiness (`READINESS_TIMEOUT_SECONDS`).

## 6. Migrations

```powershell
cd backend
.\.venv\Scripts\Activate.ps1

alembic upgrade head                                  # apply all migrations as the OWNER (MIGRATION_DATABASE_URL); safe to repeat
python -m app.db.provision                            # give revnex_app and revnex_worker their passwords (safe to repeat)
alembic current                                       # should print: 0014 (head)
alembic history                                       # list all revisions
alembic check                                         # fails if models changed without a migration
alembic revision --autogenerate -m "add opportunities"  # generate a new migration from model changes
alembic upgrade head --sql                            # print the SQL without running it
```

> ⚠️ `alembic downgrade` on `0002` **drops the Sprint 2 tables and their data**. Downgrading `0003` removes RLS and the grants (data is kept; the role stays because other databases may use it). Only run it against a disposable database (CI and the `revnex_test` database do this to prove migrations are reversible).

### How to add a table

1. Create the model in `app/modules/<module>/models.py`. Business tables inherit `OrganizationScopedMixin` (adds `organization_id`).
2. Import the module in `app/db/models.py` (otherwise autogenerate won't see it).
3. `alembic revision --autogenerate -m "…"`, then **read the generated file**: autogenerate is a draft, not gospel.
4. `alembic upgrade head`; on the **test** database also run `alembic downgrade -1` and `alembic upgrade head`.
5. `alembic check` must say "No new upgrade operations detected".
6. **Grant the runtime role** exactly the privileges the API needs (`GRANT SELECT, INSERT … ON new_table TO revnex_app`) in the same migration. Autogenerate does not do this; without it the API gets "permission denied" (the integration tests catch it, because they run as `revnex_app`).
7. **Organization-owned table?** `ENABLE` + `FORCE ROW LEVEL SECURITY` and add the four policies (copy the pattern in migration `0003`), and add the table to `test_rls.py`.
8. Commit the model and the migration together.

### Rules

- The app **never** creates tables at startup; Alembic is the only way the schema changes.
- In deployments, migrations run as a separate step (`migrate` service) before the new app version starts.
- Never edit a migration that has already been applied to a shared database; write a new one.

## 7. Test database

Integration tests use a **separate database, `revnex_test`**, in the same Docker PostgreSQL, with **three logins**:

| Variable | Login | Used for |
|---|---|---|
| `REVNEX_TEST_DATABASE_URL` | the owner | Migrating the test database, emptying tables between tests, inspecting all tenants |
| `REVNEX_TEST_APP_DATABASE_URL` | `revnex_app` | The API under test, so every API test also runs under RLS |
| `REVNEX_TEST_WORKER_DATABASE_URL` | `revnex_worker` | Worker and worker-security tests, under RLS |

All three must name the same database. Without `REVNEX_TEST_DATABASE_URL` the integration tests are skipped; without either of the other two, the run stops instead of skipping. The worker and discovery roles' privileges are pinned by `tests/integration/test_worker_security.py`.

The fixtures **refuse to run unless the database name ends in `_test`**, because they empty every table between tests. They apply the real Alembic migrations (never `create_all`). See [development-guide.md](development-guide.md#6-testing-and-code-quality).
