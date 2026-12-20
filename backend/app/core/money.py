"""Decimal helpers. Money is Decimal in domain + storage."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

PAISE = Decimal("0.01")


def to_decimal(value: object) -> Decimal:
    """Parse API numbers (int/float/str, possibly with Indian-format commas)."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool) or value is None:
        raise ValueError(f"not a number: {value!r}")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value))
    if isinstance(value, str):
        s = value.replace(",", "").strip()
        if not s:
            raise ValueError("empty numeric string")
        try:
            return Decimal(s)
        except InvalidOperation as e:
            raise ValueError(f"not a number: {value!r}") from e
    raise ValueError(f"not a number: {value!r}")


def paise_to_rupees(paise: int | str | Decimal) -> Decimal:
    return (to_decimal(paise) / 100).quantize(Decimal("0.0001")).normalize()


def round_to_tick(price: Decimal, tick: Decimal) -> Decimal:
    if tick <= 0:
        raise ValueError("tick must be positive")
    return ((price / tick).quantize(Decimal(1), rounding=ROUND_HALF_UP) * tick).quantize(tick)


def format_inr(amount: Decimal) -> str:
    """₹1,23,456.78 (Indian grouping)."""
    sign = "-" if amount < 0 else ""
    q = abs(amount).quantize(PAISE, rounding=ROUND_HALF_UP)
    whole, frac = f"{q:.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join([*groups, tail])
    return f"{sign}₹{whole}.{frac}"
