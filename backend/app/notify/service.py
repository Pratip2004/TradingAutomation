"""The notifier loop: outbox → format → store → send (when the category is enabled)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any, Protocol

from redis.asyncio import Redis

from app.config import Settings
from app.core.clock import Clock, SystemClock
from app.core.logging import get_logger
from app.notify.format import Formatter, Notification
from app.notify.outbox import NOTIFY_QUEUE
from app.notify.store import AlertStore

log = get_logger(__name__)


class Sender(Protocol):
    async def send(self, text: str) -> None: ...


def category_enabled(settings: Settings, category: str) -> bool:
    return {
        "fill": settings.notify_fills,
        "exit": settings.notify_exits,
        "deployment": settings.notify_deployments,
        "report": settings.notify_reports,
    }.get(category, True)  # critical and info always


class Notifier:
    def __init__(
        self,
        *,
        redis: Redis,
        store: AlertStore,
        settings: Settings,
        sender: Sender | None,
        formatter: Formatter | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.redis = redis
        self.store = store
        self.settings = settings
        self.sender = sender
        self.formatter = formatter or Formatter()
        self.clock = clock or SystemClock()

    async def handle(self, raw: str) -> Notification | None:
        try:
            item: dict[str, Any] = json.loads(raw)
            n = self.formatter(str(item.get("kind")), dict(item.get("payload") or {}))
        except Exception as e:  # a malformed item must not stop the loop
            log.warning("notifier.bad_item", error=str(e))
            return None
        if n is None:
            return None
        at = _parse(item.get("at")) or self.clock.now()
        alert_id = await self.store.add(n, at)
        if self.sender is not None and category_enabled(self.settings, n.category):
            try:
                await self.sender.send(n.html())
                await self.store.mark(alert_id, sent_at=self.clock.now(), error=None)
            except Exception as e:
                log.warning("notifier.send_failed", alert_id=alert_id, error=str(e))
                await self.store.mark(alert_id, sent_at=None, error=str(e)[:500])
        return n

    async def run(self) -> None:
        while True:
            try:
                got = await self.redis.blpop([NOTIFY_QUEUE], timeout=1)
            except Exception as e:
                log.warning("notifier.redis_failed", error=str(e))
                await asyncio.sleep(2)
                continue
            if not got:
                continue
            raw = str(got[1])
            try:
                await self.handle(raw)
            except Exception as e:  # e.g. the DB is down: put it back and retry later
                log.warning("notifier.store_failed", error=str(e))
                await self.redis.lpush(NOTIFY_QUEUE, raw)
                await asyncio.sleep(5)


def _parse(v: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(v)) if v else None
    except ValueError:
        return None
