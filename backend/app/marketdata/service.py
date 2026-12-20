"""MarketDataService: wires the worker's market-data pipeline.

feed (ws_prices pool) → TickBus → MinuteBarBuilder → BarAggregator → CandlePersister (Parquet)
                          └→ RedisPublisher (latest ticks, throttled); bars → Redis candle events
FeedHealth watches connections; GapFiller backfills from REST on start-up and after reconnects.
The order-update listener runs alongside (log + publish only in Phase 2).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from redis.asyncio import Redis

from app.broker.indstocks.client import IndstocksClient
from app.broker.indstocks.ws_orders import OrderUpdate, OrderUpdateListener
from app.broker.indstocks.ws_prices import PriceFeedConnection, PriceFeedPool
from app.config import Settings
from app.core.calendar import MarketCalendar
from app.core.clock import IST, Clock, SystemClock
from app.core.enums import CandleInterval
from app.core.logging import get_logger
from app.instruments.ids import ScripRef
from app.marketdata.candles import Bar, BarAggregator, MinuteBarBuilder
from app.marketdata.gapfill import GapFiller
from app.marketdata.health import FeedHealth
from app.marketdata.history import CandleStore
from app.marketdata.persist import CandlePersister
from app.marketdata.tickbus import (
    CHANNEL_CANDLE,
    CHANNEL_FEED_STATUS,
    CHANNEL_ORDER,
    RedisPublisher,
    TickBus,
)
from app.marketdata.ticks import FeedMode, Tick

log = get_logger(__name__)


def parse_intervals(spec: str) -> tuple[CandleInterval, ...]:
    out = [CandleInterval(s.strip()) for s in spec.split(",") if s.strip()]
    return tuple(i for i in out if i is not CandleInterval.M1)


def parse_watchlist(spec: str) -> list[ScripRef]:
    return [ScripRef.parse(s) for s in spec.split(",") if s.strip()]


class MarketDataService:
    def __init__(
        self,
        *,
        settings: Settings,
        client: IndstocksClient,
        token_provider: Callable[[], Awaitable[str]],
        on_auth_failure: Callable[[], Awaitable[bool]],
        redis: Redis | None,
        store: CandleStore,
        calendar: MarketCalendar | None = None,
        clock: Clock | None = None,
        intervals: tuple[CandleInterval, ...] | None = None,
        enable_order_feed: bool = True,
        gap_fill: bool = True,
        connector: Any = None,
    ) -> None:
        self.settings = settings
        self.clock = clock or SystemClock()
        self.calendar = calendar or MarketCalendar()
        self.bus = TickBus()
        self.persister = CandlePersister(store)
        self._events: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(10_000)
        self._tasks: list[asyncio.Task[Any]] = []
        self._bar_listeners: list[Callable[[Bar], None]] = []
        self._gap_fill = gap_fill
        self.publisher = RedisPublisher(redis, self.bus) if redis is not None else None

        self.aggregator = BarAggregator(
            intervals if intervals is not None else parse_intervals(settings.candle_intervals),
            self.calendar,
            self._on_bar,
        )
        self.builder = MinuteBarBuilder(self._on_minute_bar, self.calendar)
        self.gapfiller = GapFiller(client, store, self.calendar, self.aggregator.on_minute_bar)

        extra: dict[str, Any] = {} if connector is None else {"connector": connector}

        def factory(conn_id: str) -> PriceFeedConnection:
            return PriceFeedConnection(
                conn_id,
                url=settings.indstocks_ws_prices_url,
                token_provider=token_provider,
                on_tick=self._on_tick,
                on_state=self._on_conn_state,
                on_message=lambda cid, at: self.health.on_message(cid, at),
                on_gap=self._on_gap,
                on_auth_failure=on_auth_failure,
                clock=self.clock,
                **extra,
            )

        self.pool = PriceFeedPool(
            factory,
            max_connections=settings.ws_max_connections,
            reserve=settings.ws_reserve_connections,
        )

        def refs_of(conn_id: str) -> list[ScripRef]:
            return next((c.refs() for c in self.pool.connections if c.conn_id == conn_id), [])

        def conn_of(ref: ScripRef) -> str | None:
            c = self.pool.connection_of(ref)
            return c.conn_id if c else None

        self.health = FeedHealth(
            self.calendar,
            refs_of,
            conn_of,
            stale_after=timedelta(seconds=settings.feed_stale_seconds),
            on_change=lambda st: self._emit(CHANNEL_FEED_STATUS, {"type": "feed_status", **st}),
        )
        self.orders = (
            OrderUpdateListener(
                url=settings.indstocks_ws_orders_url,
                token_provider=token_provider,
                on_update=self._on_order_update,
                on_reconnect=self._on_order_feed_gap,
                on_auth_failure=on_auth_failure,
                clock=self.clock,
                **extra,
            )
            if enable_order_feed
            else None
        )

    # ------------------------------------------------------------ callbacks

    def add_bar_listener(self, fn: Callable[[Bar], None]) -> None:
        self._bar_listeners.append(fn)

    def _emit(self, channel: str, payload: dict[str, Any]) -> None:
        try:
            self._events.put_nowait((channel, payload))
        except asyncio.QueueFull:
            log.warning("event_queue_full", channel=channel)

    def _on_tick(self, tick: Tick) -> None:
        self.health.on_tick(tick.ref, tick.received_at)
        self.bus.publish(tick)
        self.builder.on_tick(tick)

    def _on_minute_bar(self, bar: Bar) -> None:
        self.aggregator.on_minute_bar(bar)
        self._on_bar(bar)

    def _on_bar(self, bar: Bar) -> None:
        self.persister.add(bar)
        for fn in self._bar_listeners:
            fn(bar)
        self._emit(
            CHANNEL_CANDLE,
            {
                "type": "candle",
                "instrument": bar.ref.ws,
                "interval": bar.interval.value,
                "start": bar.start.isoformat(),
                "open": str(bar.open),
                "high": str(bar.high),
                "low": str(bar.low),
                "close": str(bar.close),
                "volume": bar.volume,
                "source": bar.source,
            },
        )

    def _on_conn_state(self, conn_id: str, connected: bool, at: datetime) -> None:
        self.health.on_state(conn_id, connected, at)

    def _on_gap(self, refs: list[ScripRef], start: datetime, end: datetime) -> None:
        log.warning("feed_gap", instruments=len(refs), start=start.isoformat(), end=end.isoformat())
        if self._gap_fill:
            self._spawn(self.gapfiller.fill(refs, start, end), "gapfill")

    def _on_order_update(self, upd: OrderUpdate) -> None:
        self._emit(
            CHANNEL_ORDER,
            {
                "type": "order",
                "order_id": upd.order_id,
                "status": upd.status.value,
                "status_code": upd.status_code,
                "entity": upd.entity_name,
                "executed_price": str(upd.executed_price) if upd.executed_price else None,
                "ts": upd.envelope_ts.isoformat(),
            },
        )

    def _on_order_feed_gap(self, start: datetime, end: datetime) -> None:
        # Phase 3: trigger the reconciler (order book poll). Updates are not replayed.
        log.warning("order_feed_gap_reconcile_needed", start=start.isoformat(), end=end.isoformat())

    # ------------------------------------------------------------ lifecycle

    def _spawn(self, coro: Awaitable[Any], name: str) -> None:
        async def guarded() -> None:
            try:
                await coro
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.error("task_failed", task=name, error=repr(e))

        self._tasks.append(asyncio.create_task(guarded(), name=name))

    async def watch(self, owner: str, refs: Iterable[ScripRef], mode: FeedMode) -> None:
        refs = list(refs)
        await self.pool.subscribe(owner, refs, mode)
        if self._gap_fill:
            now = self.clock.now()
            for ref in refs:
                s = self.calendar.session(ref.segment, now.astimezone(IST).date())
                if s and s[0] < now:
                    self._spawn(self.gapfiller.fill([ref], s[0], min(now, s[1])), "warmup")

    async def _clock_loop(self) -> None:
        n = 0
        while True:
            await asyncio.sleep(1)
            now = self.clock.now()
            self.builder.on_clock(now)
            self.aggregator.on_clock(now)
            n += 1
            if n % 5 == 0:
                self.health.evaluate(now, [c.conn_id for c in self.pool.connections])

    async def _event_pump(self) -> None:
        while True:
            channel, payload = await self._events.get()
            if self.publisher is not None:
                await self.publisher.publish_event(channel, payload)

    async def start(self) -> None:
        await self.pool.start()
        self._spawn(self.persister.run(), "persister")
        self._spawn(self._clock_loop(), "clock")
        self._spawn(self._event_pump(), "events")
        if self.publisher is not None:
            self._spawn(self.publisher.run(), "redis-publisher")
        if self.orders is not None:
            self._spawn(self.orders.run(), "ws-orders")

    async def stop(self) -> None:
        self.builder.flush_all()
        if self.orders is not None:
            await self.orders.stop()
        await self.pool.stop()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.persister.flush()


def default_store(data_dir: Path) -> CandleStore:
    return CandleStore(data_dir)
