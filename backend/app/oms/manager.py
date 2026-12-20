"""OrderManager — the only holder of the BrokerAdapter (CLAUDE.md rule 4).

- Every intent passes the RiskManager first; rejected intents are recorded as REJECTED orders.
- Global order-rate ceiling: one token bucket (8/s) shared by place, modify and cancel (rule 6).
- Never retries a placement: a timeout/5xx/512 marks the order UNKNOWN + needs_reconcile (rule 5).
- Broker events are matched by broker order id, then by our client tag in `remarks` (WS events can
  arrive before the REST ack returns the id).
- Status only moves forward; terminal states are final. Fills are recorded once per event.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from decimal import Decimal

from app.broker.base import (
    BrokerAdapter,
    BrokerAmbiguous,
    BrokerOrder,
    BrokerPosition,
    BrokerRejection,
    OrderEvent,
    OrderRequest,
)
from app.broker.indstocks.ratelimit import TokenBucket
from app.core.clock import Clock
from app.core.enums import Exchange, OrderStatus, OrderType
from app.core.ids import internal_order_id
from app.core.logging import get_logger
from app.oms.models import Fill, ManagedOrder, OrderIntent, can_transition
from app.oms.store import OrderStore
from app.risk.manager import RiskManager

log = get_logger(__name__)

MAX_MODIFICATIONS = 25

OrderListener = Callable[[ManagedOrder, OrderEvent | None], Awaitable[None]]


def client_tag(internal_id: str, deployment_id: str) -> str:
    """`IA:<order-short>:<deployment-short>` — maps every broker order back to us (≤ 100 chars)."""
    return f"IA:{internal_id.removeprefix('io_')[-12:]}:{deployment_id[-8:]}"


class OmsError(Exception):
    pass


class OrderManager:
    def __init__(
        self,
        adapter: BrokerAdapter,
        store: OrderStore,
        risk: RiskManager,
        *,
        clock: Clock,
        ops_bucket: TokenBucket,
        algo_ids: Mapping[Exchange, str] | None = None,
    ) -> None:
        self._adapter = adapter
        self.store = store
        self.risk = risk
        self.clock = clock
        self.ops = ops_bucket
        self.algo_ids = dict(algo_ids or {})
        self._listeners: list[OrderListener] = []
        adapter.set_event_sink(self.on_broker_event)

    @property
    def mode(self) -> str:
        return self._adapter.mode

    def subscribe(self, listener: OrderListener) -> None:
        self._listeners.append(listener)

    # ---------- commands ----------

    async def submit(
        self,
        intent: OrderIntent,
        *,
        on_created: Callable[[ManagedOrder], Awaitable[None]] | None = None,
    ) -> ManagedOrder:
        if intent.mode != self._adapter.mode:
            raise OmsError(f"{intent.mode} intent sent to a {self._adapter.mode} OMS")
        iid = internal_order_id()
        now = self.clock.now()
        order = ManagedOrder(
            internal_id=iid,
            intent=intent,
            remarks=client_tag(iid, intent.deployment_id),
            limit_price=intent.limit_price,
            qty=intent.qty,
            created_at=now,
            updated_at=now,
        )
        await self.store.add(order)
        if on_created is not None:
            await on_created(order)  # write-ahead: the caller records the id before the broker call
        decision = await self.risk.check(intent, order_id=iid)
        if not decision.ok:
            order.status, order.reason = OrderStatus.REJECTED, f"risk: {decision.reason}"
            await self._changed(order, None)
            return order
        c = intent.contract
        req = OrderRequest(
            security_id=c.security_id,
            exchange=c.exchange,
            segment=intent.segment,
            feed_segment=c.feed_segment,
            side=intent.side,
            qty=intent.qty,
            order_type=intent.order_type,
            product=intent.product,
            limit_price=intent.limit_price if intent.order_type is OrderType.LIMIT else None,
            remarks=order.remarks,
            algo_id=self.algo_ids.get(c.exchange),
        )
        await self.ops.acquire()
        log.info(
            "oms.place",
            order_id=iid,
            deployment_id=intent.deployment_id,
            security_id=c.security_id,
            side=intent.side,
            qty=intent.qty,
            order_type=intent.order_type,
            purpose=intent.purpose,
        )
        try:
            ack = await self._adapter.place_order(req)
        except BrokerRejection as e:
            order = await self._reload(order)
            order.status, order.reason = OrderStatus.REJECTED, str(e)
            await self._changed(order, None)
            return order
        except BrokerAmbiguous as e:
            order = await self._reload(order)
            # Rule 5: never retry; the reconciler resolves it from the order book.
            order.broker_order_id = order.broker_order_id or e.broker_order_id
            order.status, order.needs_reconcile, order.reason = OrderStatus.UNKNOWN, True, str(e)
            await self._changed(order, None)
            log.warning("oms.ambiguous", order_id=iid, broker_order_id=e.broker_order_id)
            return order
        # Events may already have landed (paper fills synchronously): build on the stored copy.
        order = await self._reload(order)
        order.broker_order_id = ack.broker_order_id
        if can_transition(order.status, ack.status):
            order.status = ack.status
        await self._changed(order, None)
        return order

    async def modify(
        self, internal_id: str, *, limit_price: Decimal, qty: int | None = None
    ) -> None:
        o = await self._working(internal_id)
        if o.modifications >= MAX_MODIFICATIONS:
            raise OmsError(f"{internal_id}: {MAX_MODIFICATIONS} modifications already")
        assert o.broker_order_id is not None
        await self.ops.acquire()
        try:
            await self._adapter.modify_order(
                o.broker_order_id, o.intent.segment, qty or o.qty, limit_price
            )
        except BrokerRejection as e:
            raise OmsError(f"modify rejected: {e}") from e
        o = await self._reload(o)
        o.modifications += 1
        o.limit_price, o.qty = limit_price, qty or o.qty
        await self._changed(o, None)

    async def cancel(self, internal_id: str) -> None:
        o = await self._working(internal_id)
        assert o.broker_order_id is not None
        await self.ops.acquire()
        try:
            await self._adapter.cancel_order(o.broker_order_id, o.intent.segment)
        except BrokerRejection as e:
            raise OmsError(f"cancel rejected: {e}") from e

    # ---------- broker events ----------

    async def on_broker_event(self, ev: OrderEvent) -> None:
        o = await self.store.by_broker_id(ev.broker_order_id)
        if o is None and ev.remarks:
            o = await self.store.by_remarks(ev.remarks)
            if o is not None and o.broker_order_id is None:
                o.broker_order_id = ev.broker_order_id
        if o is None:
            log.warning("oms.unmatched_event", broker_order_id=ev.broker_order_id, status=ev.status)
            return
        new_fill = ev.fill_qty > 0 and ev.filled_qty > o.filled_qty
        if not new_fill and not can_transition(o.status, ev.status):
            return
        if new_fill:
            assert ev.fill_price is not None
            await self.store.add_fill(
                Fill(
                    o.internal_id,
                    o.intent.deployment_id,
                    o.intent.leg_id,
                    o.intent.contract.security_id,
                    o.intent.side,
                    ev.fill_qty,
                    ev.fill_price,
                    ev.ts,
                    ev.trade_id,
                )
            )
            o.filled_qty, o.avg_price = ev.filled_qty, ev.avg_price
        if can_transition(o.status, ev.status):
            o.status = ev.status
        if ev.limit_price is not None:
            o.limit_price = ev.limit_price
        o.reason = ev.reason or o.reason
        o.needs_reconcile = False
        o.updated_at = ev.ts
        o.events.append((ev.ts, ev.status))
        log.info(
            "oms.event",
            order_id=o.internal_id,
            broker_order_id=ev.broker_order_id,
            status=o.status,
            filled=o.filled_qty,
        )
        await self._changed(o, ev)

    # ---------- reads for the reconciler ----------

    async def broker_orders(self) -> list[BrokerOrder]:
        return await self._adapter.order_book()

    async def broker_positions(self) -> list[BrokerPosition]:
        return await self._adapter.positions()

    # ---------- internals ----------

    async def _working(self, internal_id: str) -> ManagedOrder:
        o = await self.store.get(internal_id)
        if o is None:
            raise OmsError(f"unknown order {internal_id}")
        if o.is_terminal or o.broker_order_id is None:
            raise OmsError(f"{internal_id} isn't working ({o.status})")
        return o

    async def _reload(self, o: ManagedOrder) -> ManagedOrder:
        """The stored copy of `o` (stores may hand out fresh objects; events update the store)."""
        return await self.store.get(o.internal_id) or o

    async def _changed(self, o: ManagedOrder, ev: OrderEvent | None) -> None:
        o.updated_at = ev.ts if ev else self.clock.now()
        await self.store.update(o, ev)
        for fn in self._listeners:
            await fn(o, ev)
