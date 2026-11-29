# Sprint 4E plan: unified intelligence and prioritization (revision 3)

> Status: **PROPOSAL, approved in principle; revision 3 completes the
> commercial-importance model and lists every deterministic rule.** Nothing
> implemented. Written against commit `73e8bad` (Sprint 4D-3). No code,
> schema, data or configuration was changed to produce it.

Approved direction: unified intelligence and prioritization engine;
deterministic tiers P1 / P2 / P3 / None; separate company and opportunity
priority; no new tables at first (E1); read-time, set-based computation;
existing tenant isolation and RBAC; suggestions only, no workflow state;
Customer 360 as the main screen; AI agents deferred.

## A. Current architecture (verified)

| Capability | Where | Facts used by 4E (verified in code) |
|---|---|---|
| Companies | `modules/companies` | `name`, `lifecycle_stage`, `owner_user_id` |
| Opportunities | `modules/opportunities` | `status` open/won/lost; `probability` `NUMERIC(5,2)` 0-100 or NULL; `amount` `NUMERIC(18,2)` or NULL; `currency` ISO code or NULL; `expected_close_date` DATE or NULL; `company_id` or NULL; `owner_user_id`; `source` |
| Activities | `modules/activities` | `activity_type` call / meeting / email / note; `direction` inbound / outbound / NULL (only call/email); `occurred_at` (future = scheduled); `company_id`, `opportunity_id` |
| Engagement | `modules/engagement` | snapshot `status` scored / insufficient_data, `score`, `category` low / medium / high (0-39 / 40-69 / 70-100), `coverage.confidence` low / normal, `computed_at`, `as_of`; snapshots appended ONLY when the result changes |
| Buying signals | `modules/signals` | `source` manual / derived; `signal_type` (8 manual + 6 rules, below); `severity` and `confidence` each low / medium / high; `status` active / dismissed / resolved; effective expiry computed at read time; `company_id`, `opportunity_id` |
| Revenue | `modules/revenue` | per-currency aggregates; never across currencies |
| Security | `db/tenancy.py`, migrations 0003-0012 | forced RLS (20 tables), least-privilege `revnex_app`, RBAC in `permissions.py` |

**Signal types and the severity/confidence each one can carry (verified):**

| Type | Source | Severity | Confidence |
|---|---|---|---|
| `budget_confirmed`, `champion_identified`, `expansion_interest`, `competitor_evaluation`, `executive_engagement`, `hiring`, `funding`, `other` | manual | chosen by the user: low / medium / high (default medium) | chosen: low / medium / high (default medium) |
| `inbound_interest`, `meeting_momentum` | derived (`rules.py`) | always medium | always medium |
| `engagement_rising` | derived | high if now High, else medium | low if engagement confidence low, else medium |
| `new_opportunity` | derived | always medium | always high |
| `opportunity_probability_increased` | derived | high if probability ≥ 70, else medium | always high |
| `opportunity_value_increased` | derived | always medium | always high |

Existing indexes serve the planned queries (verified on the dev database):
activities `(organization_id, company_id, occurred_at)` and
`(organization_id, opportunity_id, occurred_at)`; opportunities
`(organization_id, status)`, `(organization_id, company_id)`;
engagement_snapshots `(organization_id, company_id, model_version,
computed_at)`; buying_signals `(organization_id, status, expires_at)`.

## B. Gap analysis

No ranking, no combined explanation, no cross-source "what changed", no next
actions, no organization-wide priority view; naive combination would double
count; no outcome data yet to validate numeric weights.

## C. Architecture

New read-only module `backend/app/modules/intelligence/`: `rules.py` (pure,
versioned **`priority-v1`**, `now` passed in), `service.py` (fixed set-based
queries Q1-Q7, section J, then the pure rules), `router.py` (read-only
endpoints, section L). Frontend: Customer 360 ranked lists, a Priority panel
on the company page, a focus list on the Overview. It reads stored outputs
and never writes.

## D. Four dimensions and the tier

| Dimension | Question | Levels |
|---|---|---|
| Urgency | How soon is action needed? | `now` > `soon` > `later` > `none` |
| Commercial importance | How much is at stake? | `high` > `medium` > `low`; plus `unknown` (commercial context exists, values missing) and `none` (no commercial context) |
| Engagement | How actively does the company interact? | engagement-v1 `high` / `medium` / `low` / `insufficient` / `unknown` (no snapshot), plus `rising` |
| Confidence | How complete and reliable is the evidence behind THIS result? | `high` / `medium` / `low` |

Dimensions are never summed or substituted.

```
tier = max( matrix(urgency, importance), engagement_floor )
```

| urgency \ importance | high | medium | low | unknown | none |
|---|---|---|---|---|---|
| now | P1 | P1 | P2 | P2 | P2 |
| soon | P1 | P2 | P3 | P3 | P3 |
| later | P2 | P3 | P3 | P3 | None |
| none | P3 | P3 | None | None | None |

`engagement_floor` = P3 when engagement is `high` or `rising`, else None.
Confidence never changes the tier.

## E. Urgency

### E1. Opportunity urgency from dates (open opportunities only)

`today = now.date()` (UTC); `days = (expected_close_date - today).days`.
"Recent activity" = a COMPLETED call, meeting or email (`occurred_at <=
now`; notes excluded, like engagement-v1) linked to the opportunity OR to
its company. Rules are evaluated in this order; the FIRST match sets the
date urgency:

| # | Condition | Date urgency | Confidence effect | Reason (+ action) |
|---|---|---|---|---|
| U1 | `expected_close_date` is NULL | `none` | −1 | `close_date_missing` (+ `set_close_date` if probability ≥ 40 or an effective deal signal exists) |
| U2 | `days < 0` | `now` | −1 | `close_date_overdue` (+ `update_close_date`) |
| U3 | `0 ≤ days ≤ 14` and probability known < 20 | `soon` | −1 | `closing_soon_low_probability` (+ `confirm_probability`) |
| U4 | `0 ≤ days ≤ 14` and no recent activity in 30 days | `now` | −2 | `closing_soon_no_activity` (+ `reengage_account`) |
| U5 | `0 ≤ days ≤ 14` | `now` | 0 | `closing_soon` |
| U6 | `15 ≤ days ≤ 45` | `soon` | 0 | `closing_this_quarter` |
| U7 | `days > 45` | `later` | 0 | `closing_later` |

Additional opportunity urgency (independent of dates, combined by max):

| # | Condition | Urgency | Reason (+ action) |
|---|---|---|---|
| U8 | probability known ≥ 70 and no recent activity in 21 days | `soon` | `stalled_high_probability` (+ `reengage_account`) |

`confirm_probability` is also suggested when `0 ≤ days ≤ 45` and probability
is unknown.

### E2. Urgency from signals (effective signals only, section G)

| Signal | Urgency |
|---|---|
| `inbound_interest` | `soon`; `now` when "unanswered" (R4) |
| `meeting_momentum` | `soon` |
| manual `competitor_evaluation`, `other` | severity high → `now`, medium → `soon`, low → `later` |

**"Unanswered" (R4):** no outbound call/email and no completed meeting for
the company after the signal's latest qualifying inbound activity
(`evidence.latest_at`).

### E3. Company urgency

`max` over: E1 date urgency + U8 of its open opportunities, and E2 urgency
of its effective signals. Signal expiry does NOT add urgency (a signal feeds
one dimension only); it only triggers the `review_signal` action.

## F. Commercial importance (complete)

### F1. Opportunity deal value from probability and amount

**Probability level** (`NUMERIC` 0-100; NULL → unknown):
≥ 70 → `high`; 40 to < 70 → `medium`; < 40 → `low`.

**Amount level** (only within the opportunity's OWN currency):
* thresholds per currency = `percentile_disc(0.5)` (p50) and
  `percentile_disc(0.75)` (p75) of the amounts of all OPEN opportunities of
  the organization in that currency with a known amount;
* only when that currency has **≥ 5** known amounts; otherwise `unknown`;
* `amount ≥ p75` → `high`; `amount ≥ p50` → `medium`; else `low`
  (inclusive comparisons; exact Decimal);
* amount NULL, or currency NULL → `unknown`.

**Deal value** = a deterministic combination (ranks high = 2, medium = 1,
low = 0):

* both known: `s = rank(probability) + rank(amount)`;
  `s ≥ 3` → `high`, `s = 2` → `medium`, `s ≤ 1` → `low`;
* exactly one known: that level **one step down** (high → medium,
  medium → low, low → low);
* both unknown: `unknown`.

| probability \ amount | high | medium | low | unknown |
|---|---|---|---|---|
| **high** | high | high | medium | medium |
| **medium** | high | medium | low | low |
| **low** | medium | low | low | low |
| **unknown** | medium | low | low | unknown |

Rationale: probability and amount are two factors of ONE quantity (expected
deal value), so they are combined, not maxed; one unknown factor halves the
evidence, hence one step down; unknown never becomes zero or low by default
(both unknown stays `unknown`).

### F2. Signals and importance

* **Automatic opportunity signals** (`new_opportunity`,
  `opportunity_probability_increased`, `opportunity_value_increased`)
  describe changes to the same fields F1 already evaluates. They are shown
  as importance REASONS of their opportunity ("Probability rose 40 → 60")
  but contribute **no level** (R5). Their severity is not used for
  importance.
* **Manual commercial signals** (`budget_confirmed`, `expansion_interest`,
  `funding`, `hiring`): contribute their **severity** as the level
  (high → `high`, medium → `medium`, low → `low`). Their `confidence` feeds
  the Confidence dimension (F4), never the importance level.
* A manual commercial signal linked to an opportunity counts for that
  opportunity AND for its company; the company takes a max over both, so it
  is never counted twice.

### F3. Combining (max over independent evidence)

* **Opportunity importance** = max(deal value F1, manual commercial signals
  linked to it). Known levels rank high > medium > low. If no known level
  exists: `unknown`.
* **Company importance** = max over (importance of each OPEN opportunity of
  the company, manual commercial signals of the company). If no known level
  exists: `unknown` when the company has open opportunities or commercial
  signals, otherwise `none`. The NUMBER of opportunities or signals never
  raises the level (it is shown as a reason only). `lifecycle_stage` adds no
  level (shown as context).

### F4. Confidence of the importance level

The level comes from the strongest known contribution. Each of these lowers
confidence by one step (at most once each):
* **unknown sibling:** another contribution of the same entity is `unknown`
  (e.g. a second opportunity with unknown deal value) and the chosen level is
  below `high`, so the unknown one could have been higher;
* **low-confidence signal:** the deciding contribution is a manual signal
  with `confidence = low`;
* **one factor unknown:** the deciding deal value used the "one step down"
  rule (probability or amount unknown).

### F5. Conflict test cases (pinned in 4E-1 unit tests)

| # | Case | Expected |
|---|---|---|
| C1 | probability 90, amount low (< p50) | deal value `medium` (s = 2) |
| C2 | probability 10, amount high (≥ p75) | `medium` (s = 2) |
| C3 | probability 90, amount unknown (no currency) | `medium` (one step down), confidence −1 |
| C4 | probability 10, amount unknown | `low` (one step down from `low` stays `low`), confidence −1 (one-step-down rule) |
| C5 | currency with only 4 known amounts | amount `unknown`, falls back to C3/C4 behaviour |
| C6 | company with opportunities `low`, `high`, `unknown` | company `high`; confidence unchanged (nothing unknown can exceed `high`) |
| C7 | company with opportunities `low`, `unknown` | company `low`; confidence −1 |
| C8 | manual `budget_confirmed` high + manual `funding` low | `high` (max), one reason each |
| C9 | three automatic signals on one opportunity (new, probability ↑, value ↑), deal value `low` | opportunity `low`; three reasons, no level change |
| C10 | strong commercial evidence (`high`, urgency `soon`) + engagement `possibly_stale` | tier P1 from the matrix; engagement shown stale; confidence unchanged because engagement did not decide the tier |
| C11 | both unknown, no signals | opportunity `unknown`; company `unknown` (context exists) |
| C12 | company without open opportunities or commercial signals | `none` |

## G. Signals: dimension mapping and evidence rules

**Effective signal** = `status = 'active'` AND (`expires_at` IS NULL OR
`expires_at > now`). Only effective signals count anywhere.

| Signal type | Source | Dimension | Level contributed |
|---|---|---|---|
| `inbound_interest` | derived | Urgency | `soon` / `now` if unanswered |
| `meeting_momentum` | derived | Urgency | `soon` |
| `engagement_rising` | derived | Engagement | sets `rising` |
| `new_opportunity`, `opportunity_probability_increased`, `opportunity_value_increased` | derived | Importance | reason only, no level |
| `budget_confirmed`, `expansion_interest`, `funding`, `hiring` | manual | Importance | severity |
| `competitor_evaluation`, `other` | manual | Urgency | high → `now`, medium → `soon`, low → `later` |
| `champion_identified`, `executive_engagement` | manual | Engagement | severity `high` sets the engagement floor (like `high`/`rising`); medium/low: reason only |

Rules R1-R8 (each pinned by a unit test):

* **R1** every one of the 14 types maps to exactly one dimension (table).
* **R2** within a dimension: max, never sum; tier = max(matrix, floor).
* **R3** activities raise the tier only through urgency (activity-pattern
  signals); engagement is capped at the P3 floor.
* **R4** "unanswered" upgrades `inbound_interest`; it is not a second reason.
* **R5** automatic opportunity signals add reasons, never levels; one
  opportunity's importance = its deal value (max with manual signals).
* **R6** dismissed, resolved and expired signals never contribute.
* **R7** every reason carries `source` and `signal_type`; manual and
  automatic are never merged.
* **R8** an activity id or signal id appears as evidence in at most one
  dimension of an entity; different FIELDS of one opportunity may support
  different dimensions (close date → urgency; probability/amount →
  importance).

## H. Engagement, staleness and overall confidence

* **Engagement level** = latest engagement-v1 snapshot (`status = scored`
  → its `category`; `insufficient_data` → `insufficient`; no snapshot →
  `unknown`). `rising` = an effective `engagement_rising` signal.
* **Engagement floor** = P3 if level `high`, or `rising`, or an effective
  manual `champion_identified` / `executive_engagement` with severity high.
* **`possibly_stale`** = snapshot `as_of` older than 48 h before `now` AND
  the company has a completed call/meeting/email in the last 90 days.
  Lists never recompute; the company detail endpoint also computes engagement
  fresh (`engagement.service.compute`) and returns both, labelled.
* **Overall confidence** = start `high`; apply the −1 / −2 effects of the
  DECIDING inputs only:
  * the deciding urgency rule (E1 table column) or a deciding manual signal
    with `confidence = low` (−1);
  * the importance effects of F4;
  * engagement `possibly_stale` or `unknown`, ONLY when the engagement floor
    decided the tier (−1);
  floor `low`. "Deciding" = the input(s) that produced the final level of a
  dimension that produced the tier (urgency + importance when the matrix
  decided; engagement when the floor decided; both when equal).

## I. Recommended actions (suggestions only)

Shape: `code`, `entity_type` (company / opportunity), `entity_id`,
`company_id` (nullable), `text`, `reason`, `evidence` (list of `{type, id,
field?, value?, observed_at?}`), `suggestion_only: true`.

| Order | Code | Entity | Trigger |
|---|---|---|---|
| 1 | `reply_to_customer` | company | effective `inbound_interest` that is unanswered (R4) |
| 2 | `update_close_date` | opportunity | U2 |
| 3 | `reengage_account` | opportunity | U4 or U8 |
| 4 | `confirm_probability` | opportunity | U3, or `0 ≤ days ≤ 45` with unknown probability |
| 5 | `schedule_meeting` | company | (an open opportunity with `0 ≤ days ≤ 45` OR `rising`) and no future meeting for the company |
| 6 | `set_close_date` | opportunity | U1 with probability ≥ 40 or an effective deal signal |
| 7 | `review_signal` | company | an effective signal expiring within 3 days |
| 8 | `assign_owner` | company | company tier P1 or P2 and no account owner |
| 9 | `link_company` | opportunity | open opportunity without a company (opportunity list only) |

Company results list company actions and the actions of its open
opportunities; opportunity results list their own. Sorted by catalog order,
then entity order (section J ordering), then entity id; at most 3. Nothing
is executed: no CRM update, email, call, task or other external effect.

## J. Ordering, determinism, performance

**Determinism:** one `now` per request (UTC), passed to the pure rules;
`today = now.date()`; Decimal arithmetic; percentiles computed in SQL with
`percentile_disc` (returns an existing value, deterministic). Same data + same
`now` → identical output (tested).

**Company list order:** tier → urgency → importance (high, medium, low,
unknown, none) → confidence → engagement level (high, medium, low,
insufficient, unknown) → engagement score desc (NULL last) → most recent
reason source time desc (NULL last) → name (case-folded) → id.

**Opportunity list order:** tier → urgency → days overdue desc (not overdue =
0) → expected close date asc (NULL last) → probability desc (NULL last) →
importance → name (case-folded) → id. Amounts never order across currencies.

Lists exclude tier None unless `?tier=none`.

**Queries per list request (fixed, no N+1, no engagement recomputation):**
Q1 companies; Q2 latest snapshot per company (`DISTINCT ON`); Q3 effective
signals; Q4 open opportunities; Q5 per-company activity facts (`GROUP BY
company_id` with `FILTER`: last completed call/meeting/email, last inbound,
last outbound call/email, last completed meeting, next scheduled meeting,
any counted activity in 90 days); Q6 per-opportunity last completed
call/meeting/email; Q7 per-currency p50/p75 and counts of open amounts.

**Reproducible performance test** (opt-in `pytest -m performance`, `_test`
database only, run alone): seeded generator (fixed seed) → org A: 5,000
companies, 15,000 opportunities (mixed currencies, 20 % unknown probability,
10 % no close date, 5 % no company), 60,000 activities, 10,000 signals (all
statuses, some expired), 20,000 snapshots; org B: 1,000 companies (must never
appear). 3 warm-ups + 20 timed runs of each list (pages 1 and 50) as
`revnex_app` under RLS; report p50 / p95 + machine details; budget p95 <
500 ms; `EXPLAIN (ANALYZE, BUFFERS)` of Q2 and Q5 saved. **N+1 guard** in the
normal suite: identical statement count for 5 and 50 companies.

## K. Data model

V1: no new tables, no migration (E1). E2 (`priority_snapshots`) only if the
performance budget fails or tier history is required. Any index found
missing by `EXPLAIN` is proposed separately.

## L. API (read-only, `/api/v1/intelligence`)

`GET /intelligence/companies`, `GET /intelligence/companies/{id}`,
`GET /intelligence/opportunities`, `GET /intelligence/opportunities/{id}`;
filters `tier`, `urgency`, `owner_user_id`, `company_id` (opportunities);
`page`, `page_size ≤ 100`; responses carry `model_version`,
`evaluated_at`, the four dimensions with levels and reasons (each with
`source`, `signal_type` where relevant, evidence, source time), confidence
notes and actions. Permissions: `companies:read` + `opportunities:read` +
`signals:read` (no new permission). Tenant isolation: `X-Organization-ID`,
explicit `organization_id` filters + RLS, `404` across organizations. No
audit events (read-only).

## M. Complete list of deterministic rules (priority-v1)

| Id | Rule |
|---|---|
| T1 | tier = max(matrix(urgency, importance), engagement floor) (section D table) |
| T2 | confidence never changes the tier |
| U1-U8 | opportunity urgency rules, first match for U1-U7, U8 combined by max (E1) |
| U9 | `inbound_interest` → soon / now if unanswered; `meeting_momentum` → soon (E2) |
| U10 | manual `competitor_evaluation` / `other` → severity high/medium/low → now/soon/later |
| U11 | company urgency = max over its open opportunities and urgency signals; expiry adds no urgency |
| I1 | probability level: ≥ 70 high, ≥ 40 medium, < 40 low, NULL unknown |
| I2 | amount level: per-currency p50/p75 of open amounts, ≥ 5 known amounts required, inclusive; NULL amount or currency → unknown |
| I3 | deal value: sum-of-ranks when both known (≥ 3 high, 2 medium, ≤ 1 low); one known → one step down; none → unknown |
| I4 | automatic opportunity signals → reasons only |
| I5 | manual commercial signals → level = severity |
| I6 | opportunity importance = max(deal value, its manual commercial signals) |
| I7 | company importance = max over open opportunities and its commercial signals; unknown if context but no known level; none if no context; counts never raise |
| E1-E3 | engagement level from latest snapshot; rising from effective `engagement_rising`; floor = P3 on high / rising / high-severity champion or executive signal |
| E4 | `possibly_stale` = `as_of` > 48 h old AND completed call/meeting/email in 90 days |
| C1-C3 | confidence: start high; deciding-input effects (E1 column, F4, stale/unknown engagement when floor decided, low-confidence deciding manual signal); floor low |
| S1 | effective signal = active and not expired at `now` |
| R1-R8 | signal mapping and double-counting rules (section G) |
| A1-A9 | action catalog, order, max 3 per entity (section I) |
| O1-O2 | company and opportunity ordering keys (section J) |
| D1 | one `now` per evaluation; identical output for identical input |

## N. Implementation readiness check (sections D-J)

Every rule above is a pure function of: the fetched rows (companies,
latest snapshots, effective signals, open opportunities, activity facts,
per-currency thresholds) and `now`. No rule needs I/O, randomness, the
clock, or an unstated threshold. Items that previously required a
developer's judgement and are now fixed in this revision:

| Previously ambiguous | Now defined in |
|---|---|
| how probability and amount combine; unknown factors | F1 (I1-I3) |
| what automatic deal-signal severity does | F2 (I4) |
| manual signal severity → importance / urgency | F2, E2 (I5, U10) |
| multiple opportunities / signals | F3 (I6, I7) |
| "recent activity" (which types, which records) | E1 (calls, meetings, emails; deal or company) |
| "unanswered inbound" | E2 (R4) |
| order of the contradiction rules | E1 (first match U1-U7) |
| whether signal expiry adds urgency | E3 (no) |
| what "deciding input" means for confidence | H |
| which actions a company result includes, tie order | I |
| how engagement-type manual signals act | G, H (floor only when high) |

## O. Decisions requiring human approval (before 4E-1)

1. **Deal-value combination (F1):** sum-of-ranks for probability + amount,
   "one step down" when one factor is unknown (instead of a pure max).
2. **Automatic opportunity signals carry no importance level (I4)**, to
   avoid counting the same deal change twice.
3. **Probability bands** 70 / 40 and **amount bands** p75 / p50 with the
   ≥ 5-amounts rule; **close-date bands** 14 / 45 days, activity windows 21 /
   30 days, low-probability cut 20.
4. **Manual signal mapping:** `other` and `competitor_evaluation` →
   urgency; `hiring` and `funding` → importance; `champion_identified` /
   `executive_engagement` → engagement floor only when severity high.
5. **"Recent activity" and "unanswered" use calls, meetings and emails**
   (notes excluded); a completed meeting counts as a response.
6. **Staleness:** `as_of` > 48 h AND counted activity in 90 days; fresh
   engagement only on the detail endpoint.
7. **Lists hide tier None by default; performance budget** p95 < 500 ms at
   5,000 companies.

Approved earlier and unchanged: tiers, four dimensions and matrix,
confidence never changes the tier, E1 (no tables), suggestions only,
Customer 360 as main screen, AI deferred.

## P. Remaining risks

No outcome data yet (thresholds are versioned starting values; a back-test
is required before any numeric priority-v2); "unanswered" depends on
recorded direction; CRM opportunities have no REVNEX owner (owner filter
misses them); percentile thresholds move with the pipeline; the performance
test must run alone on the low-memory dev machine.

## Q. Readiness and checklist

**Sprint 4E-1 can begin without assumptions once decisions O1-O7 are
approved:** with them, every rule in sections D-J is fully specified as a pure
function of fetched data and `now`.

1. [ ] Approve O1-O7.
2. [ ] 4E-1: `intelligence/rules.py` + unit tests (T1-T2, U1-U11, I1-I7,
       E1-E4, C1-C3, S1, R1-R8, A1-A9, O1-O2, D1, conflict cases C1-C12).
3. [ ] Review 4E-1; then 4E-2 detail endpoints + integration tests.
4. [ ] 4E-3 lists + N+1 guard + performance report.
5. [ ] 4E-4 frontend + browser check.
6. [ ] Docs (`docs/intelligence.md`, API, architecture, roadmap, CLAUDE.md).
7. [ ] Full verification before each phase's commit approval.

### Inspection record

Read-only: `git log` / `status` / `remote`; dev-database migration version
and `pg_indexes`; source reads of `signals/models.py` (types, levels,
statuses), `signals/rules.py` (derived severities/confidences),
`opportunities/models.py` (probability `NUMERIC(5,2)`, amount `NUMERIC(18,2)`),
`engagement/scoring.py` (categories, coverage confidence),
`engagement/service.py` (snapshots only on change).
