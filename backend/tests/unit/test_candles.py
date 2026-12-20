from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.core.calendar import MarketCalendar
from app.core.clock import IST
from app.core.enums import CandleInterval
from app.instruments.ids import ScripRef
from app.marketdata.candles import Bar, BarAggregator, MinuteBarBuilder
from app.marketdata.ticks import FeedMode, Tick

NIFTY = ScripRef.parse("NIDX:40000001")
OPT = ScripRef.parse("NFO:59306")
GOLDM = ScripRef.parse("MCX:578779")
cal = MarketCalendar()


def ist(h: int, m: int, s: int = 0) -> datetime:
    return datetime(2026, 12, 21, h, m, s, tzinfo=IST)


def tick(ref: ScripRef, at: datetime, px: str, vol: int | None = None) -> Tick:
    return Tick(
        ref=ref,
        mode=FeedMode.FULL,
        ts=at,
        ts_is_exchange=True,
        server_ts=at,
        received_at=at,
        ltp=Decimal(px),
        volume=vol,
    )


def builder() -> tuple[MinuteBarBuilder, list[Bar]]:
    out: list[Bar] = []
    return MinuteBarBuilder(out.append, cal), out


def test_minute_bar_ohlc_and_close_on_next_minute() -> None:
    b, out = builder()
    for s, px in [(1, "100"), (20, "105"), (40, "98"), (59, "101")]:
        b.on_tick(tick(OPT, ist(9, 20, s), px))
    assert out == []
    b.on_tick(tick(OPT, ist(9, 21, 0), "102"))
    (bar,) = out
    assert (bar.open, bar.high, bar.low, bar.close, bar.ticks) == (
        Decimal(100),
        Decimal(105),
        Decimal(98),
        Decimal(101),
        4,
    )
    assert bar.start == ist(9, 20).astimezone(UTC)


def test_cumulative_volume_delta() -> None:
    b, out = builder()
    b.on_tick(tick(OPT, ist(9, 20, 1), "1", vol=1000))  # baseline only
    b.on_tick(tick(OPT, ist(9, 20, 30), "1", vol=1150))
    b.on_tick(tick(OPT, ist(9, 21, 5), "1", vol=1400))
    b.on_tick(tick(OPT, ist(9, 22, 0), "1", vol=1400))
    assert [x.volume for x in out] == [150, 250]


def test_clock_closes_illiquid_bar_and_late_ticks_dropped() -> None:
    b, out = builder()
    b.on_tick(tick(OPT, ist(9, 20, 10), "5"))
    b.on_clock(ist(9, 21, 1))
    assert out == []
    b.on_clock(ist(9, 21, 2))
    assert len(out) == 1
    b.on_tick(tick(OPT, ist(9, 20, 59), "6"))  # late
    assert b.late_ticks == 1 and len(out) == 1


def test_out_of_session_ignored() -> None:
    b, out = builder()
    b.on_tick(tick(NIFTY, ist(9, 7), "1"))  # pre-open
    b.on_tick(tick(NIFTY, ist(15, 31), "1"))
    b.flush_all()
    assert out == []


def minute(ref: ScripRef, at: datetime, o: str, h: str, low: str, c: str, v: int = 1) -> Bar:
    return Bar(
        ref,
        CandleInterval.M1,
        at.astimezone(UTC),
        Decimal(o),
        Decimal(h),
        Decimal(low),
        Decimal(c),
        v,
    )


def test_aggregate_5m_emits_on_last_minute() -> None:
    out: list[Bar] = []
    agg = BarAggregator((CandleInterval.M5,), cal, out.append)
    for i, (o, h, low, c) in enumerate(
        [
            ("1", "3", "1", "2"),
            ("2", "4", "2", "3"),
            ("3", "3", "0", "1"),
            ("1", "2", "1", "2"),
            ("2", "2", "2", "2"),
        ]
    ):
        agg.on_minute_bar(minute(NIFTY, ist(9, 15 + i), o, h, low, c, v=10))
    (bar,) = out
    assert bar.start == ist(9, 15).astimezone(UTC)
    assert (bar.open, bar.high, bar.low, bar.close, bar.volume) == (
        Decimal(1),
        Decimal(4),
        Decimal(0),
        Decimal(2),
        50,
    )


def test_aggregate_60m_anchors_nse_0915_and_mcx_0900() -> None:
    out: list[Bar] = []
    agg = BarAggregator((CandleInterval.M60,), cal, out.append)
    assert agg.bucket_start(NIFTY, CandleInterval.M60, ist(10, 14).astimezone(UTC)) == ist(
        9, 15
    ).astimezone(UTC)
    assert agg.bucket_start(NIFTY, CandleInterval.M60, ist(10, 15).astimezone(UTC)) == ist(
        10, 15
    ).astimezone(UTC)
    assert agg.bucket_start(GOLDM, CandleInterval.M60, ist(10, 14).astimezone(UTC)) == ist(
        10, 0
    ).astimezone(UTC)
    # 15:15 bucket is the truncated last NSE hour; closes on the clock
    agg.on_minute_bar(minute(NIFTY, ist(15, 20), "1", "1", "1", "1"))
    agg.on_clock(ist(16, 15, 3))
    assert out[0].start == ist(15, 15).astimezone(UTC)


def test_aggregate_gap_minutes_and_later_bucket_closes_previous() -> None:
    out: list[Bar] = []
    agg = BarAggregator((CandleInterval.M5,), cal, out.append)
    agg.on_minute_bar(minute(OPT, ist(9, 16), "5", "6", "4", "5"))  # sparse option
    agg.on_minute_bar(minute(OPT, ist(9, 22), "7", "7", "7", "7"))
    assert len(out) == 1 and out[0].close == Decimal(5)
    agg.on_minute_bar(minute(OPT, ist(9, 18), "9", "9", "9", "9"))  # late for emitted bucket
    assert len(out) == 1
    agg.on_clock(ist(9, 25, 3))
    assert len(out) == 2 and out[1].start == ist(9, 20).astimezone(UTC)


def test_aggregator_marks_mixed_source() -> None:
    out: list[Bar] = []
    agg = BarAggregator((CandleInterval.M3,), cal, out.append)
    from dataclasses import replace

    agg.on_minute_bar(replace(minute(NIFTY, ist(9, 15), "1", "1", "1", "1"), source="rest"))
    agg.on_minute_bar(minute(NIFTY, ist(9, 16), "1", "1", "1", "1"))
    agg.on_minute_bar(minute(NIFTY, ist(9, 17), "1", "1", "1", "1"))
    assert out[0].source == "mixed"


def test_end_to_end_ticks_to_5m() -> None:
    out5: list[Bar] = []
    agg = BarAggregator((CandleInterval.M5,), cal, out5.append)
    b = MinuteBarBuilder(agg.on_minute_bar, cal)
    t0 = ist(9, 15)
    for sec in range(0, 5 * 60 + 1, 10):
        b.on_tick(tick(NIFTY, t0 + timedelta(seconds=sec), str(100 + sec // 60)))
    assert len(out5) == 1
    assert out5[0].open == Decimal(100) and out5[0].close == Decimal(104)
