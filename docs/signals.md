# Buying signals (Sprint 4D-2: foundation)

A **buying signal** is evidence that a company may be ready to buy: "the CFO
confirmed budget", "they are hiring 12 sales reps", "a new champion joined".
Sprint 4D-2 adds **manual** signals with a full lifecycle and history.
Automatic (derived) signals from REVNEX data come in Sprint 4D-3; the schema
is already prepared for them. Nothing here uses an LLM, external intent data
or guesses.

## 1. In plain words

* A user records a signal on a company: a **type**, a **reason** (required),
  **severity** and **confidence** (low / medium / high, default medium), when
  it was **observed**, an optional **evidence link** (http/https) and an
  optional **opportunity** of that same company.
* A signal is a **fact**: it can never be edited. If it is wrong, dismiss it
  and record a new one.
* Lifecycle: **active** → **dismissed** ("not relevant / wrong") or
  **resolved** ("acted on / no longer applies") → **reactivate** to make it
  active again. Every change is kept in the signal's **history**.
* A signal **expires** 90 days after it is recorded (or at a chosen date).
  Expired is shown, never stored: an active signal past its expiry simply
  reads as "expired".

## 2. Types

`budget_confirmed`, `champion_identified`, `expansion_interest`,
`competitor_evaluation`, `executive_engagement`, `hiring`, `funding`, `other`.
Hiring and funding are manual only (REVNEX has no reliable external source
for them). Sprint 4D-3 will add its rule names (e.g. `inbound_interest`) as
`source = derived` signals.

## 3. Lifecycle

| Action | Allowed when the signal is | Result |
|---|---|---|
| dismiss | active or expired | dismissed |
| resolve | active or expired | resolved |
| reactivate | dismissed, resolved or expired | active, with a **renewed** expiry (default now + 90 days, or a later `expires_at`) |

Anything else (dismissing a dismissed signal, resolving a dismissed one,
reactivating an active one) → `409 invalid_signal_transition` with
`details.current_status`, and nothing is written. Two simultaneous actions on
one signal: exactly one wins (row lock), the other gets 409.

## 4. Who may do what

| Permission | Roles | Allows |
|---|---|---|
| `signals:read` | all | list, view, history |
| `signals:create` | all | record a manual signal on any company of the organization |
| `signals:update_own` | all | dismiss / resolve / reactivate signals you **created** or whose company account you **currently own** (`companies.owner_user_id`) |
| `signals:update_any` | Manager, Admin, Owner | dismiss / resolve / reactivate any signal |

The update permissions authorize **only** the three lifecycle actions. There
is no endpoint that changes a signal's type, source, severity, confidence,
reason, evidence, company or observed time, and the database refuses such
changes too (section 6). Ownership is checked against the company's account
owner at the moment of the action (if the account moves to someone else, the
previous owner loses access unless they created the signal).

## 5. History vs audit

| | Signal history (`buying_signal_events`) | Audit log (`audit_events`) |
|---|---|---|
| For | The business story of a signal | Security and administration |
| Visible to | Everyone with `signals:read` | Owners and admins |
| Contains | Event, actor, time, **reason text**, before/after details (e.g. the renewed expiry) | Event type, actor, signal id, and labels only: type, source, severity, confidence, from/to status, whether an evidence link / opportunity exists |
| Never contains | | The reason text or the evidence URL (they may hold personal data or tokens) |

Reasons are visible to every member who can read signals, like activity
descriptions: do not put secrets into them.

## 6. Data and security

* `buying_signals` (organization-owned) and `buying_signal_events`
  (append-only), migration 0011. Composite same-organization foreign keys.
* **Retention policy (deliberate):** deleting a company permanently deletes
  its buying signals **and their history** (cascade). The company-delete
  dialog says so. Only Admins and Owners can delete companies, and the
  deletion itself is audited.
* **Deleting an opportunity** keeps its signals: in the SAME transaction the
  link is cleared, each signal gets an `opportunity_unlinked` event and the
  `opportunity.deleted` audit event reports `signals_unlinked`. Any failure
  rolls back all of it.
* Runtime role `revnex_app`:
  * `buying_signals`: SELECT, INSERT, and UPDATE on the **lifecycle columns
    only** (`status`, `status_changed_at`, `status_changed_by_user_id`,
    `status_reason`, `expires_at`, `opportunity_id`, `updated_at`). No
    DELETE / TRUNCATE.
  * `buying_signal_events`: SELECT and INSERT only.
  * Both: ENABLE + FORCE Row-Level Security; policies for the commands that
    are granted (no DELETE policy - a deliberate exception to the usual four).
* Database checks: manual signals have no `model_version`, no `dedup_key`
  and empty `evidence`; derived signals always have a `model_version` and no
  creator; `evidence` is a JSON object; `evidence_url` is http(s); the reason
  is not blank; expiry after observation.

## 7. API

All under `/api/v1`, organization from `X-Organization-ID`; another
organization's signal / company → `404`. Requests reject unknown fields
(`422`): `source`, `model_version`, `evidence`, `dedup_key` and `status` can
never be sent.

| Method & path | Permission | |
|---|---|---|
| `GET /signals?status=&company_id=&opportunity_id=&signal_type=&severity=&source=&page=&page_size=` | read | `status`: `active` (default), `expired`, `dismissed`, `resolved`, `all`. Newest observation first |
| `GET /companies/{id}/signals?status=` | read | One company's signals |
| `POST /companies/{id}/signals` | create | Body: `signal_type`, `reason`, optional `severity`, `confidence`, `observed_at` (not in the future), `evidence_url`, `opportunity_id` (same company, else `422 inconsistent_associations`), `expires_at` → `201` |
| `GET /signals/{id}` | read | One signal (`effective_status`, `is_expired`, `company_name`, `opportunity_name`) |
| `POST /signals/{id}/dismiss`, `/resolve` | update_own / update_any | Body (optional): `{"reason": "..."}` |
| `POST /signals/{id}/reactivate` | update_own / update_any | Body (optional): `{"reason": "...", "expires_at": "..."}` |
| `GET /signals/{id}/events` | read | History, oldest first |

Example (`POST /companies/{id}/signals` → 201, shortened):

```json
{"id": "…", "company_id": "…", "company_name": "Acme", "source": "manual",
 "signal_type": "budget_confirmed", "model_version": null, "severity": "high",
 "confidence": "medium", "status": "active", "effective_status": "active",
 "is_expired": false, "reason": "CFO confirmed the 2027 budget", "evidence": {},
 "evidence_url": "https://acme.com/news", "observed_at": "2026-11-28T10:00:00Z",
 "expires_at": "2027-02-26T10:00:00Z", "created_by_user_id": "…"}
```

## 8. Screen

Company page → **Buying signals**: a status filter, "Add signal" (form with
type, observed date and time, reason, severity, confidence, evidence link and
opportunity), each signal with its badges, reason, dates, evidence link
(opens in a new tab, only http/https), the allowed actions (with an optional
reason) and its history.

## 9. Limitations

* No automatic signals yet (Sprint 4D-3), no organization-wide signals
  screen yet (the API exists).
* No external intent, hiring or funding data sources.
* A signal keeps the company it was recorded on, even if its opportunity is
  later moved to another company.
