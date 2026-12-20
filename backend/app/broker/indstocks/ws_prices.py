"""INDstocks price WebSocket: connection + sharding pool (§6.4).

Facts (docs 2026-12-15 + live probe 2026-12-20):
- `Authorization: <token>` header on the handshake. Bad token → handshake HTTP 513.
- No subscribe ack, no heartbeat seen while markets are closed; protocol ping/pong works.
- ≤3 connections/user, ≤3000 instruments/connection. We keep one connection spare.
- Envelope `instrument` is the bare token → a connection never holds two refs with the same
  bare token (pool places colliding refs on another connection).
- Indices support only ltp/quote. `depth` needs an integer `level` > 0 or is silently ignored.
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from app.core.calendar import INDEX_SEGMENTS
from app.core.clock import Clock, SystemClock
from app.core.logging import get_logger
from app.instruments.ids import ScripRef
from app.marketdata.ticks import FeedMode, Tick, decode_frame, parse_price_message

log = get_logger(__name__)

AUTH_FAILURE_STATUSES = frozenset({401, 403, 513})
DEFAULT_CAPACITY = 3000
DEFAULT_DEPTH_LEVEL = 5
SUBSCRIBE_BATCH = 200  # per-message cap is undocumented; stay modest

TickCallback = Callable[[Tick], None]
StateCallback = Callable[[str, bool, datetime], None]  # conn_id, connected, at
MessageCallback = Callable[[str, datetime], None]  # conn_id, at
GapCallback = Callable[[list[ScripRef], datetime, datetime], None]  # refs, from, to
AuthFailureHook = Callable[[], Awaitable[bool]]
TokenProvider = Callable[[], Awaitable[str]]


class FeedCapacityError(RuntimeError):
    pass


class _Connector(Protocol):
    def __call__(self, uri: str, **kwargs: Any) -> Any: ...


def normalise_modes(ref: ScripRef, modes: set[FeedMode]) -> set[FeedMode]:
    """Indices support only ltp/quote: full → quote, depth dropped."""
    if ref.segment not in INDEX_SEGMENTS:
        return set(modes)
    out: set[FeedMode] = {m for m in modes if m in (FeedMode.LTP, FeedMode.QUOTE)}
    if FeedMode.FULL in modes:
        out.add(FeedMode.QUOTE)
    if FeedMode.DEPTH in modes:
        log.warning("depth_not_supported_for_index", instrument=ref.ws)
    return out


@dataclass
class ConnectionStats:
    connected: bool = False
    connected_at: datetime | None = None
    disconnected_at: datetime | None = None
    last_message_at: datetime | None = None
    messages: int = 0
    ticks: int = 0
    unparsed: int = 0
    reconnects: int = 0
    auth_failures: int = 0
    extra: dict[str, int] = field(default_factory=dict)


class PriceFeedConnection:
    def __init__(
        self,
        conn_id: str,
        *,
        url: str,
        token_provider: TokenProvider,
        on_tick: TickCallback,
        on_state: StateCallback | None = None,
        on_message: MessageCallback | None = None,
        on_gap: GapCallback | None = None,
        on_auth_failure: AuthFailureHook | None = None,
        clock: Clock | None = None,
        capacity: int = DEFAULT_CAPACITY,
        depth_level: int = DEFAULT_DEPTH_LEVEL,
        ping_interval: float = 30.0,
        backoff_max: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        connector: _Connector = connect,
    ) -> None:
        if depth_level <= 0:
            raise ValueError("depth level must be > 0 (else the API silently ignores it)")
        self.conn_id = conn_id
        self._url = url
        self._token_provider = token_provider
        self._on_tick = on_tick
        self._on_state = on_state
        self._on_message = on_message
        self._on_gap = on_gap
        self._on_auth_failure = on_auth_failure
        self._clock = clock or SystemClock()
        self.capacity = capacity
        self._depth_level = depth_level
        self._ping_interval = ping_interval
        self._backoff_max = backoff_max
        self._sleep = sleep
        self._connector = connector
        self._subs: dict[ScripRef, set[FeedMode]] = {}
        self._by_token: dict[str, ScripRef] = {}
        self._ws: ClientConnection | None = None
        self._send_lock = asyncio.Lock()
        self._stopped = asyncio.Event()
        self.stats = ConnectionStats()

    # ------------------------------------------------------------ subscriptions

    @property
    def size(self) -> int:
        return len(self._subs)

    def refs(self) -> list[ScripRef]:
        return list(self._subs)

    def modes_of(self, ref: ScripRef) -> set[FeedMode]:
        return set(self._subs.get(ref, set()))

    def can_accept(self, ref: ScripRef) -> bool:
        if ref in self._subs:
            return True
        return self.size < self.capacity and ref.security_id not in self._by_token

    def _resolve(self, token: str) -> ScripRef | None:
        return self._by_token.get(token)

    async def set_modes(self, ref: ScripRef, modes: set[FeedMode]) -> None:
        """Make the subscription for `ref` exactly `modes` (empty → unsubscribe)."""
        modes = normalise_modes(ref, modes)
        current = self._subs.get(ref, set())
        if not modes and ref not in self._subs:
            return
        if ref not in self._subs and not self.can_accept(ref):
            raise FeedCapacityError(f"{self.conn_id} cannot accept {ref.ws}")
        to_add, to_remove = modes - current, current - modes
        if modes:
            self._subs[ref] = set(modes)
            self._by_token[ref.security_id] = ref
        else:
            self._subs.pop(ref, None)
            self._by_token.pop(ref.security_id, None)
        for m in to_remove:
            await self._send_action("unsubscribe", m, [ref])
        for m in to_add:
            await self._send_action("subscribe", m, [ref])

    async def _send_action(self, action: str, mode: FeedMode, refs: list[ScripRef]) -> None:
        ws = self._ws
        if ws is None or not refs:
            return  # (re)subscribed from desired state on connect
        for i in range(0, len(refs), SUBSCRIBE_BATCH):
            msg: dict[str, Any] = {
                "action": action,
                "mode": mode.value,
                "instruments": [r.ws for r in refs[i : i + SUBSCRIBE_BATCH]],
            }
            if mode is FeedMode.DEPTH:
                msg["level"] = self._depth_level
            async with self._send_lock:
                try:
                    await ws.send(json.dumps(msg))
                except ConnectionClosed:
                    return  # resubscribed on reconnect
            log.info(
                "ws_prices_send",
                conn=self.conn_id,
                action=action,
                mode=mode.value,
                count=len(msg["instruments"]),
            )

    async def _resubscribe_all(self) -> None:
        by_mode: dict[FeedMode, list[ScripRef]] = {}
        for ref, modes in self._subs.items():
            for m in modes:
                by_mode.setdefault(m, []).append(ref)
        for m, refs in by_mode.items():
            await self._send_action("subscribe", m, refs)

    # ------------------------------------------------------------ lifecycle

    async def stop(self) -> None:
        self._stopped.set()
        ws = self._ws
        if ws is not None:
            await ws.close()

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
                    max_queue=4096,
                ) as ws:
                    attempt = 0
                    await self._on_connected(ws)
                    async for raw in ws:
                        self._handle(raw)
            except InvalidStatus as e:
                status = e.response.status_code
                if status in AUTH_FAILURE_STATUSES:
                    self.stats.auth_failures += 1
                    log.warning("ws_prices_auth_rejected", conn=self.conn_id, status=status)
                    if self._on_auth_failure is not None:
                        await self._on_auth_failure()
                else:
                    log.warning("ws_prices_handshake_failed", conn=self.conn_id, status=status)
            except (ConnectionClosed, InvalidHandshake, OSError, TimeoutError) as e:
                log.warning("ws_prices_disconnected", conn=self.conn_id, error=type(e).__name__)
            except asyncio.CancelledError:
                self._mark_disconnected()
                raise
            except Exception as e:  # never let the feed task die silently
                log.error("ws_prices_error", conn=self.conn_id, error=repr(e))
            self._mark_disconnected()
            if self._stopped.is_set():
                break
            delay = min(self._backoff_max, 2.0**attempt) + random.uniform(0, 0.5)  # noqa: S311
            attempt = min(attempt + 1, 6)
            self.stats.reconnects += 1
            await self._sleep(delay)

    async def _on_connected(self, ws: ClientConnection) -> None:
        now = self._clock.now()
        gap_from = self.stats.disconnected_at
        self._ws = ws
        self.stats.connected = True
        self.stats.connected_at = now
        log.info("ws_prices_connected", conn=self.conn_id, instruments=self.size)
        if self._on_state:
            self._on_state(self.conn_id, True, now)
        await self._resubscribe_all()
        if gap_from is not None and self._on_gap and self._subs:
            self._on_gap(self.refs(), gap_from, now)

    def _mark_disconnected(self) -> None:
        self._ws = None
        if self.stats.connected:
            now = self._clock.now()
            self.stats.connected = False
            self.stats.disconnected_at = now
            if self._on_state:
                self._on_state(self.conn_id, False, now)

    def _handle(self, raw: str | bytes) -> None:
        now = self._clock.now()
        self.stats.messages += 1
        self.stats.last_message_at = now
        if self._on_message:
            self._on_message(self.conn_id, now)
        try:
            obj = decode_frame(raw)
            tick = parse_price_message(obj, self._resolve, now)
        except (ValueError, TypeError) as e:
            self.stats.unparsed += 1
            if self.stats.unparsed <= 5:
                log.warning(
                    "ws_prices_unparsed", conn=self.conn_id, error=str(e), sample=str(raw)[:200]
                )
            return
        if tick is None:
            self.stats.unparsed += 1
            if self.stats.unparsed <= 5:
                log.info("ws_prices_non_tick", conn=self.conn_id, sample=str(raw)[:200])
            return
        self.stats.ticks += 1
        self._on_tick(tick)


ConnectionFactory = Callable[[str], PriceFeedConnection]


class PriceFeedPool:
    """Owner-refcounted subscriptions sharded over ≤ (max_connections - reserve) connections."""

    def __init__(
        self, factory: ConnectionFactory, *, max_connections: int = 3, reserve: int = 1
    ) -> None:
        if not 1 <= max_connections <= 3:
            raise ValueError("INDstocks allows at most 3 WebSocket connections per user")
        self._factory = factory
        self._usable = max(1, max_connections - reserve)
        self._conns: list[PriceFeedConnection] = []
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._owners: dict[ScripRef, dict[str, set[FeedMode]]] = {}
        self._assigned: dict[ScripRef, PriceFeedConnection] = {}
        self._lock = asyncio.Lock()
        self._started = False

    @property
    def connections(self) -> list[PriceFeedConnection]:
        return list(self._conns)

    def connection_of(self, ref: ScripRef) -> PriceFeedConnection | None:
        return self._assigned.get(ref)

    def subscriptions(self) -> dict[ScripRef, set[FeedMode]]:
        return {r: c.modes_of(r) for r, c in self._assigned.items()}

    async def start(self) -> None:
        self._started = True
        for c in self._conns:
            self._spawn(c)

    async def stop(self) -> None:
        self._started = False
        for c in self._conns:
            await c.stop()
        for t in self._tasks.values():
            t.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()

    def _spawn(self, c: PriceFeedConnection) -> None:
        if c.conn_id not in self._tasks:
            self._tasks[c.conn_id] = asyncio.create_task(c.run(), name=f"ws-prices-{c.conn_id}")

    def _place(self, ref: ScripRef) -> PriceFeedConnection:
        existing = self._assigned.get(ref)
        if existing is not None:
            return existing
        for c in sorted(self._conns, key=lambda c: c.size):
            if c.can_accept(ref):
                return c
        if len(self._conns) >= self._usable:
            raise FeedCapacityError(
                f"no WebSocket capacity for {ref.ws} ({len(self._conns)} connections in use)"
            )
        c = self._factory(f"p{len(self._conns) + 1}")
        self._conns.append(c)
        if self._started:
            self._spawn(c)
        log.info("ws_prices_connection_added", conn=c.conn_id)
        return c

    def _effective(self, ref: ScripRef) -> set[FeedMode]:
        out: set[FeedMode] = set()
        for modes in self._owners.get(ref, {}).values():
            out |= modes
        return out

    async def subscribe(self, owner: str, refs: Iterable[ScripRef], mode: FeedMode) -> None:
        async with self._lock:
            for ref in refs:
                self._owners.setdefault(ref, {}).setdefault(owner, set()).add(mode)
                conn = self._place(ref)
                self._assigned[ref] = conn
                await conn.set_modes(ref, self._effective(ref))

    async def release(self, owner: str, refs: Iterable[ScripRef] | None = None) -> None:
        async with self._lock:
            targets = (
                list(refs)
                if refs is not None
                else [r for r, o in self._owners.items() if owner in o]
            )
            for ref in targets:
                owners = self._owners.get(ref)
                if not owners or owners.pop(owner, None) is None:
                    continue
                conn = self._assigned.get(ref)
                modes = self._effective(ref)
                if not owners:
                    self._owners.pop(ref, None)
                if conn is not None:
                    await conn.set_modes(ref, modes)
                    if not modes:
                        self._assigned.pop(ref, None)
