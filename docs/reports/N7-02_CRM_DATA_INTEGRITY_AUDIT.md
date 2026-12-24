# N7-02: CRM Data Integrity Audit

| | |
|---|---|
| Date | 2026-12-24 |
| Baseline | `main` at `2e9989f`, clean working tree |
| Type | Read-only investigation. Nothing in this report has been implemented |
| Scope | Currency, HubSpot probability, CRM deletions, contact-company links, CRM activities |

**How each finding was checked**

- **Confirmed (reproduced):** the real REVNEX function was called in memory with made-up data and showed the problem. No database, Redis or network was used.
- **Confirmed (code):** the code path allows only this result, but it was not run end to end.
- **Partially confirmed:** the mechanism is in the code, but how often it happens, or part of the effect, is unproven.
- **Unverified:** depends on how a real HubSpot or Salesforce account behaves.

Paths are relative to `backend/app/modules/` unless they start with `backend/`, `frontend/` or `docs/`. "ingestion.py" means `integrations/ingestion.py`.

---

## 1. Executive summary

The sync engine is well built: it is idempotent, tenant-safe, protects user edits and never invents values. The problems are mostly **missing or disconnected data that the user cannot see or repair**, plus a few real defects in the merge logic.

| Area | Verdict | Severity | In one line |
|---|---|---|---|
| 1. Currency | Confirmed | **High** | Deals from single-currency CRMs have no currency, so they are left out of every revenue total |
| 2. HubSpot probability | Confirmed | **High** | Never imported, so weighted pipeline is zero for HubSpot deals |
| 3. CRM deletions | Confirmed | **High** | Nothing deleted in a CRM is ever removed or flagged in REVNEX |
| 4. Associations | Confirmed | **High** | New HubSpot deals get no company link until someone runs a full sync; contact links can be lost without a warning |
| 5. CRM activities | Confirmed (not built) | **Medium** | No calls, emails or meetings are imported, so engagement scores rely on manual logging |

Defects this audit found that were not in the earlier audit:

1. **A stuck sync cursor (A-1).** Deleting a company in REVNEX can make later contacts of that company fail on every sync, forever.
2. **Fixing a currency by hand freezes the deal amount (C-3).** Later CRM amount changes are ignored, even after the CRM and the user agree.
3. **CRM deals without a currency cannot be edited (C-2).** Any API edit is rejected unless a currency is sent with it.
4. **Privacy deletions are not honoured (D-3).** HubSpot's `contact.privacyDeletion` notice only starts a normal sync. The person's data stays.

**Recommended first task:** N7-02.1, "Safe merge and link rules in the ingestion engine". It needs no migration, no CRM account and no product decision, and the later tasks depend on it. See section 11.

---

## 2. Existing implementation

### 2.1 Data flow

```
HubSpot / Salesforce
  -> providers/*.py  fetch_page()         one page of ExternalRecord
  -> sync.py         _execute()           one job per connection and object type
  -> ingestion.py    IngestionEngine      one SAVEPOINT per record
  -> PostgreSQL      companies / contacts / leads / opportunities
                     + external_record_mappings (external id -> REVNEX id + synced_values)
  -> signals, stored priorities (same transaction)
  -> revenue/service.py, intelligence/*   -> frontend Revenue and Command Center
```

### 2.2 Safeguards that already exist (reuse these, do not rebuild)

| Safeguard | Where |
|---|---|
| One mapping per organization, connection, object type and external id | `integrations/models.py:302-308` |
| Three-way merge: user edits are kept | `ingestion.py:454-482` (records), `:665-702` (deals, by field group) |
| Absent vs. cleared values, **for deals only** | `integrations/providers/base.py:103-111` |
| Older deal versions ignored, **deals only** | `ingestion.py:602-609` |
| One bad record never undoes the others | `ingestion.py:273-288` |
| Cursor only moves after success, with a 5-minute overlap | `integrations/sync.py:424-456` |
| One sync per connection; one active job per object | `sync.py:144-157`; `integrations/models.py:218-225` |
| Records deleted in REVNEX are not re-created | `ingestion.py:407-410`, `:591-594` |
| Problems are counted without personal data | `ingestion.py:82-131` |
| Revenue is exact, per currency, never converted | `revenue/service.py:1-17` |
| Webhooks are verified and only trigger a sync; they never write data | `integrations/webhooks.py:378-438` |

### 2.3 Facts that shape the design

- Scheduled and webhook syncs are always **incremental** (`integrations/worker.py:213-221`, `webhooks.py:418-426`). A connection's first sync is full because it has no cursor (`sync.py:345-349`). After that, a full sync happens only when a user asks for one.
- The app role has `SELECT, INSERT, UPDATE` on `external_record_mappings`, but **no `DELETE`** (`backend/alembic/versions/20261128_0004_integrations.py:50`).
- The latest migration is 0014, so new ones start at 0015.

---

## 3. Confirmed findings

### 3.1 Currency

**C-1. Deals without a currency are excluded from every revenue total.** Confirmed (reproduced) | High

- HubSpot sends `deal_currency_code` only in multi-currency accounts (`integrations/providers/hubspot.py:127`). Salesforce has `CurrencyIsoCode` only in multi-currency orgs (`integrations/providers/salesforce.py:386-402`).
- The engine keeps the amount, stores `currency = NULL` and notes `currency_unknown` (`ingestion.py:738-750`).
- `revenue_summary` counts these deals but never sums them (`revenue/service.py:123-128`). By-stage shows no amount (`:225`), and by-company requires a currency (`:243`).
- The UI shows a notice (`frontend/src/components/revenue/RevenuePanel.tsx:63-75`, `frontend/src/components/command-center/RevenueOverview.tsx:22-33`), so the gap is **visible but cannot be fixed there**.
- Value-increase signals and amount-based importance also need a currency (`signals/rules.py:387-394`, `intelligence/rules.py:409-410`).
- Existing tests lock in this behaviour: `test_hubspot_missing_currency_and_outcome_properties_are_reported` and `test_salesforce_opportunities_exact_amounts_and_outcomes`.

**C-2. These deals cannot be edited normally.** Confirmed (reproduced check, code path) | Medium

`update_opportunity` validates the combined result (`opportunities/service.py:208-216`), and `check_consistency` rejects an amount without a currency (`opportunities/schemas.py:97-99`). Changing only the owner or stage of such a deal therefore returns 422.

**C-3. Setting the currency by hand stops all later amount updates.** Confirmed (reproduced) | High

- Amount and currency merge as one group (`ingestion.py:201`). A user who sets USD makes the group "edited in REVNEX", so the CRM's change from 100 to 250 is ignored and counted as a conflict (`:690-694`).
- **It never recovers.** When the CRM later sends exactly the user's values, the code skips without updating `synced_values`, so the next CRM change is still refused. `_merge` has the same pattern for companies, contacts and leads (`:472-475`).
- Keeping the user's value is the documented rule. Staying detached after both sides agree is the defect.

**C-4. Amounts with more than two decimals are dropped.** Confirmed (reproduced) | Low

`10.125` is rejected (`ingestion.py:731-736`). This affects three-decimal currencies such as KWD, and the previous amount stays in place.

**Conversion.** REVNEX has no conversion code and does not need any for N7-02. Neither organizations nor connections have a currency setting (`organizations/models.py`, `integrations/models.py:102-154`).

### 3.2 HubSpot probability

**P-1. Probability is deliberately not mapped.** Confirmed (reproduced) | High

- The code explains that the scale of the deal property was not documented (`hubspot.py:120-123`). Every HubSpot deal stores NULL and notes `probability_unknown` (`ingestion.py:763-765`).
- Weighted pipeline needs both amount and probability (`revenue/service.py:99`, `:109-111`), so HubSpot deals add nothing to it.
- Probability signals cannot fire (`signals/rules.py:375-379`), and closing-soon deals get "Confirm the probability" (`intelligence/rules.py:796-802`), which the UI has no way to do.

**P-2. Missing and invalid values are handled safely.** Confirmed (reproduced) | No defect

| Incoming value | Result |
|---|---|
| Absent | Existing value kept, `probability_unknown` noted |
| Empty | Cleared to NULL |
| `40` | Stored as 40.00 |
| `140` or text | Rejected, existing value kept, `dropped_invalid:probability` noted |
| `0.4` | Stored as **0.40%** |

The last row is the trap: HubSpot stage probabilities use 0.0 to 1.0, so the provider must multiply by 100 before the engine sees them. Salesforce already uses 0 to 100 (`salesforce.py:204-205`).

**P-3. Two related HubSpot gaps.** Stage: confirmed (code). Outcome: unverified | Medium

- `dealstage` is an internal id, not a label (`hubspot.py:128`).
- The closed-won and closed-lost property names are marked "NOT confirmed" (`hubspot.py:103-107`). If they are wrong, closed deals stay open.
- HubSpot's pipelines endpoint may solve labels, probability and outcome together. The code comment says stage probability is documented there.

### 3.3 CRM deletions

**D-1. Deleted CRM records stay active forever.** Confirmed (code) | High

- HubSpot lists only `archived=false` records (`hubspot.py:413-417`), and search returns only what still matches. Salesforce uses the normal query endpoint, with no deleted-record handling (`salesforce.py:428-446`, `:475-479`).
- No code compares the CRM's records with existing mappings, **even in a full sync** (`sync.py:370-416`).
- Neither mappings nor opportunities can record "deleted in the CRM" (`integrations/models.py:322-332`, `opportunities/models.py:108-141`).
- Deleted open deals therefore keep counting in pipeline, priorities and next actions. `docs/integrations.md:142` documents this for deals.

**D-2. Deletion notices arrive, but the useful part is thrown away.** Confirmed (reproduced) | High

`deal.deletion` is recognised as a deal event, but `ParsedEvent` has no record id (`webhooks.py:147-182`) and `WebhookEvent` has no column for one (`integrations/models.py:420-431`). The worker then runs an incremental sync that cannot see the deleted deal.

**D-3. Privacy deletions are not honoured.** Confirmed (reproduced parsing, code path) | High (compliance)

`contact.privacyDeletion` follows the same path, so the contact's name, email and phone remain. Whether this creates a legal duty depends on the customer's situation and needs proper advice.

**D-4. Merged records leave the losing copy behind.** Partially confirmed | Medium

`contact.merge` and similar events are treated as ordinary changes. The losing record's REVNEX copy is never merged or flagged. The exact events and fields HubSpot sends are unverified.

**D-5. Converted Salesforce leads stay open.** Confirmed (code) | Medium

The query uses `IsConverted = false` (`salesforce.py:84-86`), so a converted lead simply stops appearing.

### 3.4 Contact-company associations

**A-1. A deleted company can block the contact cursor permanently.** Confirmed (code; key step reproduced) | High

1. A user deletes a company in REVNEX. Its mapping stays (`companies/service.py:203-253`; the app role cannot delete mappings).
2. A new contact of that company arrives. `_resolve_company` returns the **deleted** company's id without checking that it exists (`ingestion.py:348-352`, reproduced).
3. The insert breaks the foreign key `fk_contacts_company_same_org` (`contacts/models.py:36-38`).
4. The engine treats it as a temporary conflict (`ingestion.py:279-286`), so the cursor never moves past that record (`sync.py:451-454`).

The contact is never imported, and every later contact sync re-reads everything from that point. An existing contact moved to such a company fails the same way. The deal path already does this correctly with `_resolve_existing` (`ingestion.py:812-828`).

**A-2. New HubSpot deals get no company or contact link.** Confirmed (code) | High

- Search results carry no associations, so incremental syncs never set links (`hubspot.py:226-245`, `:436-476`).
- Because scheduled and webhook syncs are always incremental, **every deal created after the first sync stays unlinked until a manual full sync**.
- Nothing records the gap: `association_pending` is noted only when an id was present (`ingestion.py:798-807`).
- Such deals are missing from company revenue and company priorities. This limitation is listed in `docs/roadmap.md`.

**A-3. Contacts lose links when companies arrive late.** Confirmed (reproduced) | High

- An unresolved company is dropped with no note (`ingestion.py:389-396`). An existing link is **cleared** when the contact moves to a company that is not imported yet, and the job reports neither a conflict nor a reason.
- The cursor still moves on, so an unchanged contact is repaired only by a full sync.
- Deals behave differently: they keep the **old** company, which is then wrong (`ingestion.py:804-809`, reproduced).

**A-4. Sync order is not guaranteed.** Partially confirmed (race not reproduced) | Medium

- `SYNC_ORDER` controls publishing only (`integrations/jobs.py:40-46`, `:109-111`). With the default of two consumers (`backend/app/core/config.py:190`), a job that finds the connection busy is delayed 15 seconds (`sync.py:144-157`). A deal job can therefore run before the contact job.
- A failed company job retries later with back-off while contacts carry on (`sync.py:610-614`).
- A webhook starts a job for one object type only, so a new contact can arrive before its new company.

**A-5. Other association gaps**

| Finding | Status | Severity |
|---|---|---|
| Only the first associated company is used, whether or not it is the primary one (`hubspot.py:241-244`) | Confirmed (reproduced) | Medium |
| Salesforce deal contacts are not mapped (`salesforce.py:208-209`) | Confirmed (code) | Low |
| Companies, contacts and leads have no "older version" check (`ingestion.py:411-413`) | Confirmed (code) | Low |
| An invalid optional value, such as a bad phone number, clears the good one (`ingestion.py:326-331`, `:396`) | Confirmed (reproduced) | Medium |
| A full sync request is dropped if an incremental job for that object is already active (`jobs.py:113-121`) | Confirmed (code) | Low |
| Whether changing only a HubSpot association updates the record's modified date | Unverified | - |

### 3.5 CRM activities

**V-1. No CRM activity is imported.** Confirmed (code) | Medium

- The model is prepared: `ActivitySource` has `hubspot` and `salesforce`, with a connection column and a matching CHECK (`activities/models.py:51-54`, `:112-116`, `:134`). The UI already shows a source badge (`frontend/src/components/activities/ActivityTimeline.tsx:242`).
- Nothing creates such rows. `SyncObjectType` has only company, contact, lead and deal (`integrations/models.py:47-51`), and `create_activity` always writes `manual` (`activities/service.py:160`).
- HubSpot permissions cover companies, contacts and deals only (`backend/app/core/config.py:159-161`).
- Engagement counts activities from any source (`engagement/service.py:36-42`), so imported ones would work without changing the scoring model.

**V-2. Gaps to solve before importing**

| Gap | Evidence | Why it matters |
|---|---|---|
| Only call, meeting, email and note | `activities/models.py:39-43` | Tasks, SMS, WhatsApp and LinkedIn messages have no home |
| One contact per activity | `activities/models.py:127-130` | Meetings usually have several attendees |
| Length capped at 1,440 minutes | `activities/models.py:60`, `:107-111` | Multi-day events would be rejected |
| Title required, 200 characters at most | `activities/models.py:120` | CRM records may have no subject |
| Linked records must share one company | `activities/service.py:110-115` | One mismatch would reject the whole activity |
| CRM activities could be edited like manual ones | `activities/service.py:255-320` | They need the same user-edit protection as deals |

**V-3. Can activities be linked reliably?** Partially confirmed

Yes for records that are already mapped, using the existing mapping table and composite foreign keys. Not reliably until A-1 to A-4 are fixed, because activities would inherit the same missing links.

---

## 4. Root cause analysis

| # | Root cause | Findings |
|---|---|---|
| R1 | **Two sets of rules.** Deals got presence semantics, existence checks and version checks in Sprint 4A-2. Companies, contacts and leads kept the older logic | A-1, A-3, A-5 |
| R2 | **Unresolved links are not remembered.** They are noted at best, then the cursor moves on | A-2, A-3, A-4 |
| R3 | **Sync only sees records that exist.** Nothing compares, and deletion ids are discarded | D-1 to D-5 |
| R4 | **No way to state a known fact.** Refusing to guess is right, but an admin cannot tell REVNEX "this CRM uses USD" | C-1, C-2, P-1 |
| R5 | **Merging can detach but never re-attach** | C-3 |
| R6 | **Built against mocks.** Some choices wait for confirmation from a real account | P-1, P-3, D-4 |

---

## 5. Severity and business impact

| Finding | Severity | What the customer sees |
|---|---|---|
| C-1 | High | A dashboard with little or no revenue, although deals were imported |
| P-1 | High | Weighted pipeline of zero for HubSpot |
| D-1, D-2 | High | Inflated pipeline, and advice about deals that no longer exist |
| D-3 | High | Personal data kept after an erasure request |
| A-1 | High | Missing contacts and "completed with errors" on every sync |
| A-2 | High | New deals missing from company pages and rankings |
| C-3 | High | A corrected deal quietly goes out of date |
| A-3 | High | Contacts quietly lose their company |
| V-1 | Medium | Engagement looks inactive for busy accounts |
| A-4, D-4, D-5, P-3, C-2 | Medium | Occasional wrong links, duplicates, old leads, unreadable stages |
| C-4 | Low | Rare currencies only |

### Tenant isolation

No cross-tenant leak was found. Mapping lookups filter by organization **and** connection (`ingestion.py:338-345`), and Row-Level Security and composite foreign keys back that up. A-1 is in fact the foreign key doing its job.

Rules for the new work:
- Deletion events must resolve their record id only through the routed connection's own mappings.
- New tables need forced RLS, minimum grants and coverage in `test_rls.py`.
- No new cross-tenant function should be needed.

### Idempotency

Re-running a sync is safe today. New work must keep these properties:
- Applying the same deletion, restore or link repair twice changes nothing.
- A currency or probability backfill must not create false signals. The rules already require a known earlier value, so NULL to a value is safe (`signals/rules.py:375-394`).
- `synced_values` must change together with the record, or the merge will see a false user edit.

---

## 6. Recommended implementation sequence

Proposed plan only. Each task should be its own reviewed pull request.

| Task | Content | Fixes | Migration | Needs from you |
|---|---|---|---|---|
| **N7-02.1** | Safe merge and link rules in the engine | A-1, C-3, silent part of A-3, bad-value clearing | No | Nothing |
| **N7-02.2** | Remember and repair missing links; fetch HubSpot deal associations | A-2, A-3, A-4 | 0015 | Nothing to build; docs check |
| **N7-02.3** | Admin-chosen currency per CRM connection | C-1, C-2 | 0016 | Approve the rule |
| **N7-02.4** | HubSpot pipelines: stage labels, probability, outcome | P-1, P-3 | Probably none | HubSpot test account to verify |
| **N7-02.5** | Deletions, archiving, restores, merges | D-1 to D-5 | 0017 | Retention and privacy decision |
| **N7-02.6** | Import CRM activities | V-1, V-2 | 0018 | New CRM permissions; users must reconnect |

**Why this order**
1. Task 1 stops ongoing damage, and task 3 depends on it: without re-attachment, deals whose currency was set by hand would stay frozen.
2. Links come before activities, because activities need correct links.
3. Deletions come after links, because hiding records by mistake is worse than showing old ones.
4. Activities are the largest addition and correct the least existing data, so they come last.

### Design notes

**N7-02.2 Links.** Store unresolved external ids on the mapping, then link them when the company or contact is imported. For HubSpot deals, fetch associations for each incremental page. Unknown and "no association" must stay different.

**N7-02.3 Currency.** Add a nullable `default_currency` to the connection.
- It applies only when the CRM sends an amount but no currency, and never overrides a CRM value.
- With no setting, behaviour stays exactly as today. This keeps the "never assume" rule: an admin states a fact.
- Saving it should queue a full deal sync. The probe showed the existing merge then fills untouched deals correctly, so no SQL backfill is needed.
- Mark such deals, so the UI can say where the currency came from.
- For C-2, allow edits that do not touch amount or currency.

**N7-02.4 Probability.** Convert 0-1 to 0-100 exactly with `Decimal` inside the HubSpot provider. If the pipelines request fails, keep existing values. Decide whether a deal's own probability should win over its stage's.

**N7-02.5 Deletions.** Flag, do not delete.
- Use three sources: webhook record ids, the CRMs' own deleted-record lists, and a comparison at the end of a successful full sync.
- The comparison must record every id **seen**. `last_synced_at` is not enough, because skipped and stale records do not update it (`ingestion.py:394-395`, `:607-609`).
- Add a safety stop. If an unusually large share would disappear, for example after a permission change, flag nothing and alert.
- Every reader must respect the flag: revenue, opportunity lists, priorities, next actions, signals and the priority discovery function (migration 0014).
- Privacy deletions need a separate, stricter erase path.

**N7-02.6 Activities.** Start with calls, meetings, emails and notes. Avoid storing email bodies by default. Limit the first import to a set period, and refresh engagement once per company per page.

---

## 7. Required tests

Integration tests must run only on a `_test` database or in CI. Do not weaken existing assertions.

**N7-02.1**
- A contact of a company deleted in REVNEX is imported without a link, and the cursor advances.
- An existing contact moved to a deleted or not-yet-imported company follows the agreed rule, with a note.
- A company that is explicitly empty in the CRM still clears the link.
- After the user's and CRM's values agree, the next CRM change is applied (deals, companies, contacts, leads).
- A real user edit is still kept.
- An invalid phone number keeps the previous valid one.
- A second run changes nothing.

**N7-02.2**
- Contact before company, deal before contact, and a company job that fails and then succeeds: all end up linked **without** a full sync.
- A deal created after the first sync gets its links from an incremental sync.
- The primary company is chosen over the first one listed.
- Link repair cannot reach another organization or connection.

**N7-02.3**
- No setting: results match today's. With a setting: deals join the right total.
- A CRM currency always wins; user edits are kept; no false signals appear.
- Only a role allowed to manage integrations can change it, and the change is audited.

**N7-02.4**
- `0.4` becomes `40.00`; 0 and 1 work; missing or invalid metadata keeps existing values.
- A failed pipelines request does not fail the deal sync or clear data.

**N7-02.5**
- Deleted, restored and repeated events; unknown ids; a deletion arriving before the record.
- An interrupted, failed or cancelled full sync flags nothing. The safety stop works.
- Flagged deals leave revenue, priorities and next actions, and come back when restored.
- Existing links, activities and signals are preserved. RLS covers any new table.

**N7-02.6**
- No duplicates on a second run; several attendees; missing titles; long events.
- Linking to unknown records; user edits kept; deletions handled; engagement updated once.

---

## 8. Database migration requirements

| Migration | Proposed change | Notes |
|---|---|---|
| None | N7-02.1 | Code only |
| 0015 | Pending links on `external_record_mappings`, with a partial index | Nullable; existing rows need a full sync once to fill gaps |
| 0016 | `integration_connections.default_currency` (nullable, `^[A-Z]{3}$` CHECK); a marker on `opportunities` for a currency taken from this setting | No backfill in SQL |
| 0017 | Deleted-in-CRM timestamps on mappings and affected records; a "last seen" marker; `webhook_events.external_record_id` | Check the column grants of `revnex_priority_discovery` if its function must filter |
| 0018 | Wider CHECKs for activity object types on `sync_jobs`, `external_record_mappings` and `external_objects`; possibly an attendees table | Alembic does not compare CHECK bodies, so write them by hand as in 0008 |

**Compatibility**
- All changes add to the schema. New columns are nullable, or have defaults that keep today's behaviour.
- Migrate first, then deploy the API and worker together. An old worker does not know new object types.
- Follow migration 0008: a downgrade must refuse to run if it would lose data.
- New tables need grants, forced RLS and `test_rls.py` coverage. Existing tables keep their policies.
- API changes should only add fields, so the current frontend keeps working.

---

## 9. Acceptance criteria

**N7-02 as a whole**
1. With a currency set on the connection, deals from a single-currency CRM appear in revenue totals. Without it, nothing is assumed.
2. HubSpot deals with a known stage probability count in weighted pipeline.
3. A record deleted in the CRM leaves active totals and advice after the next successful detection, and nothing is hidden after a partial sync.
4. Any sync order gives the same links in the end, without a manual full sync.
5. No single record can hold a cursor forever.
6. Repeated syncs change nothing, user edits survive, and no cross-tenant access is possible.
7. Existing tests, `alembic check` and the migration round trip pass in CI.

**N7-02.1 only**
1. All N7-02.1 tests in section 7 pass, and each fails on today's code where it covers a defect.
2. No migration, API change or frontend change.
3. Every unresolved contact company appears in the job summary, using ids only.
4. `docs/integrations.md` describes the new rules.

---

## 10. Risks and dependencies

| Risk | Reduce it by |
|---|---|
| Hiding live deals by mistake | Flag instead of delete, compare only after a complete sync, use the safety stop |
| An admin picks the wrong currency | Show where it came from, audit the change, allow correction through a new full sync |
| Totals change suddenly after release | Release notes, and changes visible in sync history |
| More API calls hit CRM limits | Batch requests, cache pipelines per job, reuse the current back-off |
| Large full syncs for repair | Run them in the worker, off-peak, one connection at a time |
| Heavy priority recalculation | Keep marking once per page, as today |
| Wrong assumptions about CRM APIs | Check official docs, then a test account, before release |

**Dependencies on you**
- A free HubSpot developer app and test account, and a Salesforce developer org.
- Decision: may an admin set a currency per connection?
- Decision: how long to keep flagged records, and how to handle privacy deletions.
- Agreement that users must reconnect before activities can be imported.

**To check in official documentation (no external calls were made for this audit)**
- HubSpot: account currency, pipeline stage metadata, batch associations and primary labels, archived-record listing, deletion/merge/privacy webhook fields, and activity permissions.
- Salesforce: the org's default currency field, and how long deleted records stay readable.

**Limits of this audit**
- No integration tests ran, because they truncate tables. No live CRM or local database was read, so the number of affected records is unknown.
- 56 existing unit tests (`test_integrations_unit.py`, `test_revenue_unit.py`) passed. None of the existing tests found covers A-1, A-3, D-2 or the re-attachment part of C-3.

---

## 11. Recommended first task: N7-02.1

**Safe merge and link rules in the ingestion engine.** Expected files: `ingestion.py`, its tests and `docs/integrations.md`.

1. **Check that a company still exists before linking a contact.** Reuse `_resolve_existing`, as deals do. This fixes A-1.
2. **Separate three cases for a contact's company:** resolved (link it), explicitly empty (clear it), and unresolved (note `association_pending:company`).
3. **Re-attach when both sides agree.** Update `synced_values` when the REVNEX and CRM values match, in `_merge` and `_merge_groups`. This fixes the lasting part of C-3.
4. **Do not let an invalid optional value erase a valid one.**

**One rule to confirm first:** when a contact moves to a company REVNEX does not have yet, should it keep the old link or have none? The recommendation is to **clear it and note it**. An empty link is honest, while the old one is known to be wrong. Deals currently keep the old link, so they should follow the same rule.

**Why this one first:** the damage is happening now, there is no migration or outside dependency, the change is small and easy to review, and tasks 2, 3 and 6 build on it.
