from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.core.money import format_inr, paise_to_rupees, round_to_tick, to_decimal


@pytest.mark.parametrize(
    ("v", "out"),
    [
        (Decimal("123456.78"), "₹1,23,456.78"),
        (Decimal("-1234567.891"), "-₹12,34,567.89"),
        (Decimal("999"), "₹999.00"),
        (Decimal("1000"), "₹1,000.00"),
        (Decimal("0"), "₹0.00"),
    ],
)
def test_format_inr(v: Decimal, out: str) -> None:
    assert format_inr(v) == out


def test_to_decimal() -> None:
    assert to_decimal("1,23,456.50") == Decimal("123456.50")
    assert to_decimal(0.1) == Decimal("0.1")
    assert to_decimal(5) == Decimal(5)
    with pytest.raises(ValueError):
        to_decimal(True)
    with pytest.raises(ValueError):
        to_decimal("abc")


def test_paise() -> None:
    assert paise_to_rupees(5) == Decimal("0.05")
    assert paise_to_rupees("100") == Decimal(1)


@given(
    price=st.decimals(min_value=Decimal("0.05"), max_value=Decimal(1_000_000), places=4),
    tick=st.sampled_from([Decimal("0.05"), Decimal("0.1"), Decimal(1), Decimal("0.25")]),
)
def test_round_to_tick_property(price: Decimal, tick: Decimal) -> None:
    r = round_to_tick(price, tick)
    assert r % tick == 0
    assert abs(r - price) <= tick / 2
