from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

from app.broker.indstocks.ws_prices import (
    FeedCapacityError,
    PriceFeedConnection,
    PriceFeedPool,
    normalise_modes,
)
from app.instruments.ids import ScripRef
from app.marketdata.ticks import FeedMode, Tick

GOOD = "good-token-123456"


@dataclass
class FakeFeed:
    """Local stand-in for wss://ws-prices: checks auth, records subscriptions, replays frames."""

    accept_tokens: set[str] = field(default_factory=lambda: {GOOD})
    received: list[dict[str, Any]] = field(default_factory=list)
    connections: int = 0
    rejected: int = 0
    to_send: list[str] = field(default_factory=list)
    drop_after_send: bool = False
    server: Server | None = None

    def process_request(self, conn: ServerConnection, request: Request) -> Response | None:
        if request.headers.get("Authorization") not in self.accept_tokens:
            self.rejected += 1
            # 513 is non-standard (what INDstocks returns), so build the response by hand
            return Response(513, "Unauthorized", Headers([("Content-Length", "0")]), b"")
        return None

    async def handler(self, ws: ServerConnection) -> None:
        self.connections += 1
        msg = json.loads(await ws.recv())
        self.received.append(msg)
        for f in self.to_send:
            await ws.send(f)
        if self.drop_after_send:
            self.drop_after_send = False
            await ws.close()
            return
        async for raw in ws:
            self.received.append(json.loads(raw))

    @property
    def url(self) -> str:
        assert self.server is not None
        port = next(iter(self.server.sockets)).getsockname()[1]
        return f"ws://127.0.0.1:{port}"


@pytest.fixture
async def fake() -> AsyncIterator[FakeFeed]:
    f = FakeFeed()
    async with serve(f.handler, "127.0.0.1", 0, process_request=f.process_request) as server:
        f.server = server
        yield f


def frame(token: str, ltp: float, ltt_ms: int = 1797831000000) -> str:
    inner = {
        "mode": "full",
        "instrument": token,
        "timestamp": ltt_ms + 50,
        "data": {"ltp": ltp, "ltt": ltt_ms, "volume": 10},
    }
    return json.dumps(json.dumps(inner))  # double-encoded, as documented


async def fast_sleep(_: float) -> None:
    await asyncio.sleep(0.01)


async def wait_for(cond: Any, limit_s: float = 3.0) -> None:
    end = asyncio.get_running_loop().time() + limit_s
    while not cond():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


def make_conn(fake: FakeFeed, ticks: list[Tick], **kw: Any) -> PriceFeedConnection:
    token = kw.pop("token", GOOD)

    async def provider() -> str:
        return token

    return PriceFeedConnection(
        "p1",
        url=fake.url,
        token_provider=provider,
        on_tick=ticks.append,
        sleep=fast_sleep,
        ping_interval=5,
        **kw,
    )


async def test_subscribe_receive_and_parse(fake: FakeFeed) -> None:
    ticks: list[Tick] = []
    fake.to_send = [frame("51011", 110.5), "not json at all", json.dumps({"type": "heartbeat"})]
    conn = make_conn(fake, ticks)
    ref = ScripRef.parse("NFO:51011")
    await conn.set_modes(ref, {FeedMode.FULL})
    task = asyncio.create_task(conn.run())
    await wait_for(lambda: len(ticks) == 1 and conn.stats.unparsed == 2)
    assert fake.received[0] == {"action": "subscribe", "mode": "full", "instruments": ["NFO:51011"]}
    assert ticks[0].ref == ref and str(ticks[0].ltp) == "110.5" and ticks[0].ts_is_exchange
    await conn.stop()
    await asyncio.wait_for(task, 3)


async def test_reconnect_resubscribes_and_reports_gap(fake: FakeFeed) -> None:
    ticks: list[Tick] = []
    gaps: list[tuple[list[ScripRef], Any, Any]] = []
    states: list[bool] = []
    fake.drop_after_send = True
    conn = make_conn(
        fake,
        ticks,
        on_gap=lambda r, a, b: gaps.append((r, a, b)),
        on_state=lambda c, up, at: states.append(up),
    )
    ref = ScripRef.parse("MCX:578779")
    await conn.set_modes(ref, {FeedMode.FULL})
    task = asyncio.create_task(conn.run())
    await wait_for(lambda: fake.connections == 2 and len(fake.received) == 2)
    assert fake.received[1]["instruments"] == ["MCX:578779"]
    assert gaps and gaps[0][0] == [ref]
    assert states[:3] == [True, False, True]
    await conn.stop()
    await asyncio.wait_for(task, 3)


async def test_live_subscribe_and_mode_change(fake: FakeFeed) -> None:
    conn = make_conn(fake, [])
    ref = ScripRef.parse("NSE:2885")
    await conn.set_modes(ref, {FeedMode.LTP})
    task = asyncio.create_task(conn.run())
    await wait_for(lambda: len(fake.received) == 1)
    await conn.set_modes(ref, {FeedMode.FULL, FeedMode.DEPTH})
    await wait_for(lambda: len(fake.received) == 4)
    acts = {(m["action"], m["mode"]) for m in fake.received[1:]}
    assert acts == {("unsubscribe", "ltp"), ("subscribe", "full"), ("subscribe", "depth")}
    depth = next(m for m in fake.received if m["mode"] == "depth")
    assert depth["level"] == 5
    await conn.set_modes(ref, set())
    await wait_for(lambda: len(fake.received) == 6)
    assert conn.size == 0
    await conn.stop()
    await asyncio.wait_for(task, 3)


async def test_auth_rejection_calls_hook(fake: FakeFeed) -> None:
    calls = {"n": 0}

    async def hook() -> bool:
        calls["n"] += 1
        fake.accept_tokens.add("bad-token")  # simulate a fresh valid token
        return True

    conn = make_conn(fake, [], token="bad-token", on_auth_failure=hook)
    task = asyncio.create_task(conn.run())
    await wait_for(lambda: fake.connections == 1)
    assert calls["n"] == 1 and fake.rejected == 1 and conn.stats.auth_failures == 1
    await conn.stop()
    await asyncio.wait_for(task, 3)


def test_index_modes_normalised() -> None:
    idx = ScripRef.parse("NIDX:40000001")
    assert normalise_modes(idx, {FeedMode.FULL, FeedMode.DEPTH}) == {FeedMode.QUOTE}
    assert normalise_modes(idx, {FeedMode.LTP}) == {FeedMode.LTP}
    assert normalise_modes(ScripRef.parse("NFO:1"), {FeedMode.FULL}) == {FeedMode.FULL}


class StubConn(PriceFeedConnection):
    def __init__(self, conn_id: str, capacity: int) -> None:
        async def provider() -> str:
            return "t"

        super().__init__(
            conn_id,
            url="ws://unused",
            token_provider=provider,
            on_tick=lambda t: None,
            capacity=capacity,
        )


async def test_pool_sharding_collisions_reserve_and_refcount() -> None:
    made: list[StubConn] = []

    def factory(cid: str) -> PriceFeedConnection:
        c = StubConn(cid, capacity=2)
        made.append(c)
        return c

    pool = PriceFeedPool(factory, max_connections=3, reserve=1)  # 2 usable
    nse, bse = ScripRef.parse("NSE:500325"), ScripRef.parse("BSE:500325")  # same bare token
    await pool.subscribe("a", [nse, bse], FeedMode.LTP)
    c1, c2 = pool.connection_of(nse), pool.connection_of(bse)
    assert c1 is not None and c2 is not None and c1 is not c2
    await pool.subscribe("a", [ScripRef.parse("NFO:1"), ScripRef.parse("NFO:2")], FeedMode.FULL)
    assert len(pool.connections) == 2
    with pytest.raises(FeedCapacityError):
        await pool.subscribe("a", [ScripRef.parse("NFO:3")], FeedMode.FULL)

    await pool.subscribe("b", [nse], FeedMode.FULL)
    assert c1.modes_of(nse) == {FeedMode.LTP, FeedMode.FULL}
    await pool.release("a", [nse])
    assert c1.modes_of(nse) == {FeedMode.FULL}
    await pool.release("b")
    assert pool.connection_of(nse) is None and nse not in c1.refs()


def test_pool_rejects_more_than_three_connections() -> None:
    with pytest.raises(ValueError):
        PriceFeedPool(lambda cid: StubConn(cid, 1), max_connections=4)


async def test_headers_sent_without_bearer(fake: FakeFeed) -> None:
    seen: list[Headers] = []
    orig = fake.process_request

    def capture(conn: ServerConnection, req: Request) -> Response | None:
        seen.append(req.headers)
        return orig(conn, req)

    fake.process_request = capture  # type: ignore[method-assign]
    async with serve(fake.handler, "127.0.0.1", 0, process_request=fake.process_request) as srv:
        fake.server = srv
        conn = make_conn(fake, [])
        await conn.set_modes(ScripRef.parse("NSE:1"), {FeedMode.LTP})
        task = asyncio.create_task(conn.run())
        await wait_for(lambda: bool(seen))
        assert seen[0]["Authorization"] == GOOD
        await conn.stop()
        await asyncio.wait_for(task, 3)
