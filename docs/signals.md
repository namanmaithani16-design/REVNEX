# Buying signals (Sprint 4D-2 foundation, Sprint 4D-3 automatic signals)

A **buying signal** is evidence that a company may be ready to buy: "the CFO
confirmed budget", "they are hiring 12 sales reps", "a new champion joined".
Sprint 4D-2 adds **manual** signals with a full lifecycle and history.
Sprint 4D-3 adds six **automatic** (derived) signals computed from REVNEX's
own data (section 10). Nothing here uses an LLM, external intent data or
guesses.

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
for them). Automatic signals (`source = derived`) use the six rule names of
section 10; the database only accepts manual types for manual signals and
rule names for derived ones.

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

Revenue Command Center → **Buying signals** (Sprint 5.3d,
`frontend/src/components/command-center/SignalsPanel.tsx`): the whole
organization's signals from `GET /signals`, in the API's order (newest
observation first), 10 per page, with the status (default active), type,
severity and source filters, kept in the URL (`signals_*`, cleared on an
organization switch). **Read-only**: dismiss / resolve / reactivate stay on
the company page (the list response has no account owner, so
`signals:update_own` cannot be judged there). Each signal shows the same
fields as above and its history on demand; the company is a link only with
`companies:read`. Needs `signals:read` only. There is no owner filter (the API
has none) and no "companies with signals" count (the API cannot produce one
without reading every page). The signal types and rule names offered are
checked against `signals/models.py` by `frontend/src/lib/signalLabels.test.ts`.

## 9. Limitations

* The organization-wide screen (Command Center, Sprint 5.3d) is read-only and
  has no owner filter or per-company count (see section 8).
* No external intent, hiring or funding data sources.
* A signal keeps the company it was recorded on, even if its opportunity is
  later moved to another company.

## 10. Automatic signals: signals-v1 (Sprint 4D-3)

Six deterministic rules over REVNEX's own data (Python rules in
`backend/app/modules/signals/rules.py` and explicit SQL queries; no LLM, no
external data). Every automatic signal shows "Automatic", the model
`signals-v1`, a fixed reason and a summary of its evidence. Engagement is
not intent: notes, outbound activity, a single interaction or scheduled
(future) activity never create a signal.

| Rule | Detected when | Severity / confidence | Expires |
|---|---|---|---|
| `inbound_interest` | inbound calls or emails, completed, on **2+ different UTC days** within the rolling window (now − 14 days, now] | medium / medium | 14 days after the latest qualifying activity |
| `meeting_momentum` | completed meetings on 2+ different UTC days within (now − 14 days, now] | medium / medium | 14 days after the latest meeting |
| `engagement_rising` | the latest engagement-v1 snapshot has a HIGHER category (low < medium < high) than the latest snapshot at or before now − 30 days; both must be scored (insufficient data on either side = no signal) | high if now High, else medium / low if the current engagement confidence is low, else medium | 30 days after detection |
| `new_opportunity` | an open opportunity created in [now − 14 days, now]: manual ones by REVNEX creation time, CRM ones ONLY by the CRM's own creation time (HubSpot `createdate`, Salesforce `CreatedDate`) | medium / high | 30 days after creation |
| `opportunity_probability_increased` | an open opportunity's probability rose by **10+ points** (before and after known) | high if now ≥ 70, else medium / high | 30 days |
| `opportunity_value_increased` | an open opportunity's amount rose by **20%+**, previous amount known and > 0, same known currency before and after | medium / high | 30 days |

**When they run.** In the same transaction as the change: activity
create / edit (both companies when moved) / delete, lead conversion,
opportunity create / edit, and each CRM record of a sync (inside its
savepoint). `engagement_rising` also runs in the worker's daily refresh,
because its 30-day comparison moves every day. A rollback removes the signal
too.

**One active per pattern.** `inbound_interest`, `meeting_momentum` and
`engagement_rising` have at most one active signal per company (database
partial unique index). While the pattern holds, that signal is **refreshed**
when its evidence changes (evidence and last seen; for the activity rules also
the expiry, 14 days after the latest activity). `engagement_rising` changes
only when the compared snapshots change and always keeps its expiry of
detection + 30 days: time passing or the daily refresh alone never refreshes
or extends it. If an edit or delete removes the evidence it is
**resolved automatically** (`evidence_removed`; `no_longer_rising` for
engagement). If its severity/confidence would change (e.g. Medium → High
engagement) it is replaced by a new signal (`superseded`): facts never change.
After a signal **you dismissed or resolved**, the rule stays quiet until that
signal's expiry date; then a new detection starts a new episode. An expired
signal is replaced by a new episode (`superseded_after_expiry`) when the
pattern qualifies again. Reactivating an old pattern signal while a newer one
is active → `409 active_signal_exists`.

**Reactivating an automatic signal.** It follows its rule's own period from the
moment of reactivation (14 days for the activity rules, 30 days for the
others), never the 90-day manual default, and `expires_at` cannot be chosen
(`422`). The user's decision is kept: while it is active again it is not
auto-resolved just because the pattern no longer holds (it still refreshes if
new evidence arrives, and still expires).

**One per event.** The opportunity rules use a de-duplication key; the same
event can never create a second signal (retries, replays, duplicate webhooks).
The key never uses the current time:
* manual edits: the opportunity's `change_revision` (+1 per applied field
  change, under the row lock), so repeating the same edit does nothing, while a real
  repeat (40 → 60 → 40 → 60) is a new event;
* CRM changes: the CRM record version plus connection and CRM record id.
  HubSpot: the `hs_lastmodifieddate` property, falling back to the record's
  `updatedAt` when the property is absent (both are HubSpot's last-modified
  time). Salesforce: `SystemModstamp`. A replay of the same version gives the
  same key. If neither version is available, the transition is **skipped** and
  reported as `signal_skipped:no_provider_version` in the sync job summary,
  with the CRM record id only (the value change itself is still applied).

**CRM creation dates.** `opportunities.external_created_at` is filled once, on
import or by any later sync while it is still empty, and is not part of the
three-way merge. A deal imported years after it was created is not "new"; a
deal without a CRM creation date never gets `new_opportunity` (REVNEX's import
time is never used). If a later sync supplies a date within the last 14 days
and the deal is still open, the signal is created then, once.

**Won or lost.** When a deal is won or lost its active AUTOMATIC deal signals
are resolved (`opportunity_closed`); manual signals are never changed.

**History and audit.** Every detection, refresh and automatic resolution is in
the signal's history (`detected`, `refreshed`, `auto_resolved` with a reason
code); automatic changes write no audit events. Evidence holds only ids,
timestamps, counts, decimal amounts and currency codes: never activity
titles, descriptions, names or CRM payloads.

**Limitations.** Verified with mocked CRMs only (field names `createdate`,
`CreatedDate`, `hs_lastmodifieddate`, `SystemModstamp` follow the providers'
documentation; if an account does not send them, signals are skipped, never
invented). HubSpot probabilities are not imported, so HubSpot deals never
create probability signals. Two CRM edits within the same version timestamp
(HubSpot: same millisecond) count as one.
