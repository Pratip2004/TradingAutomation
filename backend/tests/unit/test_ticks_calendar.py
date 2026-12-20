from __future__ import annotations

import json
from datetime import UTC, date, datetime, time
from decimal import Decimal

import pytest

from app.core.calendar import MarketCalendar, us_dst_active
from app.core.clock import IST
from app.core.enums import FeedSegment
from app.instruments.ids import ScripRef
from app.marketdata.ticks import FeedMode, decode_frame, epoch_to_dt, parse_price_message

NOW = datetime(2026, 12, 21, 4, 0, tzinfo=UTC)
NSE = ScripRef.parse("NSE:2885")


def resolver(token: str) -> ScripRef | None:
    return {"2885": NSE}.get(token)


def test_decode_double_encoded() -> None:
    inner = {"mode": "ltp", "instrument": "2885", "timestamp": 1, "data": {"ltp": 1}}
    assert decode_frame(json.dumps(json.dumps(inner))) == inner
    assert decode_frame(json.dumps(inner)) == inner
    assert decode_frame(json.dumps(inner).encode()) == inner


def test_parse_ltp_uses_server_ts_and_bare_token() -> None:
    t = parse_price_message(
        {"mode": "ltp", "instrument": "2885", "timestamp": 1750138351089, "data": {"ltp": 1426}},
        resolver,
        NOW,
    )
    assert t is not None and t.ref == NSE and t.ltp == Decimal(1426)
    assert not t.ts_is_exchange
    assert t.ts == datetime.fromtimestamp(1750138351.089, tz=UTC)


def test_parse_full_prefers_ltt() -> None:
    t = parse_price_message(
        {
            "mode": "full",
            "instrument": "2885",
            "timestamp": 1750138351089,
            "data": {
                "ltp": 1426,
                "ltt": 1750138350000,
                "volume": 5231877,
                "oi": 0,
                "bid_price": 1425.95,
                "ask_price": 1426.05,
                "open": 1420,
                "high": 1431.5,
                "low": 1418.2,
                "close": 1426,
                "prev_close": 1419.4,
                "ltq": 10,
                "atp": 1424.8,
            },
        },
        resolver,
        NOW,
    )
    assert t is not None and t.ts_is_exchange
    assert t.ts == datetime.fromtimestamp(1750138350, tz=UTC)
    assert t.volume == 5231877 and t.bid == Decimal("1425.95") and t.prev_close == Decimal("1419.4")


def test_quote_close_is_ltp() -> None:
    t = parse_price_message(
        {
            "mode": "quote",
            "instrument": "2885",
            "timestamp": 1,
            "data": {"close": 1426, "prev_close": 1419.4},
        },
        resolver,
        NOW,
    )
    assert t is not None and t.ltp == Decimal(1426) and t.mode is FeedMode.QUOTE


def test_depth_levels() -> None:
    t = parse_price_message(
        {
            "mode": "depth",
            "instrument": "2885",
            "timestamp": 1,
            "data": {
                "bids": [{"price": 1425.95, "quantity": 120}],
                "asks": [{"price": 1426.05, "quantity": 85}],
            },
        },
        resolver,
        NOW,
    )
    assert t is not None and t.bids[0].quantity == 120 and t.asks[0].price == Decimal("1426.05")


def test_prefixed_instrument_and_unknown() -> None:
    t = parse_price_message(
        {"mode": "ltp", "instrument": "MCX:1", "timestamp": 1, "data": {"ltp": 1}}, resolver, NOW
    )
    assert t is not None and t.ref == ScripRef.parse("MCX_1")
    assert (
        parse_price_message({"mode": "ltp", "instrument": "999", "data": {"ltp": 1}}, resolver, NOW)
        is None
    )
    assert (
        parse_price_message({"mode": "weird", "instrument": "2885", "data": {}}, resolver, NOW)
        is None
    )
    assert parse_price_message("heartbeat", resolver, NOW) is None


def test_epoch_units() -> None:
    assert epoch_to_dt(1750138350) == epoch_to_dt(1750138350000)
    assert epoch_to_dt(None) is None and epoch_to_dt("x") is None and epoch_to_dt(0) is None


cal = MarketCalendar(holidays={"NSE": {date(2026, 12, 25)}})


@pytest.mark.parametrize(
    ("seg", "ist", "open_"),
    [
        (FeedSegment.NIDX, datetime(2026, 12, 21, 9, 14, tzinfo=IST), False),
        (FeedSegment.NIDX, datetime(2026, 12, 21, 9, 15, tzinfo=IST), True),
        (FeedSegment.NFO, datetime(2026, 12, 21, 15, 29, tzinfo=IST), True),
        (FeedSegment.NFO, datetime(2026, 12, 21, 15, 30, tzinfo=IST), False),
        (FeedSegment.MCX, datetime(2026, 12, 21, 9, 0, tzinfo=IST), True),
        (FeedSegment.MCX, datetime(2026, 12, 21, 23, 54, tzinfo=IST), True),  # winter: 23:55
        (FeedSegment.MCX, datetime(2026, 7, 21, 23, 40, tzinfo=IST), False),  # US DST: 23:30
        (FeedSegment.NSE, datetime(2026, 12, 20, 10, 0, tzinfo=IST), False),  # Sunday
        (FeedSegment.NSE, datetime(2026, 12, 25, 10, 0, tzinfo=IST), False),  # holiday
        (FeedSegment.MCX, datetime(2026, 12, 25, 10, 0, tzinfo=IST), True),  # NSE holiday only
    ],
)
def test_sessions(seg: FeedSegment, ist: datetime, open_: bool) -> None:
    assert cal.is_open(seg, ist) is open_


def test_us_dst_transitions_and_anchor() -> None:
    assert us_dst_active(date(2026, 3, 9)) and not us_dst_active(date(2026, 3, 7))
    assert us_dst_active(date(2026, 10, 31)) and not us_dst_active(date(2026, 11, 2))
    assert cal.session_open(FeedSegment.MCX, date(2026, 12, 21)).time() == time(9, 0)
    assert cal.session_open(FeedSegment.NFO, date(2026, 12, 21)).time() == time(9, 15)
    no_eve = MarketCalendar(mcx_no_evening={date(2026, 12, 24)})
    s = no_eve.session(FeedSegment.MCX, date(2026, 12, 24))
    assert s is not None and s[1].time() == time(17, 0)
