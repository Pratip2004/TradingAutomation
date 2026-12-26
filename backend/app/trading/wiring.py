"""Builds the TradingEngine from the worker's container and pumps the market-data service into it.

Every engine entry point (ticks, bars, the clock, commands) runs under one lock: the engine and
its runtimes are single-threaded state machines.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from datetime import date, datetime
from decimal import Decimal
from typing import Any, TypeVar

import pandas as pd

from app.broker.indstocks.ratelimit import TokenBucket
from app.core.calendar import MarketCalendar
from app.core.clock import Clock
from app.core.container import Container
from app.core.logging import get_logger
from app.instruments.ids import ScripRef
from app.instruments.repository import PostgresInstrumentRepository
from app.marketdata.candles import Bar
from app.marketdata.history import CandleStore, HistoryBackfiller
from app.marketdata.service import MarketDataService
from app.marketdata.ticks import FeedMode
from app.oms.pg_store import PostgresOrderStore
from app.risk.limits import HardCaps
from app.risk.margin import IndstocksMargin
from app.risk.store import PostgresKillStore, RiskLimitsRepository
from app.strategy.paper_replay import CandleSource
from app.strategy.repository import PostgresRuntimeStateStore, StrategyRepository
from app.trading.bus import CommandServer, RedisSink
from app.trading.engine import EngineDeps, TradingEngine

log = get_logger(__name__)
T = TypeVar("T")


class _MdFeed:
    def __init__(self, md: MarketDataService) -> None:
        self.md = md

    async def watch(self, owner: str, refs: Iterable[ScripRef], mode: FeedMode) -> None:
        await self.md.watch(owner, refs, mode)

    def is_fresh(self, ref: ScripRef, now: datetime) -> bool:
        return self.md.health.is_fresh(ref, now)


def build_engine(
    c: Container, md: MarketDataService, clock: Clock, calendar: MarketCalendar
) -> TradingEngine:
    s = c.settings
    store = CandleStore(s.data_dir)
    candles = CandleSource(store, HistoryBackfiller(c.client, store))

    async def history(ref: ScripRef, day: date, minutes: int) -> pd.DataFrame:
        return await candles.history(ref, day, minutes, calendar)

    async def seed_quotes(refs: list[ScripRef]) -> dict[ScripRef, Decimal]:
        res = await c.client.get_quotes(refs, "ltp")
        out: dict[ScripRef, Decimal] = {}
        for r in refs:
            q = res.data.get(r.rest)
            if q is not None and q.live_price is not None:
                out[r] = q.live_price
        return out

    return TradingEngine(
        EngineDeps(
            clock=clock,
            calendar=calendar,
            strategies=StrategyRepository(c.sessions),
            states=PostgresRuntimeStateStore(c.sessions),
            orders=PostgresOrderStore(c.sessions),
            kill_store=PostgresKillStore(c.sessions),
            limits=RiskLimitsRepository(c.sessions, HardCaps.from_settings(s)),
            contracts=PostgresInstrumentRepository(c.sessions),
            history=history,
            today_bars=candles.minute_bars,
            feed=_MdFeed(md),
            sink=RedisSink(c.redis),
            hard_max_lots_per_order=s.hard_max_lots_per_order,
            paper_funds=s.paper_virtual_funds_inr,
            margin=IndstocksMargin(c.client),  # read-only margin calculator
            seed_quotes=seed_quotes,  # read-only quotes
            ops_bucket=TokenBucket(s.global_max_ops),
        )
    )


class EngineRunner:
    """Serialises everything that touches the engine and owns the pump tasks."""

    def __init__(
        self,
        engine: TradingEngine,
        md: MarketDataService,
        redis: Any,
        extra: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] | None = None,
    ) -> None:
        self.engine = engine
        self.extra = dict(extra or {})
        self.md = md
        self.lock = asyncio.Lock()
        self.bars: asyncio.Queue[Bar] = asyncio.Queue(10_000)
        md.add_bar_listener(self._on_bar)
        self.server = CommandServer(redis, self.handlers(), clock=engine.clock)

    def _on_bar(self, bar: Bar) -> None:
        try:
            self.bars.put_nowait(bar)
        except asyncio.QueueFull:
            log.warning("engine.bar_queue_full")

    async def locked(self, fn: Callable[[], Awaitable[T]]) -> T:
        async with self.lock:
            return await fn()

    def handlers(self) -> dict[str, Callable[[dict[str, Any]], Awaitable[Any]]]:
        e = self.engine

        def wrap(
            fn: Callable[[dict[str, Any]], Awaitable[Any]],
        ) -> Callable[[dict[str, Any]], Awaitable[Any]]:
            async def run(args: dict[str, Any]) -> Any:
                return await self.locked(lambda: fn(args))

            return run

        async def limits(_a: dict[str, Any]) -> Any:
            return (await e.reload_limits()).model_dump(mode="json")

        async def state(_a: dict[str, Any]) -> Any:
            return e.state()

        return {
            "deployment.start": wrap(lambda a: e.start_deployment(a["id"])),
            "deployment.pause": wrap(lambda a: e.pause(a["id"])),
            "deployment.resume": wrap(lambda a: e.resume(a["id"])),
            "deployment.stop": wrap(lambda a: e.stop(a["id"])),
            "deployment.unhalt": wrap(lambda a: e.unhalt(a["id"])),
            "kill": wrap(
                lambda a: e.kill_now(a.get("reason") or "manual kill", a.get("scope") or "account")
            ),
            "kill.reset": wrap(
                lambda a: e.kill_reset(a.get("scope") or "account", a.get("reason") or "reset")
            ),
            "limits.reload": wrap(limits),
            "reconcile": wrap(lambda _a: e.reconcile()),
            "state": wrap(state),
            **self.extra,  # non-engine commands (token…); they must return quickly
        }

    async def _ticks(self) -> None:
        q = self.md.bus.subscribe("engine")
        while True:
            t = await q.get()
            if t.ltp is None:
                continue
            await self.locked(lambda t=t: self.engine.on_tick(t.ref, t.ltp, t.ts, t.bid, t.ask))  # type: ignore[misc]

    async def _bars(self) -> None:
        while True:
            bar = await self.bars.get()
            await self.locked(lambda bar=bar: self.engine.on_bar(bar))  # type: ignore[misc]

    async def _clock(self) -> None:
        while True:
            await asyncio.sleep(1)
            try:
                await self.locked(lambda: self.engine.on_clock(self.engine.clock.now()))
            except Exception:
                log.exception("engine.clock_failed")

    async def run(self) -> None:
        await self.locked(self.engine.start)
        tasks = [
            asyncio.create_task(self._ticks(), name="engine-ticks"),
            asyncio.create_task(self._bars(), name="engine-bars"),
            asyncio.create_task(self._clock(), name="engine-clock"),
            asyncio.create_task(self.server.run(), name="engine-commands"),
            asyncio.create_task(self.server.heartbeat(), name="worker-heartbeat"),
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()
