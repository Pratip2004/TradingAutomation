"""Historical candle backfill (REST) + Parquet store (§6.4).

- Max window per call: ≤30minute → 7d; 60–240minute → 15d; day/week/month → 1y.
  Over-range requests silently return only the latest window, so we chunk ourselves.
- start_time/end_time are epoch MS (end exclusive); candle `ts` is epoch SECONDS (open time).
- Store: hive-partitioned Parquet `candles/exchange=SEG/symbol=ID/interval=I/date=YYYY-MM-DD/`.
  Prices stored as decimal128(18,4) (money is Decimal in storage).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from app.broker.indstocks.client import MAX_HISTORICAL_CODES, IndstocksClient
from app.broker.indstocks.models import Candle
from app.core.clock import IST, require_aware
from app.core.enums import CandleInterval
from app.core.logging import get_logger
from app.instruments.ids import ScripRef

log = get_logger(__name__)

_MINUTE_SHORT = {
    CandleInterval.M1,
    CandleInterval.M2,
    CandleInterval.M3,
    CandleInterval.M4,
    CandleInterval.M5,
    CandleInterval.M10,
    CandleInterval.M15,
    CandleInterval.M30,
}
_MINUTE_LONG = {CandleInterval.M60, CandleInterval.M120, CandleInterval.M180, CandleInterval.M240}


def max_window(interval: CandleInterval) -> timedelta:
    if interval in _MINUTE_SHORT:
        return timedelta(days=7)
    if interval in _MINUTE_LONG:
        return timedelta(days=15)
    return timedelta(days=365)


def chunk_range(
    start: datetime, end: datetime, interval: CandleInterval
) -> Iterator[tuple[datetime, datetime]]:
    require_aware(start)
    require_aware(end)
    if end <= start:
        return
    step = max_window(interval)
    cur = start
    while cur < end:
        nxt = min(cur + step, end)
        yield cur, nxt
        cur = nxt


PRICE_TYPE = pa.decimal128(18, 4)
SCHEMA = pa.schema(
    [
        ("ts", pa.timestamp("s", tz="UTC")),
        ("open", PRICE_TYPE),
        ("high", PRICE_TYPE),
        ("low", PRICE_TYPE),
        ("close", PRICE_TYPE),
        ("volume", pa.int64()),
    ]
)
_Q = Decimal("0.0001")


@dataclass(frozen=True, slots=True)
class StoredCandle:
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int


class CandleStore:
    def __init__(self, root: Path) -> None:
        self._root = root / "candles"

    def _dir(self, ref: ScripRef, interval: CandleInterval, day: date) -> Path:
        return (
            self._root
            / f"exchange={ref.segment.value}"
            / f"symbol={ref.security_id}"
            / f"interval={interval.value}"
            / f"date={day.isoformat()}"
        )

    def write(self, ref: ScripRef, interval: CandleInterval, candles: list[Candle]) -> int:
        """Merge into per-IST-date files; idempotent (dedupe on ts, newest wins)."""
        by_day: dict[date, dict[int, Candle]] = {}
        for c in candles:
            day = c.open_time.astimezone(IST).date()
            by_day.setdefault(day, {})[c.ts] = c
        written = 0
        for day, fresh in by_day.items():
            d = self._dir(ref, interval, day)
            path = d / "part.parquet"
            merged: dict[int, StoredCandle] = {}
            if path.exists():
                for sc in self._read_file(path):
                    merged[int(sc.ts.timestamp())] = sc
            for ts, c in fresh.items():
                merged[ts] = StoredCandle(
                    c.open_time,
                    c.o.quantize(_Q),
                    c.h.quantize(_Q),
                    c.l.quantize(_Q),
                    c.c.quantize(_Q),
                    c.v,
                )
            rows = [merged[k] for k in sorted(merged)]
            table = pa.Table.from_pydict(
                {
                    "ts": [r.ts for r in rows],
                    "open": [r.open for r in rows],
                    "high": [r.high for r in rows],
                    "low": [r.low for r in rows],
                    "close": [r.close for r in rows],
                    "volume": [r.volume for r in rows],
                },
                schema=SCHEMA,
            )
            d.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            pq.write_table(table, tmp)
            tmp.replace(path)
            written += len(fresh)
        return written

    @staticmethod
    def _read_file(path: Path) -> list[StoredCandle]:
        t = pq.read_table(path, schema=SCHEMA)
        cols = t.to_pydict()
        return [
            StoredCandle(
                ts=cols["ts"][i].astimezone(UTC),
                open=cols["open"][i],
                high=cols["high"][i],
                low=cols["low"][i],
                close=cols["close"][i],
                volume=cols["volume"][i],
            )
            for i in range(t.num_rows)
        ]

    def read(
        self, ref: ScripRef, interval: CandleInterval, start: date, end: date
    ) -> list[StoredCandle]:
        out: list[StoredCandle] = []
        day = start
        while day <= end:
            path = self._dir(ref, interval, day) / "part.parquet"
            if path.exists():
                out.extend(self._read_file(path))
            day += timedelta(days=1)
        return out


class HistoryBackfiller:
    def __init__(self, client: IndstocksClient, store: CandleStore) -> None:
        self._client = client
        self._store = store

    async def backfill(
        self, refs: list[ScripRef], interval: CandleInterval, start: datetime, end: datetime
    ) -> dict[str, int]:
        counts: dict[str, int] = {r.rest: 0 for r in refs}
        for i in range(0, len(refs), MAX_HISTORICAL_CODES):
            batch = refs[i : i + MAX_HISTORICAL_CODES]
            for a, b in chunk_range(start, end, interval):
                res = await self._client.get_historical(batch, interval, a, b)
                for code, err in res.errors.items():
                    log.warning("historical_missing", code=code, error=err.error_code)
                for ref in batch:
                    series = res.data.get(ref.rest)
                    candles = (series.candles if series else None) or []
                    # guard against silent over-range windows
                    lo, hi = a.timestamp(), b.timestamp()
                    candles = [c for c in candles if lo <= c.ts < hi]
                    if candles:
                        counts[ref.rest] += self._store.write(ref, interval, candles)
                log.info(
                    "backfill_chunk",
                    codes=[r.rest for r in batch],
                    start=a.isoformat(),
                    end=b.isoformat(),
                )
        return counts
