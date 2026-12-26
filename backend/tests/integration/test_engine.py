"""Phase 5 step 1: the worker's TradingEngine with Postgres stores, driven by a synthetic live day
(ticks, 1-minute bars and the clock, as the market-data service would feed it), plus the Redis
command handlers' protocol."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pandas as pd
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import tests.unit.test_runtime as base
from app.broker.indstocks.ratelimit import TokenBucket
from app.core.calendar import MarketCalendar
from app.core.clock import IST, FixedClock
from app.core.enums import CandleInterval, Exchange
from app.instruments.contracts import Contract
from app.instruments.ids import ScripRef
from app.marketdata.candles import Bar
from app.marketdata.ticks import FeedMode
from app.oms.pg_store import PostgresOrderStore
from app.risk.limits import HardCaps, RiskLimits
from app.risk.store import PostgresKillStore, RiskLimitsRepository
from app.strategy.repository import (
    DeploymentStatus,
    PostgresRuntimeStateStore,
    StrategyRepository,
)
from app.strategy.state import Phase
from app.trading.bus import CommandServer
from app.trading.engine import EngineDeps, EngineError, TradingEngine

D = Decimal


class FakeFeed:
    def __init__(self) -> None:
        self.watched: dict[str, set[ScripRef]] = {}

    async def watch(self, owner: str, refs: Iterable[ScripRef], mode: FeedMode) -> None:
        self.watched.setdefault(owner, set()).update(refs)

    def is_fresh(self, ref: ScripRef, now: datetime) -> bool:
        return True

    def refs(self) -> set[ScripRef]:
        return set().union(*self.watched.values()) if self.watched else set()


class FakeSink:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.last: dict[str, Any] | None = None

    async def event(self, kind: str, payload: dict[str, Any]) -> None:
        self.events.append((kind, payload))

    async def snapshot(self, payload: dict[str, Any]) -> None:
        self.last = payload


class FakeContracts:
    async def contracts_for(self, exchange: Exchange, root: str) -> list[Contract]:
        return base.CONTRACTS

    async def spot_for(self, exchange: Exchange, root: str) -> Any:
        return SimpleNamespace(feed_segment="NIDX", security_id="40000001")


def _nosleep_bucket() -> TokenBucket:
    async def nosleep(_s: float) -> None:
        return None

    return TokenBucket(8, monotonic=lambda: 0.0, sleep=nosleep)


class World:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], spot: pd.DataFrame) -> None:
        self.clock = FixedClock(datetime.combine(base.DAY, time(9, 0), tzinfo=IST))
        self.feed, self.sink = FakeFeed(), FakeSink()
        self.repo = StrategyRepository(sessions)
        self.spot = spot
        self.cur_spot = float(spot.iloc[0]["open"])
        self.sessions = sessions

        async def history(ref: ScripRef, day: date, minutes: int) -> pd.DataFrame:
            return pd.DataFrame(columns=["datetime", "open", "high", "low", "close", "volume"])

        async def today(ref: ScripRef, day: date) -> pd.DataFrame:
            return pd.DataFrame()

        caps = HardCaps(daily_loss=D(10000), open_positions=10, lots_per_order=10, max_ops=8)
        self.deps = EngineDeps(
            clock=self.clock,
            calendar=MarketCalendar(),
            strategies=self.repo,
            states=PostgresRuntimeStateStore(sessions),
            orders=PostgresOrderStore(sessions),
            kill_store=PostgresKillStore(sessions),
            limits=RiskLimitsRepository(sessions, caps),
            contracts=FakeContracts(),
            history=history,
            today_bars=today,
            feed=self.feed,
            sink=self.sink,
            hard_max_lots_per_order=10,
            paper_funds=D(500000),
            ops_bucket=_nosleep_bucket(),
            seed_quotes=self.seed,
        )
        self.engine = TradingEngine(self.deps)

    async def seed(self, refs: list[ScripRef]) -> dict[ScripRef, Decimal]:
        spot = self.cur_spot
        return {r: D(str(spot if r == base.SPOT else base.price_of(base.BY_ID[r.security_id], spot)))
                for r in refs}  # fmt: skip

    def restart(self) -> None:
        self.engine = TradingEngine(self.deps)

    async def minute(self, i: int) -> None:
        """One live minute: ticks at the open and close of every watched instrument, then the
        candle closes and the clock ticks."""
        row = self.spot.iloc[i]
        m = row["datetime"].to_pydatetime()
        for frac, col in ((0.0, "open"), (40.0, "close")):
            ts = m + timedelta(seconds=frac)
            self.clock.set(ts)
            spot = self.cur_spot = float(row[col])
            for ref in sorted(self.feed.refs(), key=lambda r: r.security_id):
                px = spot if ref == base.SPOT else base.price_of(base.BY_ID[ref.security_id], spot)
                await self.engine.on_tick(ref, D(str(px)), ts)
            await self.engine.on_clock(ts)
        nxt = m + timedelta(minutes=1)
        self.clock.set(nxt)
        await self.engine.on_bar(
            Bar(
                base.SPOT,
                CandleInterval.M1,
                m,
                D(str(row["open"])),
                D(str(row["high"])),
                D(str(row["low"])),
                D(str(row["close"])),
                0,
            )
        )
        await self.engine.on_clock(nxt)

    async def run(self, start: int, end: int) -> None:
        for i in range(start, end):
            await self.minute(i)


def _straddle() -> Any:
    return base._spec("nifty_920_short_straddle", exits__per_leg=None, exits__combined__target=None)


async def _deploy(w: World) -> str:
    sv = await w.repo.create(_straddle())
    dep = await w.repo.create_deployment(sv.strategy_id, sv.version)
    return dep.id


async def test_engine_runs_a_paper_day(sessions: async_sessionmaker[AsyncSession]) -> None:
    w = World(sessions, base.spot_path(base.flat))
    dep_id = await _deploy(w)
    await w.engine.start()
    w.clock.set(datetime.combine(base.DAY, time(9, 14), tzinfo=IST))
    out = await w.engine.start_deployment(dep_id)
    assert out["status"] == "RUNNING" and out["phase"] == Phase.WAITING_ENTRY.value
    assert base.SPOT in w.feed.refs()
    await w.run(0, 30)  # 09:15–09:45: the 09:20 entry
    snap = w.engine.state()
    (d,) = snap["deployments"]
    assert d["phase"] == "IN_POSITION" and len(d["legs"]) == 2
    assert {p["net_qty"] for p in snap["positions"]} == {-65}
    assert any(k == "order" and e["status"] == "FILLED" for k, e in w.sink.events)
    await w.run(30, 375)
    (d,) = w.engine.state()["deployments"]
    assert d["phase"] == "DONE" and d["trades_today"] == 1
    assert {p["net_qty"] for p in w.engine.state()["positions"]} == {0}
    # Phase 6: runtime moments reach the sink (→ outbox → Telegram)
    trade = [e for k, e in w.sink.events if k == "trade"]
    assert all(e["deployment_id"] == dep_id and e["mode"] == "PAPER" and e["name"] for e in trade)
    (closed,) = [e for e in trade if e["type"] == "trade_closed"]
    assert closed["trade"] == 1 and closed["reason"] and "net" in closed
    phases = [e["to"] for e in trade if e["type"] == "phase"]
    assert phases[-1] == "DONE" and "IN_POSITION" in phases


async def test_engine_kill_pause_stop_and_restart(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    w = World(sessions, base.spot_path(base.flat))
    dep_id = await _deploy(w)
    await w.engine.start()
    w.clock.set(datetime.combine(base.DAY, time(9, 14), tzinfo=IST))
    await w.engine.start_deployment(dep_id)
    await w.run(0, 30)
    # pause/resume
    assert (await w.engine.pause(dep_id))["status"] == "PAUSED"
    assert (await w.engine.resume(dep_id))["status"] == "RUNNING"
    # kill from the UI: flattened, halted, persisted
    res = await w.engine.kill_now("UI kill")
    assert res["halted"] == [dep_id]
    await w.run(30, 32)
    state = w.engine.state()
    assert state["kill"]["active"] and {p["net_qty"] for p in state["positions"]} == {0}
    assert (await w.repo.get_deployment(dep_id)).status is DeploymentStatus.HALTED  # type: ignore[union-attr]
    try:
        await w.engine.unhalt(dep_id)
        raise AssertionError("unhalt must refuse while killed")
    except EngineError:
        pass
    # restart: the kill and the halted deployment come back
    w.restart()
    await w.engine.start()
    assert w.engine.kill.active and w.engine.running[dep_id].rt.state.phase is Phase.HALTED
    assert await w.engine.kill_reset()
    out = await w.engine.unhalt(dep_id)
    assert out["status"] == "RUNNING"
    out2 = await w.engine.stop(dep_id)
    assert out2["status"] == "STOPPED" and dep_id not in w.engine.running


async def test_command_server_protocol(sessions: async_sessionmaker[AsyncSession]) -> None:
    w = World(sessions, base.spot_path(base.flat))
    await w.engine.start()

    async def boom(_a: dict[str, Any]) -> Any:
        raise EngineError("nope")

    async def state(_a: dict[str, Any]) -> Any:
        return {"ok": 1}

    srv = CommandServer(None, {"x": boom, "state": state}, clock=w.clock)  # type: ignore[arg-type]
    now = w.clock.now().isoformat()
    assert await srv.handle(f'{{"id": "1", "cmd": "state", "at": "{now}"}}') == (
        "1", {"ok": True, "result": {"ok": 1}})  # fmt: skip
    assert await srv.handle(f'{{"id": "2", "cmd": "x", "at": "{now}"}}') == (
        "2", {"ok": False, "error": "nope"})  # fmt: skip
    old = (w.clock.now() - timedelta(minutes=1)).isoformat()
    assert await srv.handle(f'{{"id": "3", "cmd": "state", "at": "{old}"}}') is None  # stale
    assert await srv.handle("garbage") is None
    assert RiskLimits().deployment_daily_loss == D(3000)
