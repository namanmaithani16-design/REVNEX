# REVNEX Database Design

## 1. What exists (after Sprint 2)

| Migration | Creates |
|---|---|
| `0001` initial baseline (Sprint 1) | Nothing but Alembic's `alembic_version` bookmark |
| `0002` identity, organizations, CRM, audit (Sprint 2) | The 10 tables below |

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
| `companies` | Accounts an organization sells to | `UNIQUE(organization_id, domain)`; `UNIQUE(organization_id, id)`; CHECK stage, non-negative numbers; money `NUMERIC(18,2)` + currency |
| `contacts` | People | `UNIQUE(organization_id, email)`; composite FKs to company and owner (below) |
| `leads` | Potential buyers | composite FKs to company, contact, owner; CHECK status/source/rating; CHECK converted ⇒ `converted_at` set |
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

REVNEX uses a **shared database with a shared schema**: every business row carries `organization_id`. There are three layers of protection:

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

### Why not PostgreSQL Row-Level Security (RLS) yet?

RLS ("each row has a lock; the database only shows rows whose `organization_id` matches the current session setting") was considered and **deliberately not enabled in Sprint 2**:

- The app currently connects as the database **owner/superuser** created by the Docker image, and **superusers always bypass RLS**. Policies would look like protection while protecting nothing.
- Doing it properly needs a separate, non-owner application role (`revnex_app`) for the API, a migration role for Alembic, `FORCE ROW LEVEL SECURITY`, and a per-transaction `SET LOCAL app.organization_id` that works correctly with SQLAlchemy's connection pool, plus tests for all of it.

This is recorded as planned hardening (see [roadmap.md](roadmap.md)). The three layers above are in place and tested today.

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

- **Async engine (asyncpg)** with a pool: `DATABASE_POOL_SIZE` (5) + `DATABASE_MAX_OVERFLOW` (10), `pool_pre_ping`.
- **One session per request** (`get_db_session`). Services `commit()` at the end of a unit of work; any exception before that rolls everything back. Lead conversion and registration rely on this for atomicity.
- **Row locks** (`SELECT … FOR UPDATE`) where races matter: refresh-token rotation, the "last owner" check, lead conversion, reset tokens.
- **Timeouts:** connect (`DATABASE_CONNECT_TIMEOUT_SECONDS`) and readiness (`READINESS_TIMEOUT_SECONDS`).

## 6. Migrations

```powershell
cd backend
.\.venv\Scripts\Activate.ps1

alembic upgrade head                                  # apply all migrations (safe to repeat)
alembic current                                       # should print: 0002 (head)
alembic history                                       # list all revisions
alembic check                                         # fails if models changed without a migration
alembic revision --autogenerate -m "add opportunities"  # generate a new migration from model changes
alembic upgrade head --sql                            # print the SQL without running it
```

> ⚠️ `alembic downgrade` on `0002` **drops the Sprint 2 tables and their data**. Only run it against a disposable database (CI and the `revnex_test` database do this to prove migrations are reversible).

### How to add a table

1. Create the model in `app/modules/<module>/models.py`. Business tables inherit `OrganizationScopedMixin` (adds `organization_id`).
2. Import the module in `app/db/models.py` (otherwise autogenerate won't see it).
3. `alembic revision --autogenerate -m "…"`, then **read the generated file**: autogenerate is a draft, not gospel.
4. `alembic upgrade head`; on the **test** database also run `alembic downgrade -1` and `alembic upgrade head`.
5. `alembic check` must say "No new upgrade operations detected".
6. Commit the model and the migration together.

### Rules

- The app **never** creates tables at startup; Alembic is the only way the schema changes.
- In deployments, migrations run as a separate step (`migrate` service) before the new app version starts.
- Never edit a migration that has already been applied to a shared database; write a new one.

## 7. Test database

Integration tests use a **separate database, `revnex_test`**, in the same Docker PostgreSQL. The fixtures **refuse to run unless the database name ends in `_test`**, because they empty every table between tests. They apply the real Alembic migrations (never `create_all`). See [development-guide.md](development-guide.md#6-testing-and-code-quality).
