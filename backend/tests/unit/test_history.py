from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path

import httpx
import pytest
import respx

from app.broker.indstocks.client import IndstocksClient
from app.broker.indstocks.models import Candle
from app.core.enums import CandleInterval
from app.instruments.ids import ScripRef
from app.marketdata.history import CandleStore, HistoryBackfiller, chunk_range, max_window
from tests.conftest import BASE


def test_max_window() -> None:
    assert max_window(CandleInterval.M1) == timedelta(days=7)
    assert max_window(CandleInterval.M30) == timedelta(days=7)
    assert max_window(CandleInterval.M60) == timedelta(days=15)
    assert max_window(CandleInterval.M240) == timedelta(days=15)
    assert max_window(CandleInterval.D1) == timedelta(days=365)


def test_chunk_range_covers_exactly() -> None:
    s = datetime(2026, 1, 1, tzinfo=UTC)
    e = datetime(2026, 1, 20, 6, tzinfo=UTC)
    chunks = list(chunk_range(s, e, CandleInterval.M5))
    assert chunks[0][0] == s and chunks[-1][1] == e
    for (_, b), (c, _) in pairwise(chunks):
        assert b == c
    assert all(b - a <= timedelta(days=7) for a, b in chunks)
    assert len(chunks) == 3


def test_chunk_range_rejects_naive() -> None:
    with pytest.raises(ValueError):
        list(chunk_range(datetime(2026, 1, 1), datetime(2026, 1, 2), CandleInterval.M5))  # noqa: DTZ001


def _c(ts: int, close: str) -> Candle:
    return Candle(ts=ts, o=Decimal(100), h=Decimal(101), l=Decimal(99), c=Decimal(close), v=10)


def test_store_roundtrip_and_idempotent_merge(tmp_path: Path) -> None:
    store = CandleStore(tmp_path)
    ref = ScripRef.parse("NIDX_40000001")
    t = int(datetime(2026, 12, 18, 3, 45, tzinfo=UTC).timestamp())  # 09:15 IST
    store.write(ref, CandleInterval.M1, [_c(t, "100.5"), _c(t + 60, "100.6")])
    store.write(ref, CandleInterval.M1, [_c(t + 60, "100.7"), _c(t + 120, "100.8")])
    out = store.read(ref, CandleInterval.M1, date(2026, 12, 18), date(2026, 12, 18))
    assert [c.close for c in out] == [Decimal("100.5"), Decimal("100.7"), Decimal("100.8")]
    assert out[0].ts.tzinfo is not None
    p = (
        tmp_path
        / "candles/exchange=NIDX/symbol=40000001/interval=1minute/date=2026-12-18/part.parquet"
    )
    assert p.exists()


def test_store_partitions_by_ist_date(tmp_path: Path) -> None:
    store = CandleStore(tmp_path)
    ref = ScripRef.parse("MCX_495214")
    # 2026-12-18 23:00 IST == 17:30 UTC; 2026-12-19 00:30 IST == 19:00 UTC on 18th
    a = int(datetime(2026, 12, 18, 17, 30, tzinfo=UTC).timestamp())
    b = int(datetime(2026, 12, 18, 19, 0, tzinfo=UTC).timestamp())
    store.write(ref, CandleInterval.M1, [_c(a, "1"), _c(b, "2")])
    assert len(store.read(ref, CandleInterval.M1, date(2026, 12, 18), date(2026, 12, 18))) == 1
    assert len(store.read(ref, CandleInterval.M1, date(2026, 12, 19), date(2026, 12, 19))) == 1


@respx.mock
async def test_backfiller_chunks_and_filters_over_range(
    client: IndstocksClient, tmp_path: Path
) -> None:
    ref = ScripRef.parse("NSE_2885")
    s = datetime(2026, 12, 1, tzinfo=UTC)
    e = datetime(2026, 12, 15, tzinfo=UTC)
    outside = int((s - timedelta(days=1)).timestamp())

    def handler(request: httpx.Request) -> httpx.Response:
        a = int(request.url.params["start_time"]) // 1000
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "NSE_2885": {
                        "candles": [
                            {"ts": a, "o": 1, "h": 2, "l": 1, "c": 2, "v": 5},
                            {"ts": outside, "o": 1, "h": 2, "l": 1, "c": 2, "v": 5},
                        ]
                    }
                },
            },
        )

    route = respx.get(f"{BASE}/market/historical/5minute").mock(side_effect=handler)
    counts = await HistoryBackfiller(client, CandleStore(tmp_path)).backfill(
        [ref], CandleInterval.M5, s, e
    )
    assert route.call_count == 2  # 14 days / 7-day window
    assert counts == {"NSE_2885": 2}
