"""In-process tick fan-out + throttled Redis publisher (§6, TickBus).

publish() is synchronous and never blocks the feed: each subscriber has a bounded queue and
drops its OLDEST tick when full (a strategy always sees the latest price).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from dataclasses import dataclass, field
from typing import Any

from redis.asyncio import Redis

from app.core.logging import get_logger
from app.instruments.ids import ScripRef
from app.marketdata.ticks import Tick
from app.notify.outbox import Outbox

log = get_logger(__name__)

REDIS_LATEST_KEY = "ticks:latest"
CHANNEL_TICK = "stream:tick"
CHANNEL_FEED_STATUS = "stream:feed_status"
CHANNEL_ORDER = "stream:broker_order"  # raw broker order feed; the OMS uses stream:order
CHANNEL_CANDLE = "stream:candle"
REDIS_FEED_STATUS_KEY = "state:feed_status"


@dataclass
class Subscription:
    name: str
    queue: asyncio.Queue[Tick]
    refs: set[ScripRef] | None
    dropped: int = 0


@dataclass
class TickBus:
    default_maxsize: int = 10_000
    latest: dict[ScripRef, Tick] = field(default_factory=dict)
    _subs: dict[str, Subscription] = field(default_factory=dict)

    def subscribe(
        self, name: str, refs: set[ScripRef] | None = None, maxsize: int | None = None
    ) -> asyncio.Queue[Tick]:
        q: asyncio.Queue[Tick] = asyncio.Queue(maxsize or self.default_maxsize)
        self._subs[name] = Subscription(name, q, None if refs is None else set(refs))
        return q

    def set_filter(self, name: str, refs: set[ScripRef] | None) -> None:
        self._subs[name].refs = None if refs is None else set(refs)

    def unsubscribe(self, name: str) -> None:
        self._subs.pop(name, None)

    def dropped(self, name: str) -> int:
        return self._subs[name].dropped

    def publish(self, tick: Tick) -> None:
        self.latest[tick.ref] = tick
        for sub in self._subs.values():
            if sub.refs is not None and tick.ref not in sub.refs:
                continue
            if sub.queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    sub.queue.get_nowait()
                sub.dropped += 1
                if sub.dropped in (1, 100, 10_000):
                    log.warning("tickbus_drop", subscriber=sub.name, dropped=sub.dropped)
            sub.queue.put_nowait(tick)


class RedisPublisher:
    """Mirrors latest ticks to Redis (hash + pub/sub) at ≤ 1/interval per instrument."""

    def __init__(self, redis: Redis, bus: TickBus, interval_s: float = 0.25) -> None:
        self._redis = redis
        self._queue = bus.subscribe("redis-publisher", maxsize=50_000)
        self._interval = interval_s
        self._dirty: dict[ScripRef, Tick] = {}

    async def run(self) -> None:
        while True:
            deadline = asyncio.get_running_loop().time() + self._interval
            while True:
                timeout = deadline - asyncio.get_running_loop().time()
                if timeout <= 0:
                    break
                try:
                    t = await asyncio.wait_for(self._queue.get(), timeout)
                except TimeoutError:
                    break
                self._dirty[t.ref] = t
            if self._dirty:
                await self.flush()

    async def flush(self) -> None:
        batch, self._dirty = self._dirty, {}
        try:
            pipe = self._redis.pipeline(transaction=False)
            for ref, t in batch.items():
                payload = json.dumps(t.to_json())
                pipe.hset(REDIS_LATEST_KEY, ref.ws, payload)
                pipe.publish(CHANNEL_TICK, payload)
            await pipe.execute()
        except Exception as e:  # Redis outage must not affect trading
            log.warning("redis_tick_publish_failed", error=str(e), count=len(batch))

    async def publish_event(self, channel: str, payload: dict[str, Any]) -> None:
        try:
            raw = json.dumps(payload, default=str)
            if channel == CHANNEL_FEED_STATUS:  # the API reads the latest status
                await self._redis.set(REDIS_FEED_STATUS_KEY, raw, ex=120)
                await Outbox(self._redis).push("feed_status", payload)  # notifier: stale/recovered
            await self._redis.publish(channel, raw)
        except Exception as e:
            log.warning("redis_event_publish_failed", channel=channel, error=str(e))
