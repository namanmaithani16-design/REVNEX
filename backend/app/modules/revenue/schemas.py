"""Revenue intelligence API contracts (Sprint 4D-1).

Money is ``Decimal`` (sent as a decimal string, e.g. ``"48000.00"``) and is
always paired with ONE currency. Nothing here ever holds a total across
currencies, and amounts whose currency is unknown are only counted.
"""

import uuid
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

TOTALS_NOTE = (
    "Amounts are grouped by currency and never added across currencies. "
    "Opportunities without a currency are counted separately and never summed."
)


class StatusTotals(BaseModel):
    count: int = Field(description="Opportunities in this status and currency (period applied).")
    amount: Decimal = Field(description="Exact sum of their known amounts.")
    without_amount: int = Field(description="Counted, but no amount to add.")


class ClosedTotals(StatusTotals):
    without_close_date: int = Field(
        description=(
            "Won/lost opportunities with no actual close date. Included only in all-time "
            "figures: when a period is given they are excluded from count and amount."
        )
    )


class WeightedPipeline(BaseModel):
    """Open amount x probability, only where BOTH are known."""

    amount: Decimal
    included_count: int
    excluded_missing_probability: int
    excluded_missing_amount: int


class CurrencyRevenue(BaseModel):
    currency: str
    open: StatusTotals
    weighted_open: WeightedPipeline
    won: ClosedTotals
    lost: ClosedTotals


class UnknownCurrencyStatus(BaseModel):
    """Counts only: amounts in an unknown currency are never summed."""

    count: int
    with_amount: int


class UnknownCurrencyClosed(UnknownCurrencyStatus):
    without_close_date: int


class UnknownCurrency(BaseModel):
    open: UnknownCurrencyStatus
    won: UnknownCurrencyClosed
    lost: UnknownCurrencyClosed


class Period(BaseModel):
    """Applies to won/lost (by actual close date); open pipeline is always current."""

    closed_from: date | None
    closed_to: date | None


class RevenueSummary(BaseModel):
    currencies: list[CurrencyRevenue]
    unknown_currency: UnknownCurrency
    period: Period
    company_id: uuid.UUID | None
    totals_note: str = TOTALS_NOTE


class StageRow(BaseModel):
    pipeline: str | None
    stage: str | None
    currency: str | None = Field(description="null = unknown currency (amount is then null).")
    count: int
    with_amount: int
    amount: Decimal | None


class PipelineByStage(BaseModel):
    """Open opportunities grouped by (pipeline, stage label, currency).

    Stage labels are shown as stored (CRM stage ids for HubSpot); they have no
    order and never decide an outcome."""

    items: list[StageRow]
    truncated: bool
    totals_note: str = TOTALS_NOTE


class CompanyRevenueRow(BaseModel):
    company_id: uuid.UUID
    company_name: str
    count: int
    amount: Decimal
    without_amount: int


class WithoutCompany(BaseModel):
    count: int
    amount: Decimal


class RevenueByCompany(BaseModel):
    currency: str
    status: str
    period: Period
    items: list[CompanyRevenueRow]
    total: int = Field(description="Companies with at least one matching opportunity.")
    page: int
    page_size: int
    without_company: WithoutCompany
