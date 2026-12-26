"""Durable hand-off from the worker (and token jobs) to the notifier process.

Events are RPUSHed onto `queue:notify` and BLPOPed by the notifier, so they survive a notifier
restart (pub/sub would drop them). The list is capped at MAX_QUEUE; the oldest items go first.
Publishing never raises: a Redis problem must not affect trading.
"""

from __future__ import annotations

import json
from typing import Any

from redis.asyncio import Redis

from app.core.clock import Clock, SystemClock
from app.core.logging import get_logger

log = get_logger(__name__)

NOTIFY_QUEUE = "queue:notify"
NOTIFIER_HEARTBEAT_KEY = "notifier:heartbeat"  # value: "telegram" | "store-only"
MAX_QUEUE = 10_000
# Engine event kinds the notifier turns into alerts.
NOTIFY_KINDS = frozenset(
    {"alert", "order", "deployment_state", "kill", "trade", "feed_status", "report"}
)


class Outbox:
    def __init__(self, redis: Redis, clock: Clock | None = None) -> None:
        self.redis = redis
        self.clock = clock or SystemClock()

    async def push(self, kind: str, payload: dict[str, Any]) -> None:
        item = json.dumps(
            {"kind": kind, "payload": payload, "at": self.clock.now().isoformat()}, default=str
        )
        try:
            pipe = self.redis.pipeline(transaction=False)
            pipe.rpush(NOTIFY_QUEUE, item)
            pipe.ltrim(NOTIFY_QUEUE, -MAX_QUEUE, -1)
            await pipe.execute()
        except Exception as e:
            log.warning("outbox.push_failed", kind=kind, error=str(e))

    async def alert(self, level: str, message: str) -> None:
        """An alert for the UI stream and the notifier (TokenManager's AlertSink signature)."""
        payload = {"level": level, "message": message, "at": self.clock.now().isoformat()}
        log.warning("alert", level=level, message=message)
        try:
            await self.redis.publish("stream:alert", json.dumps(payload))
        except Exception as e:
            log.warning("outbox.publish_failed", error=str(e))
        await self.push("alert", payload)

    async def report(self, title: str, lines: list[str], level: str = "info") -> None:
        await self.push("report", {"title": title, "lines": lines, "level": level})
