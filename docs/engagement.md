# Company engagement (engagement-v1, Sprint 4C)

How engaged is an account? REVNEX answers with a **deterministic, explainable,
versioned** score per **company**, computed only from that organization's own
activities (calls, meetings, emails). No machine learning, no guesses: the same
activities at the same moment always give the same result, and every point is
explained.

## 1. In plain words

* We look at the last **90 days** of a company's interactions.
* Four factors add up to at most 100 points: how **much** contact there was
  (Volume, 40), how **recent** the last contact is (Recency, 30), how **regular**
  it is (Consistency, 20), and how **varied** it is (Breadth, 10).
* With fewer than **2** counted interactions there is no number at all: the
  result is `insufficient_data`, with a reason. A missing score is never shown as 0.
* 0–39 is **Low**, 40–69 **Medium**, 70–100 **High**.

## 2. The model (exact parameters)

The parameters live in `backend/app/modules/engagement/scoring.py` (`PARAMETERS`)
and are returned by the API with every result. Changing any of them means a
**new model version** (for example `engagement-v2`); v1 is never changed in place.

| What | engagement-v1 |
|---|---|
| Window | 90 days back from `as_of` |
| Counted types and weights | meeting 3, call 2, email 1; **note 0** (not counted) |
| Inbound bonus | × 1.5 for a touch with any inbound (customer-initiated) activity |
| Touch | one (UTC day, type) pair: ten emails on one day are one email touch |
| Scheduled (future) activities | never counted; reported in `coverage.excluded_scheduled` |
| Minimum data | 2 counted touches, otherwise `insufficient_data` |
| Volume (40) | weighted touches / 12 × 40, capped at 40 |
| Recency (30) | full within 7 days, linear to 0 at 90 days (whole UTC days) |
| Consistency (20) | active 7-day weeks (counted back from `as_of`) / 6 × 20, capped |
| Breadth (10) | distinct types used (meeting, call, email) / 3 × 10 |
| Score | sum of the unrounded factors, rounded half up; factors shown to 1 decimal |
| Categories | Low 0–39, Medium 40–69, High 70–100 |
| Low confidence | flagged when fewer than 5 counted touches |

Day boundaries are **UTC**. Only activities whose `company_id` is the company
count. An activity logged on a contact, lead or opportunity gets that record's
company when it is saved (Sprint 4B), and lead conversion links the lead's
activities to the new company; an activity with no company counts nowhere.

## 3. Worked examples (all covered by `tests/test_engagement_scoring.py`)

**A: an active account → 97, High.** Inbound call 3 days ago, meetings 10 and 31
days ago, outbound emails 17, 18, 24 and 25 days ago.

| Factor | Points | Explanation (as returned) |
|---|---|---|
| Volume | 40.0 / 40 | 13 weighted touches in 90 days (2 meetings, 1 call, 4 emails; 1 customer-initiated) - full points at 12 |
| Recency | 30.0 / 30 | Last interaction 3 days ago (full points within 7 days, none after 90) |
| Consistency | 16.7 / 20 | Active in 5 of the last 13 weeks (full points at 6) |
| Breadth | 10.0 / 10 | 3 of 3 interaction types used (meeting, call, email) |

**B: going quiet → 36, Low.** Three emails 36, 37 and 38 days ago:
Volume 10.0, Recency 19.5, Consistency 3.3, Breadth 3.3.

**C: one busy day → insufficient data.** Ten emails on the same day are a
single touch (fewer than 2).

**D: only notes and a future meeting → insufficient data.** Reason:
"0 counted interactions in the last 90 days (at least 2 needed); 3 notes and
1 scheduled activity not counted."

## 4. When it is computed, and the history

* **Displayed results are always fresh**: `GET /companies/{id}/engagement`
  computes the score from the current activities at request time.
* **Snapshots** (`engagement_snapshots`) are the append-only history. One is
  written **only when the result changes** (status, score or category), or
  when a company has none yet:
  * after an activity is created, edited, moved to another company (both
    companies are re-scored) or deleted, and after lead conversion links
    activities to a company: inside the same transaction as the change;
  * by the worker's **daily refresh**, because recency decays even when nothing
    is logged (a company can drop to Low, or back to insufficient data, on its own).
* A per-company PostgreSQL advisory lock means two writers at once (an
  activity change and the daily refresh) never append the same result twice.
* Snapshots are never updated or deleted by the application: the runtime role
  has `SELECT` and `INSERT` only. They are deleted (cascade) with their company.
* No audit events are written for automatic recalculation (derived data).
* The API compares the current result with the **previous different**
  snapshot and returns the change (previous score/category/date and the
  per-factor point deltas).

### Daily refresh (worker)

The worker's sweeper runs the refresh **at most once per 24 hours** across all
workers (Redis key `revnex:integrations:lock:engagement-daily`, `SET NX` with a
24-hour expiry; the key is removed if the run fails so it is retried).
Candidates come from the `SECURITY DEFINER` function
`revnex_engagement_candidates`, which returns **identifiers only**
(organization id, company id) for companies with a counted activity in the
window, or whose latest v1 snapshot is still `scored` (so they can decay to
insufficient data). It is keyset-paged (at most 1000 per call). Each company is
then scored in a session for **its own organization**, under Row-Level Security.
Since Sprint 4D-3 the same run also evaluates the `engagement_rising` buying
signal for that company (see [signals.md](signals.md) section 10).

## 5. API

* `GET /api/v1/companies/{company_id}/engagement` (`companies:read`) →
  the current result: `status`, `score`, `category`, `factors[]`
  (`key`, `points`, `max_points`, `explanation`, `inputs`), `coverage`
  (`counted_touches`, `activities_in_window`, `excluded_notes`,
  `excluded_scheduled`, `sources`, `confidence`, `note`), `reason`,
  `window_start`, `as_of`, `last_activity_at`, `model_version`, `parameters`,
  `change`.
* `GET /api/v1/companies/{company_id}/engagement/history?page=&page_size=`
  (`companies:read`) → paginated snapshots, newest first.

Both return `404` for a company of another organization.

## 6. Limitations (honest)

* Based only on activities **logged in REVNEX** (manual or synced from a
  CRM); interactions that never reach REVNEX are invisible to the score.
* Company-level only (no contact or lead scores in v1).
* Email volume can be inflated by logging many emails; touches (one per day
  and type) limit this but do not remove it.
* The weights are a reasonable starting point, not tuned on data. A tuned
  model would be `engagement-v2`, stored beside v1.
* The history UI is not built yet; the history endpoint exists.
