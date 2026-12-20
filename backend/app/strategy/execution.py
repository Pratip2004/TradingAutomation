"""Executes the orders for a set of legs (an entry or an exit) through the OMS.

- Stages (hedge_first): entries place buy legs, then sell legs once the buys are filled; exits close
  short legs (buy back) first, then long hedges — the position is never left net-short-naked.
- Order types (execution.entry_order / exit_order):
  MARKET · LIMIT (at LTP, entries only) · LIMIT_CHASE (LTP ± ticks; re-priced every `interval_s`
  up to `max_modifications`, then MARKET or CANCEL). Exits never end in CANCEL: an unfilled exit
  always falls back to MARKET.
- Driven by `on_order` (OMS updates) and `on_time` (heartbeat) — no sleeping, so replays are exact.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from enum import StrEnum

from app.broker.paper.adapter import QuoteSource
from app.core.enums import Mode, OrderStatus, OrderType, Product, Side
from app.core.logging import get_logger
from app.instruments.contracts import Contract
from app.oms.manager import OmsError, OrderManager
from app.oms.models import ManagedOrder, OrderIntent, OrderPurpose
from app.strategy.schema import Execution

log = get_logger(__name__)

FAILED_STATES = frozenset({OrderStatus.REJECTED, OrderStatus.CANCELLED, OrderStatus.EXPIRED})


class BatchStatus(StrEnum):
    WORKING = "WORKING"
    DONE = "DONE"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class LegOrder:
    leg_id: str
    contract: Contract
    side: Side
    qty: int


@dataclass(frozen=True, slots=True)
class LegFill:
    leg_id: str
    order_id: str
    price: Decimal
    qty: int
    ts: datetime


@dataclass
class _Working:
    leg: LegOrder
    order_id: str
    last_priced: datetime
    mods: int = 0
    chasing: bool = False


def _round(price: Decimal, tick: Decimal, up: bool) -> Decimal:
    steps = (price / tick).quantize(Decimal(1), rounding=ROUND_CEILING if up else ROUND_FLOOR)
    return max(steps * tick, tick).quantize(tick)


@dataclass
class LegBatch:
    oms: OrderManager
    quotes: QuoteSource
    execution: Execution
    deployment_id: str
    mode: Mode
    purpose: OrderPurpose
    stages: list[list[LegOrder]]
    on_fill: Callable[[LegFill], None] | None = None
    # (leg_id, internal order id), awaited before the order reaches the broker
    on_placed: Callable[[str, str], Awaitable[None]] | None = None
    basket_id: str | None = None  # the risk gate's margin approval for this entry
    status: BatchStatus = BatchStatus.WORKING
    fills: dict[str, LegFill] = field(default_factory=dict)
    failure: str | None = None
    _stage: int = -1
    _working: dict[str, _Working] = field(default_factory=dict)

    @property
    def is_entry(self) -> bool:
        return self.purpose is OrderPurpose.ENTRY

    @property
    def order_ids(self) -> list[str]:
        return [w.order_id for w in self._working.values()]

    @classmethod
    def build(
        cls,
        legs: list[LegOrder],
        *,
        hedge_first: bool,
        **kw: object,
    ) -> LegBatch:
        # Entries: buy (hedge) legs before sell legs. Exits: buy back shorts before selling longs.
        # Both are "BUY orders first".
        if hedge_first:
            stages = [
                [lg for lg in legs if lg.side is Side.BUY],
                [lg for lg in legs if lg.side is Side.SELL],
            ]
        else:
            stages = [legs]
        return cls(stages=[s for s in stages if s], **kw)  # type: ignore[arg-type]

    async def start(self, now: datetime) -> None:
        await self._next_stage(now)

    # ---------- events ----------

    async def on_order(self, order: ManagedOrder) -> None:
        w = next((w for w in self._working.values() if w.order_id == order.internal_id), None)
        if w is None or self.status is not BatchStatus.WORKING:
            return
        if order.status is OrderStatus.FILLED:
            assert order.avg_price is not None
            fill = LegFill(
                w.leg.leg_id,
                order.internal_id,
                order.avg_price,
                order.filled_qty,
                order.updated_at or self.oms.clock.now(),
            )
            self.fills[w.leg.leg_id] = fill
            del self._working[w.leg.leg_id]
            if self.on_fill:
                self.on_fill(fill)
            if not self._working:
                await self._next_stage(fill.ts)
        elif order.status in FAILED_STATES or order.status is OrderStatus.UNKNOWN:
            if w.chasing and order.status is OrderStatus.CANCELLED:
                return  # our own cancel before going MARKET (replacement placed in on_time)
            if order.status is OrderStatus.UNKNOWN:
                return  # ambiguous: the reconciler will settle it
            if not self.is_entry and order.status is OrderStatus.REJECTED:
                self._fail(f"exit order for {w.leg.leg_id} rejected: {order.reason}")
                return
            self._fail(f"{w.leg.leg_id} order {order.status}: {order.reason}")

    async def on_time(self, now: datetime) -> None:
        if self.status is not BatchStatus.WORKING:
            return
        policy = self.execution.entry_order if self.is_entry else self.execution.exit_order
        if policy != "LIMIT_CHASE":
            return
        ch = self.execution.chase
        for w in list(self._working.values()):
            if now - w.last_priced < timedelta(seconds=ch.interval_s):
                continue
            order = await self.oms.store.get(w.order_id)
            if order is None or order.is_terminal:
                continue
            if w.mods < ch.max_modifications:
                px = self._chase_price(w.leg)
                if px is not None and px != order.limit_price:
                    try:
                        await self.oms.modify(w.order_id, limit_price=px)
                        w.mods += 1
                    except OmsError as e:
                        log.warning("exec.modify_failed", order_id=w.order_id, error=str(e))
                w.last_priced = now
                continue
            then = "MARKET" if not self.is_entry else ch.then
            w.chasing = True
            try:
                await self.oms.cancel(w.order_id)
            except OmsError:
                continue  # filled meanwhile
            if then == "CANCEL":
                self._fail(f"{w.leg.leg_id}: not filled after {ch.max_modifications} modifications")
                return
            await self._place(w, OrderType.MARKET, None, now)
            w.chasing = False

    async def abort(self) -> None:
        """Cancel whatever this batch still has working (after a failure or a kill)."""
        if self.status is BatchStatus.WORKING:
            self.status, self.failure = BatchStatus.FAILED, self.failure or "aborted"
        for w in list(self._working.values()):
            order = await self.oms.store.get(w.order_id) if w.order_id else None
            if order is not None and not order.is_terminal:
                try:
                    await self.oms.cancel(w.order_id)
                except OmsError as e:
                    log.warning("exec.abort_cancel_failed", order_id=w.order_id, error=str(e))

    # ---------- internals ----------

    def _fail(self, reason: str) -> None:
        self.status, self.failure = BatchStatus.FAILED, reason
        log.warning("exec.batch_failed", deployment_id=self.deployment_id, reason=reason)

    async def _next_stage(self, now: datetime) -> None:
        self._stage += 1
        if self._stage >= len(self.stages):
            self.status = BatchStatus.DONE
            return
        stage = self.stages[self._stage]
        # Register the whole stage first: a leg filling synchronously (paper) must not look like the
        # stage completing while its siblings are still unplaced.
        for leg in stage:
            self._working[leg.leg_id] = _Working(leg, order_id="", last_priced=now)
        for leg in stage:
            if self.status is not BatchStatus.WORKING:
                return
            w = self._working.get(leg.leg_id)
            if w is not None and not w.order_id:
                await self._place_initial(w, now)

    async def _place_initial(self, w: _Working, now: datetime) -> None:
        policy = self.execution.entry_order if self.is_entry else self.execution.exit_order
        px = None if policy == "MARKET" else self._limit_price(w.leg, chase=policy == "LIMIT_CHASE")
        if px is None:  # MARKET, or no quote: let the broker price it (protection band)
            await self._place(w, OrderType.MARKET, None, now)
        else:
            await self._place(w, OrderType.LIMIT, px, now)

    def _limit_price(self, leg: LegOrder, *, chase: bool) -> Decimal | None:
        q = self.quotes.quote(leg.contract.ref)
        if q is None:
            return None
        tick = leg.contract.tick_size
        ticks = self.execution.chase.ticks if chase else 0
        if leg.side is Side.BUY:
            return _round(q.ltp + ticks * tick, tick, up=True)
        return _round(q.ltp - ticks * tick, tick, up=False)

    def _chase_price(self, leg: LegOrder) -> Decimal | None:
        return self._limit_price(leg, chase=True)

    async def _place(
        self, w: _Working, otype: OrderType, price: Decimal | None, now: datetime
    ) -> None:
        leg = w.leg
        intent = OrderIntent(
            deployment_id=self.deployment_id,
            leg_id=leg.leg_id,
            contract=leg.contract,
            side=leg.side,
            qty=leg.qty,
            order_type=otype,
            product=Product(self.execution.product),
            mode=self.mode,
            purpose=self.purpose,
            limit_price=price,
            basket_id=self.basket_id if self.is_entry else None,
        )
        w.last_priced = now

        async def created(o: ManagedOrder) -> None:
            w.order_id = o.internal_id  # before any (synchronous) broker event can arrive
            if self.on_placed:
                await self.on_placed(leg.leg_id, o.internal_id)

        order = await self.oms.submit(intent, on_created=created)
        # Idempotent: a no-op if the OMS listener already delivered this outcome.
        if order.is_terminal:
            await self.on_order(order)
