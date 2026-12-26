"""Worker ⇄ API over Redis.

Commands (API → worker): RPUSH `cmd:worker` {id, cmd, args, at}; the worker replies with
RPUSH `cmd:reply:<id>` {ok, result | error} (expires after 60 s). The API waits a few seconds
for the reply; a command the worker picks up more than COMMAND_TTL after it was sent is dropped
(the caller has already been told the worker didn't answer — it must not act late).

State (worker → API/UI): the engine snapshot is kept in `state:engine` and published on
`stream:snapshot`; events go to `stream:<kind>` (order, deployment_state, kill, alert). The worker
heartbeat is `worker:heartbeat` (ISO time, expires after 15 s).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from redis.asyncio import Redis

from app.core.clock import Clock, SystemClock
from app.core.ids import new_id
from app.core.logging import get_logger
from app.notify.outbox import NOTIFY_KINDS, Outbox

log = get_logger(__name__)

CMD_QUEUE = "cmd:worker"
REPLY_PREFIX = "cmd:reply:"
STATE_KEY = "state:engine"
HEARTBEAT_KEY = "worker:heartbeat"
COMMAND_TTL = timedelta(seconds=15)

Handler = Callable[[dict[str, Any]], Awaitable[Any]]


class CommandError(Exception):
    pass


class WorkerUnavailable(CommandError):
    pass


def _dumps(v: Any) -> str:
    return json.dumps(v, default=str)


class RedisSink:
    """EngineSink on Redis."""

    def __init__(self, redis: Redis, outbox: Outbox | None = None) -> None:
        self.redis = redis
        self.outbox = outbox or Outbox(redis)

    async def event(self, kind: str, payload: dict[str, Any]) -> None:
        try:
            await self.redis.publish(f"stream:{kind}", _dumps(payload))
        except Exception as e:
            log.warning("sink.event_failed", kind=kind, error=str(e))
        if kind in NOTIFY_KINDS:  # also durably to the notifier
            await self.outbox.push(kind, payload)

    async def snapshot(self, payload: dict[str, Any]) -> None:
        raw = _dumps(payload)
        try:
            await self.redis.set(STATE_KEY, raw, ex=60)
            await self.redis.publish("stream:snapshot", raw)
        except Exception as e:
            log.warning("sink.snapshot_failed", error=str(e))


class CommandServer:
    def __init__(
        self, redis: Redis, handlers: dict[str, Handler], clock: Clock | None = None
    ) -> None:
        self.redis = redis
        self.handlers = handlers
        self.clock = clock or SystemClock()

    async def handle(self, raw: str) -> tuple[str, dict[str, Any]] | None:
        try:
            msg = json.loads(raw)
            cid, cmd, args = str(msg["id"]), str(msg["cmd"]), dict(msg.get("args") or {})
            at = datetime.fromisoformat(msg["at"])
        except (ValueError, KeyError, TypeError):
            log.warning("cmd.malformed")
            return None
        if self.clock.now() - at > COMMAND_TTL:
            log.warning("cmd.stale_dropped", cmd=cmd, id=cid, sent=msg["at"])
            return None
        fn = self.handlers.get(cmd)
        if fn is None:
            return cid, {"ok": False, "error": f"unknown command {cmd!r}"}
        log.info("cmd.received", cmd=cmd, id=cid, args=args)
        try:
            return cid, {"ok": True, "result": await fn(args)}
        except Exception as e:  # every failure goes back to the caller
            known = type(e).__name__ in ("EngineError", "CommandError", "KeyError", "ValueError")
            if not known:
                log.exception("cmd.failed", cmd=cmd, id=cid)
            return cid, {"ok": False, "error": str(e) or type(e).__name__}

    async def run(self) -> None:
        while True:
            item = await self.redis.blpop([CMD_QUEUE], timeout=1)
            if item is None:
                continue
            out = await self.handle(str(item[1]))
            if out is None:
                continue
            cid, reply = out
            key = REPLY_PREFIX + cid
            await self.redis.rpush(key, _dumps(reply))
            await self.redis.expire(key, 60)

    async def heartbeat(self) -> None:
        while True:
            await self.redis.set(HEARTBEAT_KEY, self.clock.now().isoformat(), ex=15)
            await asyncio.sleep(5)


class CommandClient:
    def __init__(self, redis: Redis, clock: Clock | None = None) -> None:
        self.redis = redis
        self.clock = clock or SystemClock()

    async def call(self, cmd: str, args: dict[str, Any] | None = None, wait_s: int = 10) -> Any:
        if not await self.redis.exists(HEARTBEAT_KEY):
            raise WorkerUnavailable("the trading worker isn't running")
        cid = new_id("cmd")
        msg = {"id": cid, "cmd": cmd, "args": args or {}, "at": self.clock.now().isoformat()}
        await self.redis.rpush(CMD_QUEUE, _dumps(msg))
        item = await self.redis.blpop([REPLY_PREFIX + cid], timeout=wait_s)
        if item is None:
            raise WorkerUnavailable(f"the worker didn't answer {cmd!r} within {wait_s}s")
        reply = json.loads(item[1])
        if not reply.get("ok"):
            raise CommandError(reply.get("error") or "command failed")
        return reply.get("result")

    async def state(self) -> dict[str, Any] | None:
        raw = await self.redis.get(STATE_KEY)
        return json.loads(raw) if raw else None

    async def heartbeat(self) -> str | None:
        v = await self.redis.get(HEARTBEAT_KEY)
        return str(v) if v is not None else None
