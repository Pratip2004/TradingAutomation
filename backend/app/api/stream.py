"""/ws/stream skeleton: relays Redis `stream:*` events to UI clients.

Client → server: {"action": "subscribe"|"unsubscribe", "topics": ["tick:NSE:2885", "feed_status",
"candle:NIDX:40000001", "order"]}. A topic without an instrument matches all events of that type.
Ticks are already throttled to ≤4/s per instrument by the worker's RedisPublisher.
Authenticated with the session cookie (same JWT as REST); closes with 4401 otherwise.
Events: tick, candle, feed_status (market data); snapshot (engine state, ~1/s), order,
deployment_state, kill, alert (trading engine).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from redis.asyncio import Redis

from app.core.logging import get_logger

log = get_logger(__name__)

TYPE_BY_CHANNEL = {
    "stream:tick": "tick",
    "stream:feed_status": "feed_status",
    "stream:candle": "candle",
    "stream:snapshot": "snapshot",
    "stream:order": "order",
    "stream:deployment_state": "deployment_state",
    "stream:kill": "kill",
    "stream:alert": "alert",
}


def matches(topics: set[str], kind: str, payload: dict[str, Any]) -> bool:
    if kind in topics:
        return True
    inst = payload.get("instrument")
    return isinstance(inst, str) and f"{kind}:{inst}" in topics


def build_router(redis: Redis, authorize: Callable[[WebSocket], bool]) -> APIRouter:
    router = APIRouter()

    @router.websocket("/ws/stream")
    async def stream(ws: WebSocket) -> None:
        if not authorize(ws):
            await ws.close(code=4401)
            return
        await ws.accept()
        topics: set[str] = set()
        pubsub = redis.pubsub()
        await pubsub.subscribe(*TYPE_BY_CHANNEL)

        async def pump() -> None:
            async for msg in pubsub.listen():
                if msg.get("type") != "message":
                    continue
                kind = TYPE_BY_CHANNEL.get(msg["channel"])
                if kind is None:
                    continue
                try:
                    payload = json.loads(msg["data"])
                except (TypeError, ValueError):
                    continue
                if matches(topics, kind, payload):
                    await ws.send_json({"event": kind, "data": payload})

        task = asyncio.create_task(pump())
        try:
            while True:
                msg = await ws.receive_json()
                action, req = msg.get("action"), msg.get("topics") or []
                if action == "subscribe":
                    topics.update(str(t) for t in req)
                elif action == "unsubscribe":
                    topics.difference_update(str(t) for t in req)
                await ws.send_json({"event": "subscribed", "topics": sorted(topics)})
        except WebSocketDisconnect:
            pass
        finally:
            task.cancel()
            await pubsub.unsubscribe()
            await pubsub.aclose()

    return router
