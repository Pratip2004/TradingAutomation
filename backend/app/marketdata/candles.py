"""Candles from ticks (§6.4).

MinuteBarBuilder: 1-minute bars bucketed by tick time (exchange `ltt` when available).
- A bar closes when a tick for a later minute arrives, or on the clock (minute end + grace),
  so illiquid instruments still close their bars. Minutes with no trades produce no bar
  (matches REST, which omits empty minutes).
- Volume = delta of the cumulative day volume between consecutive ticks; the first tick after
  start-up only seeds the baseline (that bar's volume is understated; backfill corrects it).
- Ticks outside the exchange session are ignored; late ticks for an already-closed minute are
  counted and dropped.

BarAggregator: N-minute bars from 1-minute bars, anchored at the session open
(NSE 09:15, MCX 09:00), like the REST historical API. Emits once, when the bucket completes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.core.calendar import MarketCalendar
from app.core.clock import IST
from app.core.enums import CandleInterval
from app.core.logging import get_logger
from app.instruments.ids import ScripRef
from app.marketdata.ticks import Tick

log = get_logger(__name__)

MINUTE = timedelta(minutes=1)

INTERVAL_MINUTES: dict[CandleInterval, int] = {
    CandleInterval.M1: 1,
    CandleInterval.M2: 2,
    CandleInterval.M3: 3,
    CandleInterval.M4: 4,
    CandleInterval.M5: 5,
    CandleInterval.M10: 10,
    CandleInterval.M15: 15,
    CandleInterval.M30: 30,
    CandleInterval.M60: 60,
    CandleInterval.M120: 120,
    CandleInterval.M180: 180,
    CandleInterval.M240: 240,
}
MINUTES_INTERVAL = {v: k for k, v in INTERVAL_MINUTES.items()}


@dataclass(frozen=True, slots=True)
class Bar:
    ref: ScripRef
    interval: CandleInterval
    start: datetime  # UTC, bucket open time
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    oi: int | None = None
    ticks: int = 0
    source: str = "live"  # live | rest

    @property
    def end(self) -> datetime:
        return self.start + timedelta(minutes=INTERVAL_MINUTES[self.interval])


BarCallback = Callable[[Bar], None]


def floor_minute(dt: datetime) -> datetime:
    return dt.astimezone(UTC).replace(second=0, microsecond=0)


@dataclass
class _Building:
    start: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int = 0
    oi: int | None = None
    ticks: int = 0


@dataclass
class _RefState:
    bar: _Building | None = None
    last_closed: datetime | None = None
    cum_volume: int | None = None


@dataclass
class MinuteBarBuilder:
    on_bar: BarCallback
    calendar: MarketCalendar
    grace: timedelta = timedelta(seconds=2)
    late_ticks: int = 0
    _state: dict[ScripRef, _RefState] = field(default_factory=dict)

    def on_tick(self, tick: Tick) -> None:
        if tick.ltp is None:
            return
        if not self.calendar.is_open(tick.ref.segment, tick.ts):
            return
        st = self._state.setdefault(tick.ref, _RefState())
        bucket = floor_minute(tick.ts)
        vol_delta = 0
        if tick.volume is not None:
            if st.cum_volume is not None and tick.volume >= st.cum_volume:
                vol_delta = tick.volume - st.cum_volume
            st.cum_volume = tick.volume
        if st.last_closed is not None and bucket <= st.last_closed:
            self.late_ticks += 1
            return
        b = st.bar
        if b is not None and bucket < b.start:
            self.late_ticks += 1
            return
        if b is not None and bucket > b.start:
            self._close(tick.ref, st)
            b = None
        if b is None:
            st.bar = _Building(
                bucket, tick.ltp, tick.ltp, tick.ltp, tick.ltp, vol_delta, tick.oi, 1
            )
            return
        b.high = max(b.high, tick.ltp)
        b.low = min(b.low, tick.ltp)
        b.close = tick.ltp
        b.volume += vol_delta
        b.ticks += 1
        if tick.oi is not None:
            b.oi = tick.oi

    def on_clock(self, now: datetime) -> None:
        for ref, st in self._state.items():
            if st.bar is not None and now >= st.bar.start + MINUTE + self.grace:
                self._close(ref, st)

    def flush_all(self) -> None:
        for ref, st in self._state.items():
            if st.bar is not None:
                self._close(ref, st)

    def _close(self, ref: ScripRef, st: _RefState) -> None:
        b = st.bar
        assert b is not None
        st.bar = None
        st.last_closed = b.start
        self.on_bar(
            Bar(
                ref,
                CandleInterval.M1,
                b.start,
                b.open,
                b.high,
                b.low,
                b.close,
                b.volume,
                b.oi,
                b.ticks,
            )
        )


@dataclass
class BarAggregator:
    intervals: tuple[CandleInterval, ...]
    calendar: MarketCalendar
    on_bar: BarCallback
    grace: timedelta = timedelta(seconds=3)
    _parts: dict[tuple[ScripRef, CandleInterval, datetime], dict[datetime, Bar]] = field(
        default_factory=dict
    )
    _emitted: dict[tuple[ScripRef, CandleInterval], datetime] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for iv in self.intervals:
            if iv not in INTERVAL_MINUTES or iv is CandleInterval.M1:
                raise ValueError(f"cannot aggregate to {iv}")

    def bucket_start(self, ref: ScripRef, iv: CandleInterval, t: datetime) -> datetime:
        anchor = self.calendar.session_open(ref.segment, t.astimezone(IST).date())
        n = INTERVAL_MINUTES[iv]
        idx = int((t - anchor).total_seconds() // (n * 60))
        return (anchor + timedelta(minutes=idx * n)).astimezone(UTC)

    def on_minute_bar(self, bar: Bar) -> None:
        if bar.interval is not CandleInterval.M1:
            raise ValueError("aggregator consumes 1-minute bars")
        for iv in self.intervals:
            start = self.bucket_start(bar.ref, iv, bar.start)
            done = self._emitted.get((bar.ref, iv))
            if done is not None and start <= done:
                continue  # bucket already emitted (late/backfilled data)
            # a minute for a later bucket closes earlier open buckets of this ref/interval
            for key in [k for k in self._parts if k[0] == bar.ref and k[1] == iv and k[2] < start]:
                self._emit(key)
            key = (bar.ref, iv, start)
            self._parts.setdefault(key, {})[bar.start] = bar
            if bar.start + MINUTE >= start + timedelta(minutes=INTERVAL_MINUTES[iv]):
                self._emit(key)

    def on_clock(self, now: datetime) -> None:
        for key in list(self._parts):
            _, iv, start = key
            if now >= start + timedelta(minutes=INTERVAL_MINUTES[iv]) + self.grace:
                self._emit(key)

    def _emit(self, key: tuple[ScripRef, CandleInterval, datetime]) -> None:
        parts = self._parts.pop(key, None)
        if not parts:
            return
        ref, iv, start = key
        bars = [parts[k] for k in sorted(parts)]
        last = bars[-1]
        agg = Bar(
            ref=ref,
            interval=iv,
            start=start,
            open=bars[0].open,
            high=max(b.high for b in bars),
            low=min(b.low for b in bars),
            close=last.close,
            volume=sum(b.volume for b in bars),
            oi=last.oi,
            ticks=sum(b.ticks for b in bars),
            source="live" if all(b.source == "live" for b in bars) else "mixed",
        )
        self._emitted[(ref, iv)] = start
        self.on_bar(agg)


def rest_bar(bar: Bar) -> Bar:
    return replace(bar, source="rest")
