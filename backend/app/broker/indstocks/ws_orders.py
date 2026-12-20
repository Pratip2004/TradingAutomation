"""INDstocks order-update WebSocket (§6.7). Phase 2: listen + log + publish; the OMS consumes it
from Phase 3. Frames are double-encoded JSON; sequence by the ENVELOPE timestamp. Missed
updates are not replayed: after a reconnect the reconciler must poll the order book.
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from app.broker.indstocks.mappers import map_ws_status
from app.broker.indstocks.ws_prices import AUTH_FAILURE_STATUSES
from app.core.clock import Clock, SystemClock
from app.core.enums import OrderStatus
from app.core.logging import get_logger
from app.core.money import to_decimal
from app.marketdata.ticks import decode_frame, epoch_to_dt

log = get_logger(__name__)

SUBSCRIBE_MSG = {"action": "subscribe", "mode": "order_update"}


@dataclass(frozen=True, slots=True)
class OrderUpdate:
    order_id: str
    status_code: str
    status: OrderStatus
    envelope_ts: datetime
    oms_ts: datetime | None
    entity_name: str | None
    side: str | None  # docs call it order_type: BUY/SELL
    order_pref: str | None  # EQ / DRV / COM / GTT
    req_quantity: int | None
    requested_lot: int | None
    quantity: int | None
    lot: int | None
    executed_price: Decimal | None
    error_code: int | None
    error_message: str | None
    elapsed_ms: int | None
    raw: dict[str, Any]


def parse_order_update(obj: Any) -> OrderUpdate | None:
    if not isinstance(obj, dict) or obj.get("mode") != "order_update":
        return None
    data = obj.get("data")
    env_ts = epoch_to_dt(obj.get("timestamp"))
    if not isinstance(data, dict) or env_ts is None:
        return None
    oid, code = data.get("order_id"), data.get("order_status")
    if oid is None or code is None:
        return None

    def i(k: str) -> int | None:
        v = data.get(k)
        return None if v is None else int(to_decimal(v))

    px = data.get("executed_price")
    msg = data.get("error_message")
    return OrderUpdate(
        order_id=str(oid),
        status_code=str(code),
        status=map_ws_status(str(code)),
        envelope_ts=env_ts,
        oms_ts=epoch_to_dt(data.get("timestamp")),
        entity_name=data.get("entity_name"),
        side=data.get("order_type"),
        order_pref=data.get("order_pref"),
        req_quantity=i("req_quantity"),
        requested_lot=i("requested_lot"),
        quantity=i("quantity"),
        lot=i("lot"),
        executed_price=None if px is None else to_decimal(px),
        error_code=i("error_code"),
        error_message=None if msg is None or not str(msg).strip() else str(msg),
        elapsed_ms=i("elapsed_time"),
        raw=data,
    )


class _Connector(Protocol):
    def __call__(self, uri: str, **kwargs: Any) -> Any: ...


UpdateCallback = Callable[[OrderUpdate], None]
ReconnectCallback = Callable[[datetime, datetime], None]  # gap from, to → reconcile


class OrderUpdateListener:
    def __init__(
        self,
        *,
        url: str,
        token_provider: Callable[[], Awaitable[str]],
        on_update: UpdateCallback,
        on_reconnect: ReconnectCallback | None = None,
        on_state: Callable[[bool, datetime], None] | None = None,
        on_auth_failure: Callable[[], Awaitable[bool]] | None = None,
        clock: Clock | None = None,
        ping_interval: float = 30.0,
        backoff_max: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        connector: _Connector = connect,
    ) -> None:
        self._url = url
        self._token_provider = token_provider
        self._on_update = on_update
        self._on_reconnect = on_reconnect
        self._on_state = on_state
        self._on_auth_failure = on_auth_failure
        self._clock = clock or SystemClock()
        self._ping_interval = ping_interval
        self._backoff_max = backoff_max
        self._sleep = sleep
        self._connector = connector
        self._stopped = asyncio.Event()
        self._ws: Any = None
        self.connected = False
        self.disconnected_at: datetime | None = None
        self.updates = 0

    async def stop(self) -> None:
        self._stopped.set()
        if self._ws is not None:
            await self._ws.close()

    async def run(self) -> None:
        attempt = 0
        while not self._stopped.is_set():
            try:
                token = await self._token_provider()
                async with self._connector(
                    self._url,
                    additional_headers={"Authorization": token},
                    open_timeout=10,
                    ping_interval=self._ping_interval,
                    ping_timeout=self._ping_interval,
                    close_timeout=5,
                ) as ws:
                    attempt = 0
                    self._ws = ws
                    await ws.send(json.dumps(SUBSCRIBE_MSG))  # exactly once per connection
                    now = self._clock.now()
                    self.connected = True
                    if self._on_state:
                        self._on_state(True, now)
                    log.info("ws_orders_connected")
                    if self.disconnected_at is not None and self._on_reconnect:
                        self._on_reconnect(self.disconnected_at, now)
                    async for raw in ws:
                        self._handle(raw)
            except InvalidStatus as e:
                status = e.response.status_code
                log.warning("ws_orders_handshake_failed", status=status)
                if status in AUTH_FAILURE_STATUSES and self._on_auth_failure:
                    await self._on_auth_failure()
            except (ConnectionClosed, InvalidHandshake, OSError, TimeoutError) as e:
                log.warning("ws_orders_disconnected", error=type(e).__name__)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.error("ws_orders_error", error=repr(e))
            self._ws = None
            if self.connected:
                self.connected = False
                self.disconnected_at = self._clock.now()
                if self._on_state:
                    self._on_state(False, self.disconnected_at)
            if self._stopped.is_set():
                break
            delay = min(self._backoff_max, 2.0**attempt) + random.uniform(0, 0.5)  # noqa: S311
            attempt = min(attempt + 1, 6)
            await self._sleep(delay)

    def _handle(self, raw: str | bytes) -> None:
        try:
            upd = parse_order_update(decode_frame(raw))
        except (ValueError, TypeError) as e:
            log.warning("ws_orders_unparsed", error=str(e), sample=str(raw)[:200])
            return
        if upd is None:
            log.debug("ws_orders_non_update", sample=str(raw)[:200])  # heartbeats etc.
            return
        self.updates += 1
        log.info(
            "order_update",
            order_id=upd.order_id,
            status=upd.status_code,
            mapped=upd.status.value,
            entity=upd.entity_name,
            qty=upd.quantity,
            price=str(upd.executed_price) if upd.executed_price is not None else None,
            error=upd.error_message,
        )
        self._on_update(upd)
