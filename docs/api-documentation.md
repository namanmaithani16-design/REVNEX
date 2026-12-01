# REVNEX API Documentation

The API is the *messenger* between the REVNEX frontend (and, later, integrations) and the backend. You send a request to a URL, and it replies with JSON.

## Interactive docs

When the backend is running (and `DOCS_ENABLED=true`):

- **Swagger UI**: http://localhost:8000/docs. Click **Authorize**, paste an access token, then "Try it out".
- **ReDoc**: http://localhost:8000/redoc
- **OpenAPI schema**: http://localhost:8000/openapi.json (the machine-readable contract, generated from the code)

Set `DOCS_ENABLED=false` to hide all three in production.

## Versioning

All endpoints live under **`/api/v1`**. Breaking changes would go under `/api/v2` while v1 keeps working.

---

## 1. Authentication

### How it works (in plain words)

Think of a theme park:

- The **access token** is a *wristband*: you show it at every ride (every API call) and it is only valid for **15 minutes**. If someone steals it, it soon becomes useless.
- The **refresh token** is the *ticket in your locker*: you never carry it around. When the wristband expires, the browser quietly swaps the ticket for a new wristband **and a new ticket** (rotation). Each ticket works **once**.
- If an old ticket is ever used again, someone copied it, so the park **cancels the whole visit** (every ticket and wristband of that session). This is *reuse detection*.

| | Access token | Refresh token |
|---|---|---|
| Format | Signed JWT (HS256 by default) | 256 random bits (opaque) |
| Lifetime | `ACCESS_TOKEN_TTL_MINUTES` (15) | `REFRESH_TOKEN_TTL_DAYS` (14), and the session ends after `SESSION_MAX_AGE_DAYS` (30) at most |
| Where the browser keeps it | In memory only (never `localStorage`) | `HttpOnly` cookie `revnex_refresh`: JavaScript cannot read it |
| Sent as | `Authorization: Bearer <token>` | Cookie, only to `/api/v1/auth/*` |
| Stored on the server | Not stored | Only its **SHA-256 hash** |

**JWT claims:** `sub` (user id), `sid` (session id), `typ` (`access`), `jti` (unique id), `iat`, `nbf`, `exp`, `iss` (`revnex`), `aud` (`revnex-api`). The token proves **who** you are. It never says which organizations or roles you have; the server looks those up on every request.

**Instant revocation:** every request loads the user and the session from the database. Logout, a password change, or refresh-token reuse makes an access token stop working immediately, without waiting for it to expire.

**CSRF protection:** the cookie is `SameSite=Strict`, and the cookie endpoints (`/auth/refresh`, `/auth/logout`) also require the header `X-Requested-With: revnex-web`. A foreign website cannot add that header, because the CORS allow-list rejects its preflight request.

### Endpoints

| Method & path | Auth | Purpose | Success |
|---|---|---|---|
| `POST /auth/register` | none | Create a user, **their first organization** and an Owner membership, in one transaction | `201` tokens + cookie |
| `POST /auth/login` | none | Sign in | `200` tokens + cookie |
| `POST /auth/refresh` | cookie + CSRF header | New access token; rotates the cookie | `200` |
| `POST /auth/logout` | cookie and/or bearer + CSRF header | Revoke this device's session, clear the cookie | `204` |
| `GET /auth/me` | bearer | The user and **all** their memberships, with permissions | `200` |
| `POST /auth/change-password` | bearer | Change password; signs out your *other* devices | `200` |
| `POST /auth/forgot-password` | none | Request a reset email (same answer whether the account exists or not) | `202` |
| `POST /auth/reset-password` | none | Set a new password with the emailed token; signs out every device; lifts the login throttle | `200` |
| `GET /auth/sessions` | bearer | Your signed-in devices (active sessions); `current: true` marks this one. Never contains tokens | `200` |
| `DELETE /auth/sessions/{id}` | bearer | Sign out one of **your** devices; its access and refresh tokens stop working at once. Someone else's id → `404` | `204` |
| `POST /auth/sessions/revoke-others` | bearer | Sign out all your other devices → `{"revoked": n}` | `200` |
| `GET /dev/outbox` | none | **Development only** (exists only when `EMAIL_BACKEND=dev_outbox`) | `200` |

**Register request**
```json
{
  "email": "ada@example.com",
  "password": "a long passphrase 42",
  "first_name": "Ada",
  "last_name": "Lovelace",
  "organization_name": "Analytical Engines"
}
```

**Token response** (register / login / refresh). The refresh token is **not** in the body:
```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIs…",
  "token_type": "bearer",
  "expires_in": 900,
  "user": { "id": "…", "email": "ada@example.com", "first_name": "Ada", "last_name": "Lovelace",
            "is_active": true, "is_verified": false, "created_at": "…", "last_login_at": "…" }
}
```
plus the header `Set-Cookie: revnex_refresh=…; HttpOnly; Path=/api/v1/auth; SameSite=strict; Secure`. `Secure` is set whenever `AUTH_COOKIE_SECURE=true`, which is required outside development.

**`GET /auth/me`**
```json
{
  "user": { "id": "…", "email": "ada@example.com", "…": "…" },
  "memberships": [
    { "membership_id": "…", "organization_id": "…", "organization_name": "Analytical Engines",
      "organization_slug": "analytical-engines", "role": "owner", "status": "active",
      "permissions": ["companies:create", "companies:delete", "…"] }
  ]
}
```
`permissions` is a hint for the UI (to hide buttons). The API enforces permissions itself.

**Rules**

- Emails are trimmed and lower-cased; `Ada@Example.com` and `ada@example.com` are the same account.
- Passwords: 10–128 characters and not trivially repetitive. Stored with **Argon2id**.
- Login failures always say `Invalid email or password.` (code `invalid_credentials`), whether the email exists or not.
- **Login throttling (Sprint 2.5):** after `LOGIN_FAILURE_LIMIT` (5) *failed* sign-ins for one email within `LOGIN_FAILURE_WINDOW_SECONDS` (900), that email is blocked, **even with the correct password**, until the window ends: `429 login_throttled` with `Retry-After`. The same happens for emails that have no account, so the response never reveals which emails are registered. A successful sign-in or a password reset clears the counter. Trade-off: someone who knows your email can keep you throttled for 15 minutes at a time; the reset flow still works.
- **CSRF on the cookie endpoints** (`/refresh`, `/logout`): `SameSite=Strict` cookie, the `X-Requested-With: revnex-web` header, and, when the browser sends `Origin` (or `Sec-Fetch-Site: cross-site`), the origin must be in `CORS_ORIGINS` → otherwise `403 origin_not_allowed`.
- `/refresh` without any cookie answers `401 refresh_token_missing`; with a cookie that is invalid, expired or revoked, `401 invalid_refresh_token` and the cookie is cleared. The frontend uses the difference to tell users "your session has ended". A disabled account gets `403 account_disabled`, but only after the correct password was given.
- Password-reset tokens expire after `PASSWORD_RESET_TTL_MINUTES` (30), work once, and only the newest one works. The link puts the token in the URL **fragment** (`/reset-password#token=…`), which browsers never send to servers.
- **Email delivery:** no email provider is connected yet. With `EMAIL_BACKEND=disabled`, `/forgot-password` answers with `"delivery": "disabled"` and a message saying no email can be sent. With `dev_outbox` (development/test only), emails are kept in memory and shown at `GET /dev/outbox`.

### Rate limits

`/register`, `/login`, `/forgot-password` and `/reset-password` allow `AUTH_RATE_LIMIT_ATTEMPTS` (10) attempts per `AUTH_RATE_LIMIT_WINDOW_SECONDS` (300). Login and forgot-password are limited **per IP and per email address**. `/refresh` allows 10× that. `/change-password` is limited per user. When limited: `429 rate_limited` with a `Retry-After` header. Counters live in Redis (shared by all API processes) or in memory when Redis is not configured.

---

## 2. Organization context (multi-tenancy)

A user can belong to several organizations. **Every request says which organization it acts on**, and the server verifies it:

| Endpoints | Where the organization id goes |
|---|---|
| `/organizations/{organization_id}/…` | In the path |
| `/companies`, `/contacts`, `/leads`, `/dashboard` | Header **`X-Organization-ID: <uuid>`** |

For every such request the API:

1. authenticates the user,
2. loads **that user's membership in that organization**,
3. requires the membership to be `active` (not `invited` or `suspended`),
4. checks the permission the endpoint needs,
5. filters every database query by that organization.

The id sent by the client is only a request, never proof. If you are not a member, the answer is **404 "Organization not found."**, exactly as if it did not exist, so ids of other organizations cannot be probed. Record ids from another organization are likewise `404`, and using them in a body (e.g. `company_id`) gives `422 invalid_reference`.

---

## 3. Roles and permissions (RBAC)

| Permission | Owner | Admin | Manager | Member |
|---|:-:|:-:|:-:|:-:|
| View organization, members, companies, contacts, leads | ✅ | ✅ | ✅ | ✅ |
| Create leads and contacts; convert leads | ✅ | ✅ | ✅ | ✅ |
| Update leads/contacts they own or created | ✅ | ✅ | ✅ | ✅ |
| Update **any** lead/contact; delete leads/contacts | ✅ | ✅ | ✅ | ❌ |
| Assign records to other people | ✅ | ✅ | ✅ | ❌ |
| Create and update companies | ✅ | ✅ | ✅ | ❌ |
| Delete companies | ✅ | ✅ | ❌ | ❌ |
| View opportunities; create them; update those they own or created (`opportunities:read/create/update_own`) | ✅ | ✅ | ✅ | ✅ |
| Update **any** opportunity; delete opportunities (`opportunities:update_any/delete`) | ✅ | ✅ | ✅ | ❌ |
| View and log activities; update **and delete** those they own or created (`activities:read/create/update_own/delete_own`) | ✅ | ✅ | ✅ | ✅ |
| Update or delete **any** activity (`activities:update_any/delete_any`) | ✅ | ✅ | ✅ | ❌ |
| Edit organization settings; invite/suspend/remove members; change roles; read the audit log | ✅ | ✅ | ❌ | ❌ |
| Grant or remove the **Owner** role (ownership transfer) | ✅ | ❌ | ❌ | ❌ |
| View integrations, sync history and events (`integrations:read`) | ✅ | ✅ | ✅ | ✅ |
| Run, cancel and test syncs (`integrations:sync`) | ✅ | ✅ | ✅ | ❌ |
| Connect, disconnect and schedule integrations (`integrations:manage`) | ✅ | ✅ | ❌ | ❌ |

Protections that apply to everyone, including Owners:

- **Nobody can change their own role or status** (`403 self_modification`).
- An organization always keeps **at least one active Owner** (`409 last_owner`).
- Only the invited person can accept an invitation.
- There is **no platform "super admin"** that can be obtained through registration or the API.

Missing permission: `403 permission_denied` with `details.required_permission`.

---

## 4. Organizations and members

| Method & path | Permission | Purpose |
|---|---|---|
| `POST /organizations` | signed in | Create an organization; you become its Owner |
| `GET /organizations` | signed in | Your organizations, including pending invitations |
| `GET /organizations/{id}` | `organization:read` | Organization settings |
| `PATCH /organizations/{id}` | `organization:update` | Update name, website, industry, size, country, time zone… |
| `GET /organizations/{id}/members` | `members:read` | Members with role and status |
| `POST /organizations/{id}/members` | `members:manage` | Invite an **existing** REVNEX user by email (`{"email","role"}`) |
| `PATCH /organizations/{id}/members/{membership_id}` | `members:manage` | Change `role` and/or `status` (`active`/`suspended`) |
| `DELETE /organizations/{id}/members/{membership_id}` | `members:manage`, or your own membership (= leave) | Remove a member; their records become unassigned |
| `POST /organizations/{id}/invitation/accept` | the invited user | Accept a pending invitation |
| `GET /organizations/{id}/audit-events` | `audit:read` | Audit trail, newest first (paginated) |

> Invitations only work for people who already have an account, because invitation **emails** need an email provider, which is not connected yet.

---

## 5. Companies, contacts and leads

All are scoped by `X-Organization-ID`.

| Resource | List / create | Read / update / delete |
|---|---|---|
| Companies | `GET`, `POST /companies` | `GET`, `PATCH`, `DELETE /companies/{id}` |
| Contacts | `GET`, `POST /contacts` | `GET`, `PATCH`, `DELETE /contacts/{id}` |
| Leads | `GET`, `POST /leads` | `GET`, `PATCH`, `DELETE /leads/{id}` |
| Lead conversion | | `POST /leads/{id}/convert` |
| Opportunities (Sprint 4) | `GET`, `POST /opportunities` | `GET`, `PATCH`, `DELETE /opportunities/{id}` |
| Dashboard | `GET /dashboard/summary` | |

`PATCH` changes only the fields you send. Sending `null` clears an optional field, but required fields (e.g. `name`) cannot be null.

### Lists: pagination, search, filters, sorting

```
GET /api/v1/companies?page=2&page_size=25&q=acme&lifecycle_stage=customer&country=US&sort=-created_at
```

```json
{ "items": [ { "id": "…", "name": "Acme", "…": "…" } ], "total": 42, "page": 2, "page_size": 25 }
```

| | Companies | Contacts | Leads | Opportunities |
|---|---|---|---|---|
| `q` searches | name, domain | full name, email | full name, email, company name | name |
| Filters | `industry` (case-insensitive), `country`, `lifecycle_stage`, `owner_user_id` | `company_id`, `owner_user_id`, `lifecycle_stage` | `status`, `source`, `rating`, `owner_user_id`, `company_id` | `status`, `source`, `company_id`, `contact_id`, `owner_user_id`, `integration_connection_id` |
| `sort` values (`-` = descending) | `name` (default), `created_at`, `updated_at` | `last_name` (default), `created_at`, `updated_at` | `-created_at` (default), `created_at`, `updated_at`, `last_name` | `-created_at` (default), `name`, `created_at`, `updated_at`, `expected_close_date`, `amount` |

`page_size` is 1–100 (default 25). `%` and `_` in `q` are matched literally.

### Field rules

- **Companies:** `domain` is normalized (`https://WWW.Acme.com/about` → `acme.com`) and derived from `website` when omitted. A domain is unique **within an organization** (`409 duplicate_company_domain` with `details.existing_company_id`); many companies may have no domain, and other organizations may use the same domain. `annual_revenue` is an exact decimal sent as a string (`"1250000.50"`) with `annual_revenue_currency` (ISO 4217, default `USD`). Lifecycle: `prospect`, `customer`, `former_customer`.
- **Contacts:** email is normalized and unique within an organization (`409 duplicate_contact_email`). `company_id` must be a company of the same organization. Lifecycle: `lead`, `prospect`, `customer`, `former_customer`.
- **Leads:** `source` is one of `website, referral, linkedin, outbound, event, import, other`. `status` is one of `new, contacted, qualified, disqualified, converted`, but `converted` can only be reached through `/convert`. `rating` is one of `hot`, `warm`, `cold`. The owner defaults to the creator; assigning it to someone else needs `records:assign`, and that person must be an active member.
- **Companies — account owner (Sprint 4):** optional `owner_user_id`. There is no default (companies created before Sprint 4 have none). Assigning someone else needs `records:assign`; the owner must be an active member of the organization.
- **Opportunities (Sprint 4):** `name` is required. `status` is the outcome: `open` (default), `won` or `lost`; `stage` is a free-text label (e.g. a CRM pipeline stage) and never decides the outcome. `amount` (exact decimal string, ≥ 0) **requires** `currency` (ISO 4217); amounts in different currencies are never added together. `probability` is 0–100 or `null` (unknown, never guessed). Closing (`won`/`lost`) records today's date as `actual_close_date` unless one is sent; re-opening clears it; an open opportunity cannot have one (`422 invalid_opportunity`). `source` is always `manual` for opportunities created through the API (CRM deals arrive through the sync, Sprint 4A-2). The owner defaults to the creator, with the same rules as leads. `pipeline` is an optional label (Sprint 4A-2).
- **CRM-sourced opportunities (Sprint 4A-2):** `source` = `hubspot`/`salesforce` and `integration_connection_id` identify deals imported by a connection (filter with `?integration_connection_id=`). They can be edited like manual ones; the sync then keeps the edited field groups (see [integrations.md](integrations.md) section 3a). `currency` can be `null` for CRM deals whose currency the CRM did not provide; such amounts are never summed. `owner_user_id` of CRM deals stays `null` (CRM users are not REVNEX users).
- **Deleting** a company keeps its contacts, leads and opportunities but unlinks them. Deleting a contact unlinks its leads and opportunities. Removing a member unassigns their records (companies, contacts, leads, opportunities).

### Lead conversion

`POST /leads/{id}/convert` runs **in one database transaction**: either everything happens, or nothing does.

```json
{
  "contact_id": null,
  "company_id": null,
  "create_company": { "name": "Prospect IO", "domain": "prospect.io" }
}
```

| Field | Meaning |
|---|---|
| `contact_id` | Link an existing contact. Otherwise a new contact is created from the lead. |
| `company_id` | Link an existing company |
| `create_company` | Create a new company (needs `companies:create`) |
| *(neither company field)* | Keep the lead's current company, if any |

Response: `{ "lead", "contact", "company", "created_contact", "created_company" }`. The lead is **kept** with status `converted`, `converted_at`, `converted_by_user_id`, `contact_id`, `company_id`.

**No silent merging:** if a contact with the lead's email, or a company with the new domain, already exists, the API answers `409` with `details.existing_contact_id` / `existing_company_id`. The client then re-sends with `contact_id` / `company_id` to link them explicitly. Already-converted leads (`409 lead_already_converted`) and disqualified leads (`409 lead_disqualified`) cannot be converted.

### Dashboard

`GET /dashboard/summary` returns **real counts** for the selected organization:
```json
{ "companies_total": 12, "companies_by_stage": {"prospect": 9, "customer": 3},
  "contacts_total": 30, "leads_total": 18, "leads_open": 11,
  "leads_by_status": {"new": 6, "contacted": 3, "qualified": 2, "converted": 7}, "active_members": 4 }
```

---

## 5b. Activities (Sprint 4B)

Customer interactions: **calls, meetings, emails, notes**. Separate from the audit log (`/organizations/{id}/audit-events`, security and administration only). All under `/api/v1/activities`, organization-scoped.

| Method & path | Permission | Purpose |
|---|---|---|
| `GET /activities` | `activities:read` | The timeline, newest first, paginated. Every timeline is this one list: organization-wide, or with `company_id` / `contact_id` / `lead_id` / `opportunity_id` |
| `POST /activities` | `activities:create` | Log an activity (always `source = manual`; CRM activities can never be created here) → `201` |
| `GET /activities/{id}` | `activities:read` | One activity (`404` for other organizations) |
| `PATCH /activities/{id}` | `activities:update_own` (own) / `activities:update_any` | Change fields; the combined result is validated |
| `DELETE /activities/{id}` | `activities:delete_own` (own) / `activities:delete_any` | `204` |

**List parameters:** `page`, `page_size` (1–100), `q` (title and description, case-insensitive, `%` / `_` literal), `activity_type` (repeatable: `?activity_type=call&activity_type=email`), `source`, `owner_user_id`, `company_id`, `contact_id`, `lead_id`, `opportunity_id`, `occurred_from` / `occurred_to` (inclusive, ISO 8601 **with a timezone**, else `422`), `sort` = `-occurred_at` (default), `occurred_at`, `-created_at`, `created_at`.

**Fields and rules**

- `activity_type` (`call|meeting|email|note`), `title` (1–200, trimmed), `description` (≤ 10,000), `occurred_at` (required, **with a timezone**; stored and returned in UTC; may be in the future: a scheduled call or meeting, flagged `is_scheduled: true` in responses).
- `direction` (`inbound|outbound`) only for calls and emails; `duration_minutes` (0–1440) only for calls and meetings. Other combinations → `422`.
- Owner defaults to the creator; assigning someone else needs `records:assign`; must be an active member. `created_by_user_id` / `updated_by_user_id` are set by the server.
- **Links** (all optional): one company, contact, lead and opportunity, each in the same organization (`422 invalid_reference` otherwise, same message as for unknown ids). Without `company_id`, the company is **inferred** from the linked contact / lead / opportunity when they agree; if they belong to different companies, or an explicit `company_id` differs from theirs → `422 inconsistent_associations`. Links are re-validated whenever a link changes in a `PATCH`.
- **Deleting** a linked company, contact, lead or opportunity keeps the activity and clears that link (`activities_unlinked` is reported in the deletion's audit event). **Lead conversion** fills the new contact and company on the lead's activities where those links are empty (same transaction; nothing is overwritten).
- Audit: `activity.created` / `activity.updated` / `activity.deleted` with the activity type, source and changed field **names** only (never titles or descriptions).

Error codes: `invalid_activity` (422, e.g. a type change that leaves an invalid direction), `inconsistent_associations` (422), `invalid_reference` (422), `not_record_owner` (403).

## 5c. Company engagement (Sprint 4C)

Model **engagement-v1**, company level only. Full methodology and examples: [engagement.md](engagement.md).

| Method & path | Permission | Purpose |
|---|---|---|
| `GET /companies/{id}/engagement` | `companies:read` | Current result, computed fresh: `status` (`scored` / `insufficient_data`); `score` 0–100 and `category` (`low`/`medium`/`high`), both `null` when there is not enough data; `factors[]` with points, maximum and a plain-language `explanation`; `coverage` (counted interactions, excluded notes and scheduled activities, sources, `confidence`); `reason`; `window_start`, `as_of`, `last_activity_at`; `model_version` and `parameters`; `change` (compared with the previous different result) |
| `GET /companies/{id}/engagement/history` | `companies:read` | Append-only snapshots, newest first, paginated (`page`, `page_size`); each has its `trigger` (`activity_change` / `daily_refresh`) and `computed_at` |

Both are read-only (snapshots are written by activity changes and the worker) and return `404` for another organization's company.

Example (`scored`, shortened):

```json
{
  "model_version": "engagement-v1", "status": "scored", "score": 97, "category": "high",
  "factors": [
    {"key": "volume", "points": 40.0, "max_points": 40, "explanation": "13 weighted touches in 90 days (2 meetings, 1 call, 4 emails; 1 customer-initiated) - full points at 12", "inputs": {"weighted_touches": 13.0}},
    {"key": "recency", "points": 30.0, "max_points": 30, "explanation": "Last interaction 3 days ago (full points within 7 days, none after 90)", "inputs": {"days_since_last": 3}},
    {"key": "consistency", "points": 16.7, "max_points": 20, "explanation": "Active in 5 of the last 13 weeks (full points at 6)", "inputs": {"active_weeks": 5}},
    {"key": "breadth", "points": 10.0, "max_points": 10, "explanation": "3 of 3 interaction types used (meeting, call, email)", "inputs": {"types": ["meeting", "call", "email"]}}
  ],
  "coverage": {"counted_touches": 7, "activities_in_window": 7, "excluded_scheduled": 0, "excluded_notes": 0, "sources": ["manual"], "confidence": "normal", "note": "Based on activities logged in REVNEX."},
  "reason": null, "change": null
}
```

Example (`insufficient_data`): `"score": null, "category": null, "factors": []`, `"reason": "0 counted interactions in the last 90 days (at least 2 needed); 3 notes and 1 scheduled activity not counted."`

## 5d. Revenue intelligence (Sprint 4D-1)

Read-only, per currency, permission `opportunities:read`. Full rules and examples: [revenue.md](revenue.md).

| Method & path | Purpose |
|---|---|
| `GET /revenue/summary?closed_from=&closed_to=&company_id=` | Per currency: `open` (count, `amount`, `without_amount`), `weighted_open` (amount × probability only where both are known, with `included_count` / `excluded_missing_probability` / `excluded_missing_amount`), `won` and `lost` (filtered by `actual_close_date`; `without_close_date` counts rows in all-time figures only); `unknown_currency` (counts only, never summed) |
| `GET /revenue/by-stage?currency=&company_id=` | Open pipeline by (pipeline, stage label, currency); unknown currency → `amount: null` |
| `GET /revenue/by-company?currency=USD&status=open&page=&page_size=` | Companies ranked by amount in one currency and status, plus `without_company` |

Amounts are decimal strings. Different currencies are never added together and no exchange rate is applied. Errors: `422 invalid_period` (`closed_from` after `closed_to`), `422` for a malformed currency, `404` for another organization's `company_id`.

## 5e. Buying signals (Sprint 4D-2)

Manual signals with a lifecycle and history. Full rules: [signals.md](signals.md).

| Method & path | Permission | Purpose |
|---|---|---|
| `GET /signals?status=&company_id=&opportunity_id=&signal_type=&severity=&source=` | `signals:read` | Organization's signals; `status` = `active` (default), `expired`, `dismissed`, `resolved`, `all` |
| `GET /companies/{id}/signals?status=` | `signals:read` | One company's signals |
| `POST /companies/{id}/signals` | `signals:create` | Record a manual signal → `201` |
| `GET /signals/{id}` | `signals:read` | One signal (`effective_status`, `is_expired`) |
| `POST /signals/{id}/dismiss` / `resolve` / `reactivate` | `signals:update_own` (created it, or currently owns the company's account) / `signals:update_any` | Lifecycle only; optional `reason`; `reactivate` renews `expires_at` |
| `GET /signals/{id}/events` | `signals:read` | History, oldest first |

Automatic signals (Sprint 4D-3, `source = derived`, `model_version = signals-v1`, `last_observed_at`) appear in the same lists and support the same lifecycle; see [signals.md](signals.md) section 10. Reactivating an old automatic pattern signal while a newer one is active → `409 active_signal_exists`. Opportunities now also return the read-only `external_created_at` (CRM creation time) and `change_revision`.

There is no update endpoint: a signal's facts are immutable. Requests reject unknown fields (`source`, `model_version`, `evidence`, `dedup_key`, `status` → `422`). Errors: `409 invalid_signal_transition` (`details.current_status`), `422 inconsistent_associations` (opportunity of another company), `403 not_record_owner`, `404` for another organization's records. Deleting an opportunity unlinks its signals in the same transaction (`opportunity.deleted` audit metadata: `signals_unlinked`).

## 5f. Next actions (Sprint 5.2)

`GET /intelligence/actions`: the suggested next actions across the organization, ranked. **Read-only suggestions**: REVNEX never executes, schedules or tracks them (no task, due date, completion or dismissal). The actions are the ones the priority worker already **stored** with each priority-v1 result ([priority-worker.md](priority-worker.md)); nothing is computed on request.

**Permission:** `companies:read`, `opportunities:read` **and** `signals:read` (the same rule as the priority endpoints); otherwise `403`. Organization from `X-Organization-ID`; every query is organization-filtered and runs under Row-Level Security.

| Query parameter | Meaning |
|---|---|
| `page`, `page_size` | Standard pagination (`page_size` 1–100, default 25) |
| `owner_user_id` | Company actions: the company's account owner. Actions of opportunities **without a company**: the opportunity's owner |
| `code` | Repeatable: `?code=update_close_date&code=link_company`. Unknown codes → `422 invalid_action_code` (`details.unsupported`, `details.supported`) |

**Codes and categories** (the priority-v1 action catalog, at most **3 actions per company**):

| `category` | `code` |
|---|---|
| `customer_response` | `reply_to_customer` |
| `deal_hygiene` | `update_close_date`, `confirm_probability`, `set_close_date`, `link_company` |
| `engagement` | `reengage_account`, `schedule_meeting` |
| `signals` | `review_signal` |
| `ownership` | `assign_owner` |

**Response** (`NextActionsPage`): `items`, `total`, `page`, `page_size`, `not_computed`. Each item:

```json
{
  "id": "update_close_date:opportunity:3bdda8cc-7619-4df7-ab60-a7aa517fea1c",
  "code": "update_close_date",
  "category": "deal_hygiene",
  "entity_type": "opportunity",
  "entity_id": "3bdda8cc-7619-4df7-ab60-a7aa517fea1c",
  "company_id": "b3d3396b-2378-4656-97ba-1ac6eba9fd3b",
  "company_name": "Acme",
  "opportunity_name": "Renewal",
  "text": "Update the expected close date of Renewal",
  "reason": "The close date (2026-11-21) passed 10 days ago while the deal is still open",
  "evidence": [{"type": "opportunity", "id": "3bdda8cc-…", "field": "expected_close_date", "value": "2026-11-21"}],
  "suggestion_only": true,
  "source": {"type": "company", "tier": "P1", "urgency": "now", "freshness": "current",
             "refresh_failing": false, "evaluated_at": "…", "valid_until": "…"}
}
```

- `id` is stable and derived: `{code}:{entity_type}:{entity_id}`. Dates appear only in `evidence`.
- `source` is the stored result the action comes from: the company's row, or the row of an **open opportunity without a company**. `source.freshness` is `current`, `dirty` (data changed since; recomputed by the worker soon) or `expired` (past its validity): stale suggestions are listed **and labelled**, never presented as current. `refresh_failing` = recent recalculations failed.
- `not_computed` = companies and open opportunities without a company that have **no usable result yet** (never computed, no stored row, or computed by an older model): they contribute no actions. It is not affected by `code`, and follows `owner_user_id`.
- **Order** (deterministic, stable across pages): the source's tier, then urgency; company actions before those of opportunities without a company on a tie; then the source's own stored priority ranking (the same as `sort=priority` on the lists); then the stored order of its actions.
- Not listed: actions of opportunities that were closed, deleted or linked to a company since the result was stored, and of opportunities that no longer exist.
- **Limitations:** actions are only as fresh as the worker's last run (without the worker, everything is in `not_computed`); there are no "upcoming follow-up" or revenue-risk actions (no data or rule supports them).

**Frontend:** `getNextActions({ page, page_size, owner_user_id, code: [...] }, signal)` in `frontend/src/services/intelligenceService.ts` (types `NextAction`, `NextActionsPage` in `types/api.ts`). It sends repeated `code=` parameters (axios alone would send `code[]=`, which the API does not read). Errors are thrown like every service: use `getApiError` / `getErrorMessage`. The Revenue Command Center's **Next actions** section (Sprint 5.3c, `components/command-center/NextActionsPanel.tsx`) lists them in the API order, 10 per page, with a category filter (sent as that category's codes, from `lib/actionLabels.ts`, whose copy of the category map is checked against `intelligence/actions.py` by `lib/actionLabels.test.ts`) and the owner filter; there is no freshness filter (the API has none).

## 5a. Integrations (Sprint 3)

All under `/api/v1/integrations`, organization-scoped (`X-Organization-ID`). **No response ever contains an OAuth token.** Full design: [integrations.md](integrations.md).

| Method & path | Permission | Purpose |
|---|---|---|
| `GET /integrations/providers` | read | Connectors with `configured` / `encryption_configured` flags (honest "setup required") |
| `GET /integrations` | read | This organization's connections, with record counts and the latest job |
| `POST /integrations/{provider}/connect` `{connection_name?}` | manage | Start OAuth: returns `authorization_url` (state stored server-side, single use, 10 min) |
| `POST /integrations/{provider}/callback` `{code, state}` | manage | Finish OAuth from the REVNEX callback page (same user + organization required) → `201` connection |
| `GET /integrations/{id}` | read | One connection (non-secret `details`: hub domain / instance URL / scopes) |
| `PATCH /integrations/{id}` `{connection_name?, sync_interval_minutes?}` | manage | Rename; schedule (15–10080 min or `null` = manual) |
| `DELETE /integrations/{id}` | manage | Revoke at the provider (best effort), delete credentials, cancel pending jobs → `204`. Imported data is kept |
| `POST /integrations/{id}/test` | sync | Verify the credentials with the provider |
| `POST /integrations/{id}/sync` `{object_types?, sync_type: full\|incremental}` | sync | Queue background jobs → `202 {jobs, already_queued}` |
| `GET /integrations/{id}/sync-jobs` | read | Paginated job history with counters and sanitized error summaries |
| `POST /integrations/{id}/sync-jobs/{job_id}/cancel` | sync | Cancel a pending job / stop a running one after its current page |
| `GET /integrations/{id}/events` | read | Integration timeline |
| `GET /integrations/{id}/objects` | read | Supported object types, linked-record counts, cursors |
| `GET /integrations/{id}/external-records?object_type=deal` | read | Legacy deals staged by Sprint 3 (kept; new deals are opportunities: `GET /opportunities?integration_connection_id={id}`) |
| `POST /integrations/{id}/webhook-endpoint` | manage | Salesforce only: create or rotate the change-notification URL → `201 {url, created_at, replaced_previous}`. The URL contains a secret and is returned **only here, once** (`Cache-Control: no-store`); the connection view shows just `webhook_endpoint_configured` / `webhook_endpoint_created_at`. `409` for HubSpot (app-level webhooks), `503` without `SALESFORCE_WEBHOOK_BASE_URL` |
| `DELETE /integrations/{id}/webhook-endpoint` | manage | Disable the URL → `204` (idempotent). Disconnecting also disables it |
| `POST /webhooks/hubspot` | *signature* | HubSpot v3-signed change notifications → `{accepted, duplicates, unrouted}`; `401` if unsigned/stale |
| `POST /webhooks/salesforce/{secret}` | *secret URL* | Salesforce Outbound Message (SOAP, `text/xml`) → `200` SOAP `<Ack>true</Ack>` (duplicates too); `401` unknown/disabled URL or other Salesforce org; `400` not a valid Outbound Message; `413` over 1 MB |

Integration error codes: `integration_not_configured` (503), `provider_error` / `provider_authorization_failed` / `provider_rate_limited` (502), `invalid_oauth_state` (400), `unsupported_object_type` (400), `integration_disconnected` / `integration_reauth_required` / `sync_job_finished` / `webhook_endpoint_not_supported` (409), `invalid_signature` / `invalid_webhook_endpoint` (401), `malformed_webhook` (400), `payload_too_large` (413).

## 6. System endpoints

| Endpoint | Purpose |
|---|---|
| `GET /` | Service information |
| `GET /api/v1/health` | Liveness: is the process alive? Never touches dependencies |
| `GET /api/v1/health/ready` | Readiness: PostgreSQL `SELECT 1` and Redis `PING` (if configured), run concurrently with timeouts. `200` or `503` |

---

## 7. Error format

Every error uses the same envelope:

```json
{ "error": { "code": "permission_denied", "message": "You do not have permission to perform this action.",
             "request_id": "72ecd4ec…", "details": { "required_permission": "companies:delete" } } }
```

| HTTP | Common `code`s | When |
|---|---|---|
| 400 | `bad_request`, `organization_required`, `csrf_check_failed`, `invalid_reset_token`, `invalid_current_password` | Request cannot be processed as sent |
| 401 | `not_authenticated`, `invalid_token`, `token_expired`, `session_revoked`, `invalid_credentials`, `invalid_refresh_token`, `refresh_token_missing`, `account_disabled` | Not signed in, or the token/session is no longer valid (header `WWW-Authenticate: Bearer`) |
| 403 | `permission_denied`, `not_record_owner`, `membership_inactive`, `self_modification`, `account_disabled`, `origin_not_allowed` | Signed in but not allowed, or a cross-site request to a cookie endpoint |
| 404 | `not_found`, `user_not_registered` | Does not exist **in your organization** |
| 409 | `email_taken`, `slug_taken`, `duplicate_company_domain`, `duplicate_contact_email`, `last_owner`, `already_member`, `invitation_pending`, `lead_already_converted`, `lead_disqualified` | Clashes with existing data or state |
| 422 | `validation_error` (with `details` per field), `invalid_reference` | Invalid input, or a referenced record is not in this organization |
| 429 | `rate_limited`, `login_throttled` | Too many attempts, or too many failed sign-ins for this email; see `Retry-After` |
| 500 | `internal_error` | Unexpected crash. The message is generic; the stack trace goes only to server logs |
| 503 | `service_unavailable` | A dependency is down |

Validation errors never echo the submitted values back (so a password typed into the wrong field is not reflected).

## 8. Request IDs, CORS

Every response carries **`X-Request-ID`** (also in error bodies and every log line). Browsers may call the API only from origins listed in `CORS_ORIGINS`. `*` is rejected at startup, because the API uses credentials (the refresh cookie). Allowed request headers: `Authorization`, `Content-Type`, `X-Request-ID`, `X-Organization-ID`, `X-Requested-With`.

## 9. Example session (PowerShell + curl)

```powershell
$api = "http://localhost:8000/api/v1"
# 1. Register (saves the refresh cookie in cookies.txt)
curl.exe -s -c cookies.txt -H "Content-Type: application/json" -X POST "$api/auth/register" `
  --data-raw '{\"email\":\"ada@example.com\",\"password\":\"a long passphrase 42\",\"first_name\":\"Ada\",\"last_name\":\"Lovelace\",\"organization_name\":\"Analytical Engines\"}'
# 2. Copy access_token and the organization id (from GET /auth/me) into variables:
$token = "<access_token>"; $org = "<organization_id>"
# 3. Create a company in that organization
curl.exe -s -H "Authorization: Bearer $token" -H "X-Organization-ID: $org" -H "Content-Type: application/json" `
  -X POST "$api/companies" --data-raw '{\"name\":\"Acme\",\"website\":\"https://acme.com\"}'
# 4. New access token from the cookie
curl.exe -s -b cookies.txt -c cookies.txt -H "X-Requested-With: revnex-web" -X POST "$api/auth/refresh"
```
