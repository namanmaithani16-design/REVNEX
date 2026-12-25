# REVNEX Integrations (Sprint 3, completed in 3.2)

REVNEX imports CRM data from **HubSpot** and **Salesforce** into its own companies, contacts and leads, in the background, per organization, without ever overwriting edits made in REVNEX.

> **What has been verified:** every connector code path runs against **mocked** provider APIs in the automated tests (`backend/tests/fake_crm.py`), including synthetic Salesforce Outbound Messages. No live HubSpot or Salesforce account has been connected yet. Doing that needs developer apps you create yourself (below, and section 9 for the exact checklist).

---

## 1. How it fits together

```
 Browser ──▶ REVNEX API ──(1) create OAuth state──▶ PostgreSQL
    │                         (hash only, user+org bound, 10 min, single use)
    ▼
 HubSpot / Salesforce consent screen
    │ redirect with ?code&state
    ▼
 /integrations/oauth/callback (REVNEX page) ──(2) POST code+state with the user's session──▶ API
                                                   │ verify state, exchange code (+PKCE),
                                                   │ identify the account, ENCRYPT tokens
                                                   ▼
                                          integration_connections / integration_credentials

 "Sync now" ──▶ API: insert sync_jobs row (pending) ──▶ Redis stream ("job X of org Y is ready")
                                                            │
                                     worker (python -m app.worker)
                                                            │ verify job IN org Y (RLS)
                                                            │ per-connection lock, claim job
                                                            ▼
             provider adapter (HubSpot / Salesforce)  ──pages──▶  ingestion engine
             (OAuth, paging, rate limits, errors)               (validate, dedupe, merge)
                                                            ▼
                         companies / contacts / leads + external_record_mappings
                         opportunities (deals, Sprint 4A-2) + their mappings
                         sync_jobs counters, sync_cursors, integration_events
```

### Code map (`backend/app/modules/integrations/`)

| File | Responsibility |
|---|---|
| `providers/base.py` | The provider interface + neutral types (`TokenSet`, `ExternalRecord`, `RecordPage`, `ProviderError`) |
| `providers/hubspot.py`, `providers/salesforce.py` | Everything provider-specific: URLs, field names, query language, error mapping |
| `providers/registry.py` | Resolve a provider by key (`hubspot`, `salesforce`); shared HTTP client |
| `crypto.py` | AES-256-GCM credential encryption with key versions |
| `credentials.py` | Store / decrypt tokens; refresh under a row lock |
| `service.py`, `router.py`, `schemas.py` | API: connect, callback, list, test, sync, jobs, events, objects, disconnect |
| `jobs.py` | Create sync jobs (duplicate protection), publish to Redis, back-off |
| `sync.py` | Execute one job: verify tenant, lock, page through the provider, ingest, retry/fail |
| `ingestion.py` | Provider-neutral validation, deduplication and merge rules |
| `queue.py` | Redis stream (consumer group) + per-connection lock |
| `worker.py`, `app/worker.py` | The worker process: consumers + sweeper |
| `webhooks.py` | HubSpot signature verification; Salesforce Outbound Message parsing (secret URL + org check); routing, de-duplication, queueing |

**Adding a connector** (e.g. Pipedrive): implement `IntegrationProvider` in `providers/pipedrive.py` (return records in the neutral shape), register it in `build_registry`, and add the provider to the frontend label map. The OAuth service, worker, ingestion and UI need no changes.

---

## 2. Security model

| Control | How |
|---|---|
| Tenant isolation | Every endpoint requires `X-Organization-ID` + active membership + permission; all 9 integration tables have `organization_id`, composite FKs to their connection, **forced Row-Level Security**; the worker and webhooks run under the same RLS |
| Who can do what | `integrations:read` (all members), `integrations:sync` (manager+), `integrations:manage` = connect/disconnect/schedule (admin+) |
| OAuth state | 256-bit random, stored as SHA-256 hash, bound to organization + **user** + provider, 10-minute expiry, single use (burned before the code exchange). RLS also restricts states to their user |
| Callback | The provider redirects to a REVNEX *page*, which POSTs code + state **with the user's session**: a leaked callback URL is useless to anyone else, and the organization never comes from the redirect |
| Redirect URI | Fixed server-side (`INTEGRATION_OAUTH_REDIRECT_URL`), HTTPS required except `localhost` in development; never taken from the client |
| PKCE | Salesforce: S256, verifier stored encrypted. HubSpot: its OAuth docs do not describe PKCE, so it is not used (the code still needs the client secret and the bound state) |
| Token storage | AES-256-GCM; associated data binds ciphertext to its connection and field; key version stored per row; no plaintext fallback |
| Token exposure | No API response, log line, audit entry or error message contains a token; `TokenSet`/`ConnectionAccess` reprs hide them; provider error *texts* are never stored (only status + provider error code) |
| Outbound requests | Redirects are not followed; Salesforce `instance_url` and continuation URLs must be Salesforce HTTPS hosts; login URL is allow-listed |
| Webhooks (HubSpot) | v3 HMAC signature, 5-minute timestamp window, constant-time compare, per-event de-duplication, routing by the *verified* account id only |
| Webhooks (Salesforce) | Outbound Messages are unsigned, so: a per-connection **secret endpoint URL** (256-bit, shown once, only its SHA-256 hash stored, rotatable), the message's `OrganizationId` must be the connected org, per-notification de-duplication, and the message is only a *signal*: data is always fetched with REVNEX's own OAuth credentials (section 6a) |
| Logs | The request log redacts the secret segment of `/webhooks/salesforce/<secret>`; nginx does not access-log `/api/v1/webhooks/`; the HTTP client library's per-request URL logging is turned off |
| Cross-tenant lookups | Only narrow `SECURITY DEFINER` functions, returning identifiers only: three for integrations, plus `revnex_engagement_candidates` for the daily engagement refresh that the same sweeper runs (Sprint 4C; see `docs/database-design.md` and `docs/engagement.md`) |
| Rate limiting | Connect/callback 20 per 10 min per user; sync 60/hour per organization; test 10/min per connection; endpoint creation 10 per 10 min per user; webhooks 600/min per IP |
| Audit | `integration.connect_started`, `integration.connected`, `integration.updated`, `integration.disconnected`, `integration.sync_requested`, `integration.webhook_endpoint_created`, `integration.webhook_endpoint_disabled` |

---

## 3. Data mapping and conflict rules

| Provider object | REVNEX | Key fields |
|---|---|---|
| HubSpot company / Salesforce Account | Company | name, domain (from `domain` or website), website, industry, employee count, country (only if a 2-letter ISO code), description |
| HubSpot contact / Salesforce Contact | Contact | first/last name, email, phone, job title, company link (HubSpot `associatedcompanyid`, Salesforce `AccountId`) |
| Salesforce Lead (unconverted only) | Lead | names, email, phone, title, company name; created with source `import`, status `new` |
| HubSpot deal / Salesforce Opportunity | **Opportunity** (Sprint 4A-2; section 3a) | name, amount + currency, stage, pipeline, outcome (open/won/lost), close dates, probability (Salesforce only), linked company (and contact for HubSpot). Never turned into a lead. Legacy Sprint 3 staged copies stay in `external_objects` |

**Rules**
1. **Identity:** each external record maps to exactly one REVNEX record (`external_record_mappings`, unique per connection + object type + external id). Re-running a sync never duplicates.
2. **New record, possible duplicate:** matched only by a *strong* identifier: company **domain**, contact/lead **email**. A match is *linked*: only its **empty** fields are filled. A name alone never links records.
3. **Already linked:** a three-way merge per field. `synced_values` remembers what the integration last wrote. If REVNEX still holds that value, the new external value is applied; if someone edited it in REVNEX, **the REVNEX value wins** and the sync counts a *conflict* ("kept"). Once both sides hold the same value again, the CRM manages the field again (exceptions: links, rule 9, and *Known limitations* below). A field the CRM sent **empty** is cleared; a field it did **not send**, or sent **unusable** (dropped by validation), keeps the REVNEX value. A version older than the one already applied is ignored (`stale_update`).
4. **Fields REVNEX owns** (lifecycle stage, owner, notes, lead status after creation) are never touched.
5. **Deleted in REVNEX:** not re-created (counted as skipped).
6. **Two external records claim one REVNEX record** (e.g. two HubSpot companies with the same domain): the second is *failed* with `duplicate_in_source`, for review.
7. **Data quality:** the API's own validation schemas are used. Missing required names → *skipped*; malformed email → *failed*; an invalid optional field (e.g. an unparseable phone) is dropped and noted. Summaries list reasons and **external ids**, never values.
8. **Isolation of failures:** each record is applied in its own SAVEPOINT; progress is committed page by page. Characters PostgreSQL cannot store (NUL, broken Unicode) are removed only from free text (names, job title, description, industry, deal stage) and noted (`removed_characters:<field>`). Amounts, currencies, emails, ids, links and all other structured fields are never repaired, because the result could be a different valid value: such a value is rejected like any other invalid one, and REVNEX keeps the amount, currency or link it has. A value the database still refuses fails only its record (`invalid:refused_by_database`). Lost connections, timeouts and deadlocks are never treated as bad data: the job fails and is retried (N7-03.1).
9. **Links (N7-02.1, N7-02.2):** the company of contacts and deals, and the contact of deals. If the CRM says a record belongs to a company or contact REVNEX does not have, the link is set to **empty**. The old link would be wrong, so it is not kept. If the CRM says there is **none** (any more), the link is cleared too.
   * **Reported:** the summary of a finished job shows `association_pending:company` / `:contact` (not in REVNEX) or `association_deleted_in_revnex:company` / `:contact` (someone deleted it in REVNEX), with the CRM record ids. The connection's activity also gets a `sync.company_links_missing` or `sync.contact_links_missing` warning that says what to do (at most one per page and reason). The warning is saved in the **same transaction** as the records, so it is kept even if the job fails later, and a retry does not repeat it.
   * **Restored:** the CRM id is remembered in the mapping (`synced_values.pending_company_external_id` / `pending_contact_external_id`). A company or contact sync that has read all its pages then links the waiting records whose company or contact now exists, for this connection and organization only. So any sync order ends with the same links.
   * **One failure does not stop the others:** a link that cannot be restored is reported as `link_restore_failed:company` / `:contact`, keeps waiting and is tried again after the next company or contact sync. It never holds the cursor.
   * **Not restored while the record is rejected:** a company or contact that is skipped (`missing:...`) or failed (`duplicate_in_source`, rule 6) is not in REVNEX. Correct it in the CRM, or choose another one in REVNEX.
   * **User choices win:** a company or contact someone picked in REVNEX that differs from what the sync last wrote is not replaced or cleared by a sync, **even after the CRM names the same one**. Unlike other fields (rule 3), such a link is not handed back to the CRM, so later CRM changes to it are not followed. A link a user **removed** stays empty.
   * **Limits of that protection:** REVNEX recognizes a choice only because it differs from what the sync last wrote. Picking the record the sync already set, or changing a link and then switching **back** to it, looks exactly like the CRM's own link: the CRM can change or clear it.
   * **The chosen record is deleted in REVNEX:** the choice is gone with it, so the link follows the CRM again from the next time the record is read. Exception: if the sync had set a different link before and never read the record between the choice and the deletion, the empty link looks like one a user removed and stays empty. Pick a record in REVNEX then.
   * A record deleted in REVNEX is not re-created (rule 5). If the CRM still names it, the link stays empty and is reported, until the CRM names another one or a user picks one.
   * Records synced before N7-02.1 (contacts of deals: before N7-02.2) have no remembered id: run one full sync of contacts and deals to pick them up.
10. **Email or domain already used (N7-02.2):** if the CRM changes a contact's email or a company's domain to one that **another** REVNEX record holds, that value is not applied and is reported as `duplicate_value:email` / `duplicate_value:domain`. The rest of the record is updated and the cursor moves on. If the other record gives the value up later in the same page, it is applied. Otherwise resolve the duplicate, then change the record in the CRM again or run a full sync.

Known data gaps (by design, not guessed): HubSpot contacts without first **and** last name are skipped (REVNEX requires both); free-text countries ("United States") are not translated: they are reported as `dropped_invalid:country` and REVNEX keeps the country it has (empty on a new company), which can be out of date until the CRM sends a 2-letter code; Salesforce Lead *status* values are org-specific picklists and are not mapped.

**Known limitations (deferred):**
* If a user picks a company (or a deal's contact) for a record that has **none** in the CRM, the user's choice is kept, but every re-read counts one more conflict.
* If a user removes a company or contact link and that company or contact is later deleted in REVNEX, the sync can no longer tell the choice from the deletion: the CRM's next one is linked again.
* Two records that swap their emails (or domains) in the CRM both keep the old value and are reported: neither can go first.
* A field the sync never wrote (empty at import, then filled in by a user) stays the user's, even if the CRM later sends the same value.
* HubSpot shows changes in search only after "a few moments". A sync started by a notification can be too early to see that change; it is then read by the next sync (N7-03.1 relies on the delay being under 5 minutes).
* HubSpot's search `total` is shown in its examples but not described. If it is missing, large groups with one modification time are read by a full sync instead.
* Clearing a HubSpot company or contact field relies on HubSpot returning the empty property as `null` (not yet verified with a real portal).

### 3a. CRM deals → opportunities (Sprint 4A-2)

Every HubSpot deal and Salesforce Opportunity becomes one **CRM-sourced REVNEX opportunity** (`source = hubspot|salesforce`, `integration_connection_id` set). Its identity is the existing mapping row in `external_record_mappings` (organization, connection, provider, object type `deal`, external id → opportunity id), unique per organization + connection + external id. The opportunity and its mapping are written in the **same SAVEPOINT**, so one never exists without the other; a concurrent duplicate insert fails that record only and is retried (cursor hold, section 4).

**Field mapping**

| REVNEX | HubSpot deal property | Salesforce Opportunity field |
|---|---|---|
| `name` | `dealname` | `Name` |
| `amount` (exact Decimal) | `amount` | `Amount` (JSON parsed with `Decimal`, never float) |
| `currency` | `deal_currency_code` (only in multi-currency accounts) | `CurrencyIsoCode` (queried only if a describe call shows the org has it) |
| `stage` (label) | `dealstage` (the stage's internal id) | `StageName` |
| `pipeline` (label) | `pipeline` | – |
| `status` (outcome) | `hs_is_closed_won`, `hs_is_closed_lost`, `hs_is_closed` | `IsWon`, `IsClosed` |
| `expected_close_date` / `actual_close_date` | `closedate` | `CloseDate` |
| `probability` | **not mapped** (scale undocumented) → `NULL`, reported `probability_unknown` | `Probability` (0–100) |
| `company_id` | the **primary** associated company, else the lowest id | `AccountId` |
| `contact_id` | the associated contact with the lowest id | **not mapped** (no verified field; deferred) |
| `owner_user_id` | **never mapped** (`NULL`) | **never mapped** (`NULL`) |

**Outcome (status).** Only the CRM's outcome flags decide it, never a stage name: won if *closed-won* is true; lost if *closed-lost* is true, or closed and not won; open if not closed (or neither won nor lost). If the flags are missing or do not decide it, the job reports `outcome_unknown`: a new deal starts **open**, an existing deal keeps its status and close date (a won or lost deal is only re-opened when the CRM clearly says it is open). *The HubSpot internal names `hs_is_closed_won` / `hs_is_closed_lost` / `hs_is_closed` are NOT confirmed against the docs* (HubSpot's help pages show only the labels "Is Closed Won" / "Is closed lost"); HubSpot ignores requested properties that do not exist, so a wrong name cannot break the sync, it only produces `outcome_unknown`.

**Close dates.** Both CRMs have ONE close date (HubSpot: "the day the deal is expected to close, or was closed"). REVNEX applies its own rule: while the deal is open it is the `expected_close_date`; once closed it becomes the `actual_close_date` and the last expected date is kept. REVNEX never invents a second date. If the CRM sends no close date or an unusable one (`dropped_invalid:close_date`), a closed deal keeps the date it has; one that closes without a usable date has none. A close date sent **empty** is cleared.

**Currency.** Never assumed (no USD/INR default) and never converted. An amount without a currency (single-currency HubSpot portals, Salesforce orgs without `CurrencyIsoCode`) is **kept** with `currency = NULL` and reported `currency_unknown`; such amounts must be excluded from every revenue total (no revenue aggregation exists yet; Sprint 4D must apply this rule). If the CRM sent a currency before and now sends none (or an invalid one), the known amount **and** currency are kept, and a changed amount is reported as `amount_kept:currency_missing` or `amount_kept:currency_invalid`, because its currency is unknown. The same applies when a user filled in the currency and the CRM then sends an **invalid** code: the CRM amount is not stored in the user's currency. A kept amount is applied when the deal is next read with a valid currency that matches the one in REVNEX (or, if no user changed the currency, with any valid one). In REVNEX, a deal without a currency can be edited normally; only changing its amount or currency requires both. Invalid currency codes are dropped (`dropped_invalid:currency`); amounts with more than 2 decimals, negative or too large are dropped (`dropped_invalid:amount`), the rest of the deal is still imported.

**Owner.** CRM users are not REVNEX users: `owner_user_id` stays `NULL`. REVNEX never guesses an identity by email or external id.

**Conflict rules for opportunities** (extends the three-way merge of section 3):

1. Only opportunities created by **this connection's** sync are ever updated, reached through their mapping. Manual opportunities are never linked, matched (not even by an identical name) or modified.
2. **Field groups:** `status` + `actual_close_date`, and `amount` + `currency`, are merged as groups. If a user edited either field of a group in REVNEX, the whole group keeps the user's values (one conflict counted), so REVNEX never ends up with e.g. a CRM amount in a currency the CRM contradicts. The group is managed by the CRM again once both sides hold the same values. **Exception:** if a user changed **only the currency**, the CRM's amount changes still arrive while the CRM sends that same currency, or has never sent a valid one (missing or empty, not an invalid code). If the CRM sends a different currency, the user's values are kept as a conflict, and REVNEX remembers the CRM's currency: a later amount without a currency is then not applied either.
3. **Missing vs cleared:** a field the CRM did not return (property not defined in that account, or a link HubSpot could not report) is left alone; a field returned empty is cleared (unless edited in REVNEX).
4. **Out of order:** an update whose CRM modification time is older than the one already applied is ignored (`stale_update`). Records without a timestamp are applied.
5. **Deleted in REVNEX:** not re-created (`deleted_in_revnex`).
6. **Associations** are resolved only through this connection's company/contact mappings and only to records that still exist in the organization; nothing is created as a side effect. An unresolved company or contact follows rule 9 of section 3 (emptied, reported, restored). Within one sync request companies and contacts are synced before deals.
7. **Creation time and buying signals (Sprint 4D-3):** HubSpot `createdate` and Salesforce `CreatedDate` are mapped to `external_created_at`, filled once (on import or a later sync while empty; never part of the merge; conflicting later values are ignored and noted as `created_at_conflict_ignored`). The existing opportunity row is locked during the merge so a CRM change and a REVNEX edit never overwrite each other, and `change_revision` counts every applied field change (filling in the creation time alone does not count). Buying-signal detection runs inside each record's savepoint; the record version is HubSpot `hs_lastmodifieddate` (falling back to the record's `updatedAt`) or Salesforce `SystemModstamp`; a transition without any version is skipped and noted as `signal_skipped:no_provider_version` (CRM record id only). See [signals.md](signals.md) section 10.

**HubSpot deal links (N7-02.2).** Every page of deals, full **and** incremental, is followed by one batch request for companies and one for contacts (`POST /crm/associations/2026-09/deals/{companies|contacts}/batch/read`), because search results carry no associations.

| HubSpot's answer | What REVNEX does |
|---|---|
| Linked records | Uses the primary company, or the lowest id |
| Confirmed none: the error `NO_ASSOCIATIONS_FOUND` for that deal, or an empty list in an answer that is `COMPLETE` and has no unexplained error | Clears the link, unless a user chose it |
| The whole request fails | Stores nothing of that page; the job retries it. Missing permission fails the job, as for every other request |
| An error for some deals, no answer for them, or an answer that is canceled, incomplete or malformed | Asks once more, then **keeps** their links and reports `association_unknown:company` / `:contact`. After an *error*, the next syncs read the deal again for 24 hours after its last change, so it cannot hold the cursor forever. After that, run a full sync |

*Not verified with a real portal:* how HubSpot reports deals without associations and partial errors (its guide does not describe either), the permission this endpoint needs, and whether changing **only** an association updates the deal's modification date. If it does not, that change arrives with the deal's next change or a full sync.

**Legacy staged deals.** Deals staged in `external_objects` by Sprint 3 are **kept**. The first deal sync of such a connection runs as one full read, so they are rebuilt as opportunities from fresh CRM data (not from the incomplete staged copy); a marker on the connection (`staged_deals_rebuilt_at`) makes this happen once, and the activity log records `sync.staged_deals_rebuilt`. Counters count a rebuilt deal once.

**Not propagated (by design, documented):** deals archived or deleted in the CRM (listed with `archived=false` only) and CRM owner changes.

**Audit.** No audit event per imported record (the audit log is the security/admin log). Each sync job keeps its counters (created / updated / unchanged / skipped / failed / conflicts) and a sanitized summary (reason codes + external ids, never values), and writes `sync.completed` to `integration_events`.

---

## 4. Background sync

* **Start the worker:** `cd backend; python -m app.worker` (Docker: the `worker` service). It needs `REDIS_URL` and uses the restricted `revnex_app` role.
* **Sync types:** *Full* (list everything) or *Incremental* (records modified at/after the stored cursor; the boundary record is re-read harmlessly). Full syncs set the cursor too.
* **Cursor safety (Sprint 4A-2):** a record that fails for a *retryable* reason (a database conflict, e.g. a concurrent insert) holds the cursor at its modification time, so the next incremental sync reads it again (a failure without a timestamp keeps the cursor where it was). Permanently invalid records (bad data) are reported and do **not** hold the cursor, so they cannot block synchronization forever.
* **Cursor overlap:** the cursor never moves past "job start − 5 minutes", so a record edited in the CRM *while* a sync was paging is read again by the next incremental sync (re-reading is idempotent; missing an edit is not).
* **HubSpot paging while records change (N7-03.1):** HubSpot pages a search by position, so an edited record can push another one out of sight. REVNEX therefore continues from the newest *time* on each page. Changes of the last 5 minutes are read separately; the cursor never passes them, so the next sync reads them again. If more records share one modification time than fit on a page, their number (`total`) must stay the same while they are read. If that cannot be shown, or there are more than 10,000 of them, the job continues as a full read. Only documented search features are used: HubSpot does not describe filtering or sorting by record id.
* **Incomplete Salesforce answers (N7-03.1):** no records list, unreadable JSON, or "not done" without a next link is `incomplete_response`: retried, and the cursor does not move.
* **Notifications during a running sync (N7-03.1):** that sync may already have read past the changed record, so the notification stays `received` and the sweeper hands it out again (it can take about `SYNC_LEASE_SECONDS`). Of many notifications for one object type only the earliest waits. HubSpot's `eventId` is not unique, so a duplicate is a notification that is the same in everything but `attemptNumber`.
* **Triggers:** manual (UI/API), scheduled (`sync_interval_minutes`: hourly/6-hourly/daily, created by the sweeper), webhook (HubSpot webhook or Salesforce Outbound Message → coalesced incremental sync of that object type).
* **Duplicate protection:** one pending/running job per connection + object type (database index).
* **Concurrency:** a Redis lock allows one running job per connection (also keeps token refresh and provider rate limits sane). The lock's owner token is unique per job run, and it is only released or extended by its owner.
* **Retries:** rate limits, provider outages, timeouts and unexpected errors are retried with exponential back-off + jitter (`SYNC_RETRY_BASE_SECONDS` × 2^(attempt−1), capped at `SYNC_RETRY_MAX_SECONDS`, never sooner than the provider's `Retry-After`), up to `SYNC_MAX_ATTEMPTS`. Revoked access, missing permissions and bad configuration fail immediately.
* **Crash recovery:** while a job runs, a background heartbeat (every `SYNC_LEASE_SECONDS` / 3, independent of slow provider calls) refreshes `heartbeat_at` and extends the lock. If a worker dies, the sweeper finds the stale heartbeat (older than `SYNC_LEASE_SECONDS`) and re-queues the job (or fails it when out of attempts). Unacknowledged stream messages are reclaimed.
* **Shutdown:** Ctrl+C / SIGTERM stops taking new work, lets running jobs finish for `WORKER_SHUTDOWN_GRACE_SECONDS`, then hands them back to the queue.
* **Timeouts:** `SYNC_JOB_TIMEOUT_SECONDS` per job (retryable), `INTEGRATION_HTTP_TIMEOUT_SECONDS` per provider call.
* **Token refresh:** before expiry (HubSpot reports `expires_in`) or after a 401 (Salesforce), exactly once, under a database row lock so parallel workers do not refresh twice (the locked read re-loads the row from the database, so a token another worker just refreshed is seen and reused). A failed refresh marks the connection **Reconnect needed**.
* **Cancel:** pending jobs are cancelled immediately; running jobs stop after the current page.

---

## 5. Setting up a HubSpot app (you do this; REVNEX never registers apps)

1. Create a free developer account at <https://developers.hubspot.com/> and create an app (public app / OAuth).
2. **Redirect URL:** exactly `http://localhost:5173/integrations/oauth/callback` for local development (or your HTTPS URL + `/integrations/oauth/callback`).
3. **Scopes:** `oauth`, `crm.objects.companies.read`, `crm.objects.contacts.read`, `crm.objects.deals.read`.
4. Copy the **Client ID** and **Client secret** into `backend\.env` (`HUBSPOT_CLIENT_ID`, `HUBSPOT_CLIENT_SECRET`) and, for Docker, the root `.env`. Restart the API.
5. Test with a free HubSpot test account (developer accounts can create test portals).
6. **Webhooks (optional):** in the app's webhook settings set the target URL to your **public HTTPS** API URL + `/api/v1/webhooks/hubspot` (localhost cannot receive webhooks; use a tunnel for testing) and put exactly that URL in `HUBSPOT_WEBHOOK_TARGET_URL`. Subscribe to `contact.*`, `company.*`, `deal.*` change events.

API endpoints used (HubSpot docs, checked 2026-11-28): `https://app.hubspot.com/oauth/authorize`; `POST https://api.hubapi.com/oauth/2026-09/token` (+ `/introspect`, `/revoke`; 2026-09 is HubSpot's current OAuth API version, same form parameters as 2026-03, and the refresh response includes `refresh_token` and `expires_in`; the v1 endpoints are deprecated, with removal announced for 2027-02-16); `GET /crm/v3/objects/{companies|contacts|deals}`; `POST /crm/associations/2026-09/deals/{companies|contacts}/batch/read` (up to 1,000 deals; checked 2026-12-25); `POST /crm/v3/objects/{type}/search` (up to 200 per page, 10,000 results per query, `after` sent as an integer). Public apps are limited to 110 requests / 10 s per account and search to 5 requests / s.

**API versions (re-checked 2026-11-28):** since 2026-03-30 HubSpot publishes date-versioned APIs; the current search guide shows `/crm/objects/2026-09/{object}/search`. HubSpot's versioning guide states that the legacy v1–v4 paths "are still supported and available at their previous URLs", so REVNEX keeps the v3 CRM paths for now. No v3 sunset date was found. Moving to the date-versioned paths is a follow-up, to be done with a live test account.

**Webhook endpoint limits:** bodies over 1 MB are refused with `413` before they are read in full; the signature is computed over the configured `HUBSPOT_WEBHOOK_TARGET_URL` (never the `Host` header), with HubSpot's documented URL-decoding of `: / ? @ ! $ ' ( ) * , ;`.

## 6. Setting up a Salesforce connected app / external client app

1. Use a free **Developer Edition** org (<https://developer.salesforce.com/signup>).
2. In Setup, create an **External Client App** (or Connected App) with OAuth enabled:
   * Callback URL: `http://localhost:5173/integrations/oauth/callback`
   * Scopes: **Manage user data via APIs (`api`)** and **Perform requests at any time (`refresh_token`, `offline_access`)**
   * **Require PKCE**: on (REVNEX always sends S256 PKCE); require a secret for the web server flow.
3. Copy the consumer key/secret into `SALESFORCE_CLIENT_ID` / `SALESFORCE_CLIENT_SECRET`. Use `SALESFORCE_LOGIN_URL=https://test.salesforce.com` for sandboxes or your My Domain URL.
4. The connecting user needs read access to Account, Contact, Lead, Opportunity and Organization, and API access.

REVNEX uses REST API version `SALESFORCE_API_VERSION` (default `v66.0`, Spring '26; the Salesforce documentation pages refused automated access during the 2026-11-28 review, so re-check the latest version and the token response fields against a Developer Edition org) and SOQL queries ordered by `SystemModstamp`; continuation via `nextRecordsUrl`. An org that has used its daily API allocation returns `REQUEST_LIMIT_EXCEEDED`, and the job retries later.

### 6a. Salesforce change notifications (Outbound Messages, optional)

Salesforce can call an HTTPS endpoint when a record changes: an **Outbound Message**, sent by a record-triggered **Flow** (or a legacy workflow rule) as a SOAP 1.1 `POST`. REVNEX uses it as a *"something changed"* signal:

```
Salesforce Flow ──Outbound Message (SOAP)──▶ POST /api/v1/webhooks/salesforce/<secret>
                                                │ 1. secret → connection (hash lookup, SECURITY DEFINER, ids only)
                                                │ 2. parse SOAP (DTDs refused); OrganizationId must match
                                                │ 3. store each Notification Id once (replay protection)
                                                ▼ 4. answer <Ack>true</Ack> (also for duplicates)
                                   worker: webhook event ──▶ coalesced incremental sync (own OAuth token)
```

**Why a secret URL (and not a signature)?** Outbound Messages carry no signature header that REVNEX could verify, so REVNEX does not trust the message itself:

* the URL contains a per-connection 256-bit secret. It is shown **once** when an admin creates it; only its SHA-256 hash is stored. *Replace URL* rotates it (the old URL stops working at once); *Turn off* and *Disconnect* disable it;
* `OrganizationId` in the message must be the Salesforce org the connection was authorized for (15/18-character ids compared on their 15-character form);
* field values in the message are **ignored**: the worker runs a normal incremental sync with REVNEX's own OAuth credentials. A forged or altered message can at most cause one extra sync; it cannot inject data;
* each `Notification/Id` is stored once per connection, so Salesforce's re-deliveries are acknowledged and dropped;
* `SessionId` is never stored or logged. Leave **Send Session ID** unchecked anyway;
* bodies over 1 MB, documents with a DTD/entity declaration, non-SOAP bodies and more than 100 notifications are refused.

**Setup** (needs a public HTTPS URL that reaches the API; localhost cannot receive it; use a tunnel for testing):

1. Set `SALESFORCE_WEBHOOK_BASE_URL` to the public URL of `/api/v1/webhooks/salesforce`, e.g. `https://api.example.com/api/v1/webhooks/salesforce`, and restart the API.
2. In REVNEX, open the Salesforce connection → **Change notifications** → **Create notification URL** (admins only). Copy the URL: it is shown once.
3. In Salesforce Setup, create an **Outbound Message** for each object you want (Account, Contact, Lead, Opportunity): Endpoint URL = the copied URL; fields: `Id` is enough (other fields are ignored); **Send Session ID: off**.
4. Create a **record-triggered Flow** (on create and update) for each object that sends that Outbound Message. Activate it.
5. Change a record: the connection's activity log shows *"Change notification queued a company sync"*, followed by the sync.

Other object types are acknowledged and ignored. If notifications are turned off in REVNEX, deactivate the Flow too, otherwise Salesforce keeps retrying the refused messages.

> **Verification status.** The message format (namespace `http://soap.sforce.com/2005/09/outbound`, `OrganizationId`, `Notification/Id`, `sObject` with `xsi:type`, the `<Ack>true</Ack>` response) and the facts that Outbound Messages are unsigned and re-delivered until acknowledged are based on Salesforce's Outbound Messaging documentation as known before this sprint. The official pages **refused automated access** during Sprint 3.2 (HTTP 403), so they could not be re-checked, and REVNEX's security does not depend on them. The tests use **synthetic** messages (`tests/fake_crm.py`). Confirm with a real Developer Edition org (section 9) before relying on it in production.

*Not used:* Change Data Capture / Pub/Sub API. It is a long-lived gRPC subscription, not an HTTP webhook, and would need a separate always-on subscriber. *Without* Outbound Messages, Salesforce changes arrive with the next scheduled (hourly at most) or manual sync, and every scheduled sync uses API calls from the org's daily allocation.

---

## 7. Configuration

| Variable | Required | Meaning |
|---|---|---|
| `INTEGRATION_ENCRYPTION_KEYS` | **yes** (to connect anything) | `v1:<key>[,v2:<key>]`; generate with `python -m app.modules.integrations.keys`. Must differ from `JWT_SECRET_KEY` |
| `INTEGRATION_ENCRYPTION_ACTIVE_KEY` | no | Version used for new encryptions (default: highest listed) |
| `INTEGRATION_OAUTH_REDIRECT_URL` | no | Default `FRONTEND_BASE_URL/integrations/oauth/callback` |
| `HUBSPOT_CLIENT_ID` / `_SECRET` / `_SCOPES` / `_WEBHOOK_TARGET_URL` | per provider | See section 5 |
| `SALESFORCE_CLIENT_ID` / `_SECRET` / `_LOGIN_URL` / `_API_VERSION` / `_SCOPES` | per provider | See section 6 |
| `SALESFORCE_WEBHOOK_BASE_URL` | no | Public HTTPS URL of `/api/v1/webhooks/salesforce` (section 6a). Empty = change notifications off |
| `SYNC_PAGE_SIZE`, `SYNC_JOB_TIMEOUT_SECONDS`, `SYNC_MAX_ATTEMPTS`, `SYNC_RETRY_BASE_SECONDS`, `SYNC_RETRY_MAX_SECONDS`, `SYNC_LEASE_SECONDS` | no | Worker behaviour (section 4) |
| `WORKER_CONCURRENCY`, `WORKER_POLL_SECONDS`, `WORKER_SHUTDOWN_GRACE_SECONDS` | no | Worker process |

**Key rotation:** add `v2:<new key>` to the list and set `INTEGRATION_ENCRYPTION_ACTIVE_KEY=v2`. New and refreshed credentials use v2; older rows stay readable and are re-encrypted the next time they are used. Remove v1 only after every connection has synced since.

---

## 8. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Provider card says **Setup required** | Client id/secret or encryption key missing | Section 5/6/7, then restart the API |
| `503 integration_not_configured` on Sync | No Redis configured for the API | Set `REDIS_URL` and start the worker |
| Sync stays **Queued** | Worker not running | `python -m app.worker` (or the Docker `worker` service) |
| `400 invalid_oauth_state` after consent | Flow older than 10 minutes, finished by another user/organization, or reused | Click Connect again |
| `502 provider_authorization_failed` | Wrong redirect URL, secret, scopes or an expired code | Check the app settings match section 5/6 exactly |
| Connection shows **Reconnect needed** | Access revoked/uninstalled at the provider or refresh token expired | Connect the same account again (mappings are kept, nothing is duplicated) |
| Job retrying with `rate_limited` | Provider limit reached | Nothing: it retries after the provider's delay |
| Many contacts **skipped** with `missing:first_name,last_name` | The CRM has contacts without names | Add names in the CRM, or accept that REVNEX requires them |
| `401 invalid_signature` on webhooks | `HUBSPOT_WEBHOOK_TARGET_URL` differs from the URL HubSpot calls, or a wrong client secret | Make them identical |
| *Create notification URL* answers `503` | `SALESFORCE_WEBHOOK_BASE_URL` is not set | Section 6a step 1 |
| Salesforce Outbound Message delivery status shows `401` | URL replaced/turned off, connection disconnected, or the message comes from another Salesforce org | Create a new URL and paste it into the Outbound Message |
| Delivery status shows `400` | Not an Outbound Message (e.g. a test POST from another tool) | Use Salesforce's Outbound Message, not a custom callout |
| Notifications acknowledged but no sync appears | The object is not Account/Contact/Lead/Opportunity, or the worker is not running | Check the activity log; start the worker |

---

## 9. Live verification checklist (needs your accounts; nothing here has been run yet)

Automated tests cover every path with mocked providers. A live check needs credentials only you can create. Never commit them; put them only in the git-ignored `backend\.env` (and the root `.env` for Docker).

| Step | HubSpot | Salesforce |
|---|---|---|
| Account | Free developer account + a **test** portal | Free **Developer Edition** org |
| App | Public app with redirect `http://localhost:5173/integrations/oauth/callback` and the 4 scopes (section 5) | External Client App: same callback, scopes `api` + `refresh_token`, PKCE required (section 6) |
| Variables | `HUBSPOT_CLIENT_ID`, `HUBSPOT_CLIENT_SECRET` | `SALESFORCE_CLIENT_ID`, `SALESFORCE_CLIENT_SECRET` (+ `SALESFORCE_LOGIN_URL` for My Domain / sandbox) |
| Always needed | `INTEGRATION_ENCRYPTION_KEYS` (already set locally), Redis + the worker | same |
| Webhooks (optional) | Public HTTPS URL (tunnel) in the app + `HUBSPOT_WEBHOOK_TARGET_URL` | Public HTTPS URL in `SALESFORCE_WEBHOOK_BASE_URL` + Outbound Message + Flow (section 6a) |

Then: restart the API and worker → Integrations → **Connect** → approve → **Test** → **Full sync** → edit a record in the CRM → **Sync changes** (or wait for the notification) → check the companies/contacts pages and the sync history.
