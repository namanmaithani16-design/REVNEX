"""Revenue intelligence helpers (Sprint 4D-1): exact money, periods, JSON shape."""

from datetime import date
from decimal import Decimal

import pytest

from app.core.exceptions import AppError
from app.modules.revenue.schemas import StatusTotals, WeightedPipeline
from app.modules.revenue.service import _money, validate_period


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "0.00"),  # SUM over no rows is NULL -> zero, never "missing"
        (Decimal("0.025"), "0.03"),  # half UP (banker's rounding would give 0.02)
        (Decimal("0.0249"), "0.02"),
        (Decimal("500.1"), "500.10"),
        (Decimal("9999999999999999.99"), "9999999999999999.99"),  # NUMERIC(18,2) maximum
    ],
)
def test_money_is_exact_and_rounds_half_up_to_cents(value: Decimal | None, expected: str) -> None:
    assert str(_money(value)) == expected


def test_decimal_sums_are_exact_where_floats_are_not() -> None:
    assert 0.1 + 0.2 != 0.3  # the float problem this module avoids
    assert _money(Decimal("0.10") + Decimal("0.20")) == Decimal("0.30")


def test_money_is_serialized_as_decimal_strings() -> None:
    totals = StatusTotals(count=1, amount=_money(Decimal("1000.1")), without_amount=0)
    assert totals.model_dump(mode="json") == {"count": 1, "amount": "1000.10", "without_amount": 0}
    weighted = WeightedPipeline(
        amount=_money(Decimal("50005.00") / 100),
        included_count=1,
        excluded_missing_probability=0,
        excluded_missing_amount=0,
    )
    assert weighted.model_dump(mode="json")["amount"] == "500.05"


def test_period_validation() -> None:
    assert validate_period(None, None).model_dump() == {"closed_from": None, "closed_to": None}
    same_day = validate_period(date(2026, 11, 1), date(2026, 11, 1))
    assert same_day.closed_from == same_day.closed_to
    with pytest.raises(AppError) as caught:
        validate_period(date(2026, 12, 1), date(2026, 11, 1))
    assert caught.value.code == "invalid_period" and caught.value.status_code == 422
