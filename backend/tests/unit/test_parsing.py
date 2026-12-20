from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.core.enums import Exchange, FeedSegment, InstrumentSource
from app.instruments.parsing import parse_expiry, parse_instruments_csv
from tests.conftest import fixture_text


def test_fno_rows_and_tick_in_paise() -> None:
    rows = list(parse_instruments_csv(fixture_text("instruments_fno.csv"), InstrumentSource.FNO))
    assert len(rows) == 3  # broken row skipped
    ce = rows[0]
    assert ce.exchange is Exchange.NSE
    assert ce.feed_segment is FeedSegment.NFO
    assert ce.ref.rest == "NFO_51011"
    assert ce.tick_size == Decimal("0.05")
    assert ce.lot_size == 75
    assert ce.freeze_qty == 1800
    assert ce.expiry_date == date(2026, 12, 24)
    assert ce.strike_price == Decimal(26000)
    assert ce.option_type == "CE"
    assert ce.limits_are_pct is False
    fut = rows[2]
    assert fut.tick_size == Decimal("0.1")
    assert fut.strike_price is None
    assert fut.option_type is None  # "XX" in the CSV


def test_mcx_expiry_format_and_pct_limits() -> None:
    (row,) = parse_instruments_csv(fixture_text("instruments_mcx.csv"), InstrumentSource.MCX)
    assert row.feed_segment is FeedSegment.MCX
    assert row.expiry_date == date(2027, 1, 5)  # MM/DD/YYYY HH:MM
    assert row.tick_size == Decimal(1)
    assert row.limits_are_pct is True
    assert row.general_factor == Decimal(10)


def test_index_by_position() -> None:
    rows = list(
        parse_instruments_csv(fixture_text("instruments_index.csv"), InstrumentSource.INDEX)
    )
    assert [(r.feed_segment, r.security_id, r.trading_symbol) for r in rows] == [
        (FeedSegment.NIDX, "40000001", "NIFTY 50"),
        (FeedSegment.NIDX, "40000002", "NIFTY BANK"),
        (FeedSegment.BIDX, "50000001", "SENSEX"),
    ]


def test_equity_extra_columns() -> None:
    (row,) = parse_instruments_csv(fixture_text("instruments_equity.csv"), InstrumentSource.EQUITY)
    assert row.ref.rest == "NSE_2885"
    assert row.isin == "INE002A01018"
    assert row.tick_size == Decimal("0.1")


def test_missing_required_columns() -> None:
    with pytest.raises(ValueError, match="missing columns"):
        list(parse_instruments_csv("FOO,BAR\n1,2\n", InstrumentSource.FNO))


def test_empty_csv() -> None:
    assert list(parse_instruments_csv("", InstrumentSource.FNO)) == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-12-24", date(2026, 12, 24)),
        ("01/05/2027 23:59", date(2027, 1, 5)),
        ("24-DEC-2026", date(2026, 12, 24)),
        ("24-12-2026", date(2026, 12, 24)),
        ("", None),
        ("0", None),
        ("garbage", None),
    ],
)
def test_parse_expiry(raw: str, expected: date | None) -> None:
    assert parse_expiry(raw) == expected
