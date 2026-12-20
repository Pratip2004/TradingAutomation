from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import fakeredis.aioredis
import httpx
import respx

from app.api.stream import matches
from app.broker.indstocks.client import IndstocksClient
from app.core.calendar import MarketCalendar
from app.core.clock import IST
from app.core.enums import CandleInterval
from app.instruments.ids import ScripRef
from app.marketdata.candles import Bar
from app.marketdata.gapfill import GapFiller
from app.marketdata.health import FeedHealth, FeedState
from app.marketdata.history import CandleStore
from app.marketdata.tickbus import CHANNEL_TICK, REDIS_LATEST_KEY, RedisPublisher, TickBus
from app.marketdata.ticks import FeedMode, Tick
from tests.conftest import BASE

REF = ScripRef.parse("NFO:51011")
OTHER = ScripRef.parse("NSE:2885")


def tk(ref: ScripRef, px: int) -> Tick:
    now = datetime(2026, 12, 21, 4, 0, tzinfo=UTC)
    return Tick(
        ref=ref,
        mode=FeedMode.LTP,
        ts=now,
        ts_is_exchange=False,
        server_ts=now,
        received_at=now,
        ltp=Decimal(px),
    )


def test_bus_filter_and_drop_oldest() -> None:
    bus = TickBus()
    q = bus.subscribe("s", refs={REF}, maxsize=2)
    for px in (1, 2, 3):
        bus.publish(tk(REF, px))
    bus.publish(tk(OTHER, 9))
    assert q.qsize() == 2 and bus.dropped("s") == 1
    assert [q.get_nowait().ltp for _ in range(2)] == [Decimal(2), Decimal(3)]
    assert bus.latest[OTHER].ltp == Decimal(9)


async def test_redis_publisher_coalesces() -> None:
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    bus = TickBus()
    pub = RedisPublisher(redis, bus)
    ps = redis.pubsub()
    await ps.subscribe(CHANNEL_TICK)
    for px in range(10):
        bus.publish(tk(REF, px))
    q = bus._subs["redis-publisher"].queue
    while not q.empty():
        t = q.get_nowait()
        pub._dirty[t.ref] = t
    await pub.flush()
    latest = json.loads(await redis.hget(REDIS_LATEST_KEY, "NFO:51011"))
    assert latest["ltp"] == "9"
    msgs = []
    for _ in range(5):
        m = await ps.get_message(ignore_subscribe_messages=True, timeout=0.1)
        if m:
            msgs.append(m)
    assert len(msgs) == 1  # 10 ticks → one publish per flush window


def test_feed_health_states() -> None:
    cal = MarketCalendar()
    refs = {"p1": [REF]}
    h = FeedHealth(
        cal, lambda c: refs.get(c, []), lambda r: "p1", stale_after=timedelta(seconds=30)
    )
    open_ = datetime(2026, 12, 21, 10, 0, tzinfo=IST)
    closed = datetime(2026, 12, 20, 10, 0, tzinfo=IST)  # Sunday
    assert h.conn_state("p1", closed) is FeedState.IDLE
    assert h.conn_state("p1", open_) is FeedState.DISCONNECTED
    h.on_state("p1", True, open_ - timedelta(minutes=1))
    h.on_message("p1", open_ - timedelta(seconds=10))
    assert h.conn_state("p1", open_) is FeedState.OK and h.is_fresh(REF, open_)
    assert h.conn_state("p1", open_ + timedelta(seconds=25)) is FeedState.STALE
    assert not h.is_fresh(REF, open_ + timedelta(seconds=25))
    assert h.conn_state("p2", open_) is FeedState.EMPTY
    # connected overnight with no messages: not stale until stale_after past session open
    h2 = FeedHealth(cal, lambda c: refs.get(c, []), lambda r: "p1")
    h2.on_state("p1", True, closed)
    so = datetime(2026, 12, 21, 9, 15, tzinfo=IST)
    assert h2.conn_state("p1", so + timedelta(seconds=10)) is FeedState.OK
    assert h2.conn_state("p1", so + timedelta(seconds=31)) is FeedState.STALE
    changes: list[dict[str, object]] = []
    h.on_change = changes.append
    h.evaluate(open_, ["p1"])
    h.evaluate(open_, ["p1"])
    assert len(changes) == 1 and changes[0]["overall"] == "ok"


@respx.mock
async def test_gapfill_stores_and_forwards(client: IndstocksClient, tmp_path: Path) -> None:
    start = datetime(2026, 12, 21, 10, 0, 30, tzinfo=IST)
    end = datetime(2026, 12, 21, 10, 3, 20, tzinfo=IST)
    t0 = int(datetime(2026, 12, 21, 10, 0, tzinfo=IST).timestamp())
    route = respx.get(f"{BASE}/market/historical/1minute").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "NFO_51011": {
                        "candles": [
                            {"ts": t0 + 60 * i, "o": 1, "h": 2, "l": 1, "c": 2, "v": 5}
                            for i in range(4)
                        ]
                    }
                },
            },
        )
    )
    got: list[Bar] = []
    gf = GapFiller(client, CandleStore(tmp_path), MarketCalendar(), got.append)
    n = await gf.fill([REF], start, end)
    params = route.calls[0].request.url.params
    assert int(params["start_time"]) == t0 * 1000  # floored to the minute
    assert n == 3 and len(got) == 3 and all(b.source == "rest" for b in got)  # 10:03 is live
    assert got[0].interval is CandleInterval.M1
    assert await gf.fill([REF], start - timedelta(days=1), end - timedelta(days=1)) == 0  # Sunday


def test_stream_topic_matching() -> None:
    assert matches({"tick:NSE:2885"}, "tick", {"instrument": "NSE:2885"})
    assert not matches({"tick:NSE:2885"}, "tick", {"instrument": "NSE:1"})
    assert matches({"feed_status"}, "feed_status", {})
    assert matches({"candle"}, "candle", {"instrument": "X"})
