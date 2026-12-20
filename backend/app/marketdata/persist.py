"""Buffered persistence of closed bars into the Parquet CandleStore."""

from __future__ import annotations

import asyncio
from collections import defaultdict

from app.broker.indstocks.models import Candle
from app.core.enums import CandleInterval
from app.core.logging import get_logger
from app.instruments.ids import ScripRef
from app.marketdata.candles import Bar
from app.marketdata.history import CandleStore

log = get_logger(__name__)


def bar_to_candle(b: Bar) -> Candle:
    return Candle(ts=int(b.start.timestamp()), o=b.open, h=b.high, l=b.low, c=b.close, v=b.volume)


class CandlePersister:
    def __init__(self, store: CandleStore, flush_every_s: float = 30.0) -> None:
        self._store = store
        self._every = flush_every_s
        self._pending: dict[tuple[ScripRef, CandleInterval], list[Bar]] = defaultdict(list)
        self.written = 0

    def add(self, bar: Bar) -> None:
        self._pending[(bar.ref, bar.interval)].append(bar)

    async def flush(self) -> None:
        batch, self._pending = self._pending, defaultdict(list)
        for (ref, iv), bars in batch.items():
            try:
                n = await asyncio.to_thread(
                    self._store.write, ref, iv, [bar_to_candle(b) for b in bars]
                )
                self.written += n
            except Exception as e:
                log.error(
                    "candle_persist_failed", instrument=ref.ws, interval=iv.value, error=repr(e)
                )
                self._pending[(ref, iv)].extend(bars)  # retry next flush

    async def run(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._every)
                await self.flush()
        finally:
            await self.flush()
