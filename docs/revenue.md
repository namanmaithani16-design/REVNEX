# Revenue intelligence (Sprint 4D-1)

Reliable, deterministic revenue figures from the organization's
**opportunities**. Read-only: nothing is stored, every request is computed
from the current data.

## 1. In plain words

* **Open pipeline** is money we might still win. **Won revenue** is money we
  won. **Lost value** is what we lost. They are always shown separately.
* Every figure belongs to **one currency**. REVNEX never adds dollars and euros
  together, and never converts between currencies (there is no exchange rate
  in REVNEX).
* If a deal has **no currency** (common for HubSpot accounts that use a single
  currency, because HubSpot then does not send one), REVNEX **counts** it but
  never adds its amount to any total and never guesses a currency.

## 2. Rules

| Rule | How |
|---|---|
| Source | The `opportunities` table only, each row once. Never the legacy Sprint 3 staging table `external_objects`, never `companies.annual_revenue` (company size, not our revenue) |
| Outcome | `status` (open / won / lost). Stage labels never decide an outcome |
| Currency | Grouped by ISO 4217 code. No cross-currency totals, no conversion |
| Unknown currency | Separate `unknown_currency` block: counts per status and how many have an amount. Never summed |
| Exactness | PostgreSQL `NUMERIC` sums and Python `Decimal`; JSON amounts are decimal strings (`"3007.40"`); no floats, also not in the UI |
| Missing amount | Counted (`without_amount`), adds nothing |
| Won / lost period | Optional `closed_from` / `closed_to` (inclusive) on `actual_close_date`. Open pipeline is always current |
| Missing close date | Won/lost rows without `actual_close_date` appear only in all-time figures; `without_close_date` counts them (excluded when a period is set) |
| Weighted pipeline | Open `amount × probability / 100`, **only where both are known**, summed exactly and rounded once (half up) to cents. `included_count`, `excluded_missing_probability` and `excluded_missing_amount` show the coverage |
| Duplicates | Each CRM deal maps to exactly one opportunity (one connection per CRM account, one mapping per deal), so re-syncing never double counts. REVNEX cannot tell when the SAME real deal was also entered by hand or exists in both CRMs (records are never matched by name): such duplicates would both count |

HubSpot probabilities are not imported (their scale is not documented), so
HubSpot deals appear in the weighted pipeline's exclusions. Salesforce sends
its 0–100 probability.

## 3. Worked example (covered by `tests/integration/test_revenue.py`)

Open USD opportunities: 1000.10 at 50 %, 2000.20 (no probability), one with no
amount, 0.05 at 50 %, 0.05 at 50 %, 7.00 (no company, no probability).

* Open pipeline: 1000.10 + 2000.20 + 0.05 + 0.05 + 7.00 = **3007.40 USD**,
  6 open, 1 without amount.
* Weighted: (1000.10 × 50 + 0.05 × 50 + 0.05 × 50) / 100 = 500.05 + 0.025 +
  0.025 = **500.10 USD** (rounding each row first would wrongly give 500.11);
  3 included, 2 without probability, 1 without amount.
* An EUR opportunity of 500.00 is reported in its own EUR block; there is no
  "3507.40" anywhere.

## 4. API

All `GET`, permission `opportunities:read` (every role), organization from
`X-Organization-ID`; `company_id` of another organization → `404`.

| Endpoint | Purpose |
|---|---|
| `/api/v1/revenue/summary?closed_from=&closed_to=&company_id=` | Per currency: `open`, `weighted_open`, `won`, `lost`; plus `unknown_currency`, `period`, `totals_note` |
| `/api/v1/revenue/by-stage?currency=&company_id=` | Open pipeline grouped by (pipeline, stage label, currency); unknown-currency rows have `amount: null`; at most 500 rows (`truncated`) |
| `/api/v1/revenue/by-company?currency=USD&status=open&closed_from=&closed_to=&page=&page_size=` | Companies ranked by amount in ONE currency and status; `without_company` for opportunities not linked to a company. `currency` is required (unknown-currency amounts cannot be ranked) |

`closed_from` after `closed_to` → `422 invalid_period`; a currency that is not
three capital letters → `422`.

Example (`/summary`, shortened):

```json
{
  "currencies": [
    {"currency": "USD",
     "open": {"count": 6, "amount": "3007.40", "without_amount": 1},
     "weighted_open": {"amount": "500.10", "included_count": 3,
                       "excluded_missing_probability": 2, "excluded_missing_amount": 1},
     "won": {"count": 2, "amount": "0.30", "without_amount": 0, "without_close_date": 0},
     "lost": {"count": 1, "amount": "9500.00", "without_amount": 0, "without_close_date": 0}}
  ],
  "unknown_currency": {"open": {"count": 1, "with_amount": 1},
                       "won": {"count": 1, "with_amount": 1, "without_close_date": 1},
                       "lost": {"count": 0, "with_amount": 0, "without_close_date": 0}},
  "period": {"closed_from": null, "closed_to": null},
  "company_id": null,
  "totals_note": "Amounts are grouped by currency and never added across currencies. Opportunities without a currency are counted separately and never summed."
}
```

## 5. Screens

**Revenue Command Center** (`/`, the landing page; needs `opportunities:read`).
It shows **one currency at a time**:

* **Currency:** only the currencies `GET /revenue/summary` returns for the
  organization. The default is the one with the most open deals (ties in
  alphabetical order).
* **Won / lost period:** All time, Last 90 days (the default) or Year to date. It
  applies to won and lost deals only; open and weighted pipeline are always as of
  today.
* Both choices are kept in the URL (`currency`, `period`).
* **KPI cards:**
  * *Open pipeline* and *Weighted pipeline*, with the deals excluded from the
    weighted figure;
  * *Won*, with the lost amount below it;
  * *Win rate*: won deals as a share of closed deals, **by number of deals**,
    shown as "—" when nothing closed in the period.
* **Open pipeline by stage** (`GET /revenue/by-stage`): open deals of the chosen
  currency per pipeline and stage label, with the number of deals without an
  amount, and a note when the list is truncated.
* **Top companies by open pipeline** (`GET /revenue/by-company`): the top 5
  companies for the chosen currency. Never filtered by the period.
* The unknown-currency notice: deals without a currency are counted, never
  added.
* **No stale figures:**
  * while a new currency or period loads, the affected cards and panels show
    placeholders, never the previous selection's figures;
  * a failed request shows an error with a retry.

**Company page → Revenue** (the company's own figures; also needs
`opportunities:read`):

* one block per currency: open, weighted with coverage, won and lost;
* a won/lost period (All time, the default, Last 90 days, Year to date);
* the unknown-currency notice;
* no top-companies list.

Amounts are formatted from the decimal strings (`Intl.NumberFormat` on the
string), so large values never pass through a JavaScript float.

## 6. Limitations

* No currency conversion (by design, until a reliable, explicit rate source exists).
* Possible duplicates between manual and CRM opportunities are not detected.
* Stage labels are shown as stored: HubSpot sends internal stage ids
  (readable labels need HubSpot's pipelines API) and stages have no order.
* The by-stage breakdown is shown on the Revenue Command Center (Sprint 5.3a); the
  Customer 360 / pipeline screens are not built yet.
