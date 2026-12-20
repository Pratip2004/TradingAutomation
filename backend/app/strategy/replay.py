"""Deterministic paper replay: one session of recorded 1-minute candles through the real runtime,
OMS, risk gate and PaperBroker (same code path as live paper trading; only the clock and the data
source differ).

Each minute m, for every instrument with a candle at m, ticks walk O → H/L → L/H → C (low first on
an up-candle, high first on a down-candle) between m+0s and m+45s, with `substeps` tick-aligned
prices interpolated along each leg so stops and targets trigger near their level, not at the
candle's extreme. Then the signal instrument's bar is closed (`on_minute_bar`) and the clock moves
to m+1 (`on_time`).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Protocol

import pandas as pd

from app.broker.paper.adapter import PaperBroker
from app.core.clock import FixedClock
from app.instruments.ids import ScripRef
from app.marketdata.quotebook import QuoteBook
from app.strategy.runtime import StrategyRuntime

TICK_OFFSETS = (0, 15, 30, 45)


class MinuteBars(Protocol):
    """1-minute candles of one instrument for one session: columns datetime (tz-aware candle
    start),
    open, high, low, close[, volume]; empty when the instrument has no data."""

    async def __call__(self, ref: ScripRef, day: date) -> pd.DataFrame: ...


@dataclass
class ReplayHarness:
    runtime: StrategyRuntime
    broker: PaperBroker
    quotes: QuoteBook
    clock: FixedClock
    bars: MinuteBars
    subscribed: set[ScripRef] = field(default_factory=set)
    after_minute: Callable[[datetime], Awaitable[None]] | None = None
    substeps: int = 8  # interpolated ticks per leg of the O→H/L→L/H→C path
    _cache: dict[ScripRef, dict[datetime, tuple[float, float, float, float, float]]] = field(
        default_factory=dict
    )
    _day: date | None = None

    async def subscribe(self, refs: list[ScripRef]) -> None:
        """RuntimeDeps.subscribe: load the day's candles for newly needed instruments."""
        for r in refs:
            if r not in self.subscribed:
                self.subscribed.add(r)
                if self._day is not None:
                    await self._load(r, self._day)
                    self._seed(r)

    def _seed(self, ref: ScripRef) -> None:
        """A leg subscribed mid-session gets a first quote: this minute's open (engine: fills at the
        first 1-minute open at/after the entry), else the last close before it — a live feed sends
        the last traded price on subscribe, even for a contract that hasn't traded this minute."""
        now = self.clock.now()
        minute = now.replace(second=0, microsecond=0)
        rows = self._cache.get(ref, {})
        row = rows.get(minute)
        if row is not None:
            self.quotes.update(ref, Decimal(str(row[0])), now)
            return
        earlier = [t for t in rows if t < minute]
        if earlier:
            self.quotes.update(ref, Decimal(str(rows[max(earlier)][3])), now)

    async def _load(self, ref: ScripRef, day: date) -> None:
        df = await self.bars(ref, day)
        rows: dict[datetime, tuple[float, float, float, float, float]] = {}
        vol = df["volume"] if "volume" in df else pd.Series(0.0, index=df.index)
        cols = [df[c].astype(float).tolist() for c in ("open", "high", "low", "close")]
        for i, ts in enumerate(pd.DatetimeIndex(df["datetime"]).to_pydatetime()):
            rows[ts] = (cols[0][i], cols[1][i], cols[2][i], cols[3][i], float(vol.iloc[i] or 0))
        self._cache[ref] = rows

    async def run_day(
        self, day: date, *, until: datetime | None = None, resume_at: datetime | None = None
    ) -> None:
        """Replay `day`. `until`: stop before that minute (a crash/restart point; day orders are
        left working). `resume_at`: continue a day from that minute with a runtime that was already
        started (and recovered) — `start_day` isn't called again."""
        rt = self.runtime
        self._day = day
        self.subscribed.add(rt.signal_ref)
        self.subscribed.add(rt.ref_price_ref)
        for r in list(self.subscribed):
            await self._load(r, day)
        signal = self._cache.get(rt.signal_ref, {})
        if not signal:
            raise ValueError(f"no 1-minute candles for the signal instrument on {day}")
        first = min(signal)
        if resume_at is None:
            self.clock.set(first)
            await rt.start_day(day)
        session = rt.session
        end = session[1] if session else max(signal) + timedelta(minutes=1)
        m = resume_at or first
        while m < end:
            if until is not None and m >= until:
                return
            await self._minute(m)
            m += timedelta(minutes=1)
        await self.broker.expire_day_orders()

    def _path(self, ref: ScripRef, row: tuple[float, float, float, float, float]) -> list[Decimal]:
        """O → L/H → H/L → C, with `substeps` tick-aligned prices along each leg of the path."""
        o, h, lo, c, _v = row
        pts = (o, lo, h, c) if c >= o else (o, h, lo, c)
        contract = self.broker.contracts(ref.segment, ref.security_id)
        tick = contract.tick_size if contract is not None else Decimal("0.05")
        out = [Decimal(str(pts[0]))]
        for a, b in pairwise(pts):
            da, db = Decimal(str(a)), Decimal(str(b))
            for k in range(1, self.substeps):
                px = da + (db - da) * k / self.substeps
                out.append((px / tick).quantize(Decimal(1)) * tick)
            out.append(db)
        return out

    @staticmethod
    def _ordered(refs: set[ScripRef]) -> list[ScripRef]:
        return sorted(refs, key=lambda r: (r.segment.value, r.security_id))

    async def _minute(self, m: datetime) -> None:
        rt = self.runtime
        paths: dict[ScripRef, list[Decimal]] = {}
        for ref in self._ordered(self.subscribed):
            row = self._cache.get(ref, {}).get(m)
            if row is not None:
                paths[ref] = self._path(ref, row)
        steps = 1 + 3 * self.substeps
        span = TICK_OFFSETS[-1]
        for k in range(steps):
            ts = m + timedelta(seconds=span * k / (steps - 1))
            self.clock.set(ts)
            # One snapshot per step, in a fixed order: every quote first, then resting orders fill,
            # then the runtime sees the ticks (independent of set order / hash seed).
            step = [(ref, self.quotes.update(ref, path[k], ts)) for ref, path in paths.items()]
            for ref, q in step:
                await self.broker.on_quote(ref, q)
            for ref, q in step:
                await rt.on_tick(ref, q.ltp, ts)
            await rt.on_time(ts)
            # instruments subscribed during this minute (entry legs) tick from the next step
            for ref in self._ordered(self.subscribed - set(paths)):
                row = self._cache.get(ref, {}).get(m)
                if row is not None:
                    paths[ref] = self._path(ref, row)
        nxt = m + timedelta(minutes=1)
        self.clock.set(nxt)  # the candle is closed (and acted on) at m+1
        sig = self._cache.get(rt.signal_ref, {}).get(m)
        if sig is not None:
            o, h, lo, c, v = sig
            await rt.on_minute_bar(m, o, h, lo, c, v)
        await rt.on_time(nxt)
        if self.after_minute:
            await self.after_minute(nxt)
