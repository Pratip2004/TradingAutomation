"""REST backfill for feed gaps and start-up warm-up (1-minute bars)."""

from __future__ import annotations

import asyncio
from datetime import datetime

from app.broker.indstocks.client import IndstocksClient
from app.broker.indstocks.models import Candle
from app.core.calendar import MarketCalendar
from app.core.clock import IST
from app.core.enums import CandleInterval
from app.core.logging import get_logger
from app.instruments.ids import ScripRef
from app.marketdata.candles import Bar, BarCallback, floor_minute
from app.marketdata.history import CandleStore

log = get_logger(__name__)


class GapFiller:
    """Fetches 1m bars for [start, end) from REST, stores them, and feeds them onward
    (e.g. to the aggregator) as `source="rest"` bars."""

    def __init__(
        self,
        client: IndstocksClient,
        store: CandleStore,
        calendar: MarketCalendar,
        on_bar: BarCallback | None = None,
    ) -> None:
        self._client = client
        self._candles = store
        self._calendar = calendar
        self._on_bar = on_bar

    async def fill(self, refs: list[ScripRef], start: datetime, end: datetime) -> int:
        start, end = floor_minute(start), floor_minute(end)  # current minute is live
        if end <= start:
            return 0
        in_session = [
            r
            for r in refs
            if (s := self._calendar.session(r.segment, start.astimezone(IST).date())) is not None
            and start < s[1]
            and end > s[0]
        ]
        if not in_session:
            return 0
        total = 0
        for i in range(0, len(in_session), 5):
            batch = in_session[i : i + 5]
            res = await self._client.get_historical(batch, CandleInterval.M1, start, end)
            for ref in batch:
                series = res.data.get(ref.rest)
                candles = [
                    c
                    for c in (series.candles if series else None) or []
                    if start.timestamp() <= c.ts < end.timestamp()
                ]
                if not candles:
                    continue
                total += await self._store(ref, candles)
        log.info(
            "gap_filled",
            instruments=len(in_session),
            bars=total,
            start=start.isoformat(),
            end=end.isoformat(),
        )
        return total

    async def _store(self, ref: ScripRef, candles: list[Candle]) -> int:
        n = await asyncio.to_thread(self._candles.write, ref, CandleInterval.M1, candles)
        if self._on_bar:
            for c in candles:
                self._on_bar(
                    Bar(
                        ref,
                        CandleInterval.M1,
                        c.open_time,
                        c.o,
                        c.h,
                        c.l,
                        c.c,
                        c.v,
                        None,
                        0,
                        "rest",
                    )
                )
        return n
