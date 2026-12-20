"""PaperBroker: the BrokerAdapter for PAPER mode, on live (or replayed) market data.

It simulates what the real broker does synchronously (validation → BrokerRejection, like a 400) and
asynchronously (fills, cancels, end-of-day expiry → OrderEvents). Prices come from a QuoteSource;
`on_quote()` must be called on every tick of an instrument with working orders so resting LIMITs
can fill (the paper runtime wires the TickBus to it).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import count
from typing import Protocol

from app.broker.base import (
    TERMINAL,
    BrokerOrder,
    BrokerPosition,
    BrokerRejection,
    EventSink,
    OrderAck,
    OrderEvent,
    OrderRequest,
)
from app.broker.paper.fill_model import FillModel, Quote
from app.core.calendar import MarketCalendar
from app.core.clock import Clock
from app.core.enums import FeedSegment, Mode, OrderStatus, OrderType, Product, Segment, Side
from app.core.logging import get_logger
from app.instruments.contracts import Contract
from app.instruments.ids import ScripRef

log = get_logger(__name__)

MAX_MODIFICATIONS = 25
_ID_PREFIX = {Segment.DERIVATIVE: "DRV", Segment.COMMODITY: "COM", Segment.EQUITY: "EQ"}

ContractLookup = Callable[[FeedSegment, str], Contract | None]


class QuoteSource(Protocol):
    def quote(self, ref: ScripRef) -> Quote | None: ...


@dataclass
class _PaperOrder:
    broker_order_id: str
    req: OrderRequest
    contract: Contract
    limit_price: Decimal | None
    status: OrderStatus
    filled_qty: int = 0
    avg_price: Decimal | None = None
    qty: int = 0
    modifications: int = 0
    reason: str | None = None


@dataclass
class _Pos:
    net_qty: int = 0
    avg_price: Decimal = Decimal(0)
    realised: Decimal = Decimal(0)
    segment: Segment = Segment.DERIVATIVE
    product: Product = Product.INTRADAY

    def apply(self, side: Side, qty: int, price: Decimal, multiplier: Decimal = Decimal(1)) -> None:
        signed = qty if side is Side.BUY else -qty
        if self.net_qty == 0 or (self.net_qty > 0) == (signed > 0):  # opening / adding
            total = abs(self.net_qty) + qty
            self.avg_price = (self.avg_price * abs(self.net_qty) + price * qty) / total
            self.net_qty += signed
            return
        closing = min(qty, abs(self.net_qty))
        direction = 1 if self.net_qty > 0 else -1
        self.realised += (price - self.avg_price) * closing * direction * multiplier
        self.net_qty += signed
        if self.net_qty == 0:
            self.avg_price = Decimal(0)
        elif (self.net_qty > 0) != (direction > 0):  # flipped: the remainder opens at this price
            self.avg_price = price


@dataclass
class PaperBroker:
    quotes: QuoteSource
    contracts: ContractLookup
    clock: Clock
    calendar: MarketCalendar
    fills: FillModel = field(default_factory=FillModel)
    mode: Mode = Mode.PAPER
    _sink: EventSink | None = None
    _orders: dict[str, _PaperOrder] = field(default_factory=dict)
    _positions: dict[tuple[str, Product], _Pos] = field(default_factory=dict)
    _seq: count[int] = field(default_factory=lambda: count(1))
    _trade_seq: count[int] = field(default_factory=lambda: count(1))

    def set_event_sink(self, sink: EventSink) -> None:
        self._sink = sink

    # ---------- orders ----------

    async def place_order(self, req: OrderRequest) -> OrderAck:
        contract = self.contracts(req.feed_segment, req.security_id)
        if contract is None:
            raise BrokerRejection(f"unknown instrument {req.feed_segment}:{req.security_id}")
        self._validate(req, contract)
        now = self.clock.now()
        if req.is_amo:
            raise BrokerRejection("AMO orders aren't simulated in paper mode")
        if not self.calendar.is_open(req.feed_segment, now):
            raise BrokerRejection(f"{req.feed_segment} market is closed")
        limit = req.limit_price
        quote = self.quotes.quote(contract.ref)
        if req.order_type is OrderType.MARKET:
            if quote is None:
                raise BrokerRejection("no market data for a MARKET order")
            limit = self.fills.protection_limit(req.side, quote, contract.tick_size)
        oid = f"PAPER-{_ID_PREFIX[req.segment]}-{next(self._seq):06d}"
        order = _PaperOrder(oid, req, contract, limit, OrderStatus.SUBMITTED, qty=req.qty)
        self._orders[oid] = order
        await self._emit(order, OrderStatus.SUBMITTED)
        if quote is not None:
            assert limit is not None
            px = self.fills.marketable_fill(req.side, limit, quote, contract.tick_size)
            if px is not None:
                await self._fill(order, px)
                return OrderAck(oid, OrderStatus.SUBMITTED)
        order.status = OrderStatus.OPEN
        await self._emit(order, OrderStatus.OPEN)
        return OrderAck(oid, OrderStatus.SUBMITTED)

    async def modify_order(
        self, broker_order_id: str, segment: Segment, qty: int, limit_price: Decimal
    ) -> None:
        o = self._orders.get(broker_order_id)
        if o is None:
            raise BrokerRejection(f"unknown order {broker_order_id}")
        if o.status in TERMINAL:
            raise BrokerRejection(f"order {broker_order_id} is {o.status}")
        if o.modifications >= MAX_MODIFICATIONS:
            raise BrokerRejection("maximum 25 modifications per order")
        if qty < o.filled_qty or qty % o.contract.lot_size:
            raise BrokerRejection("invalid modified quantity")
        if (limit_price / o.contract.tick_size) % 1:
            raise BrokerRejection("price isn't a multiple of the tick size")
        o.modifications += 1
        o.qty, o.limit_price = qty, limit_price
        await self._emit(o, o.status)
        q = self.quotes.quote(o.contract.ref)
        if q is not None:
            px = self.fills.marketable_fill(o.req.side, limit_price, q, o.contract.tick_size)
            if px is not None:
                await self._fill(o, px)

    async def cancel_order(self, broker_order_id: str, segment: Segment) -> None:
        o = self._orders.get(broker_order_id)
        if o is None:
            raise BrokerRejection(f"unknown order {broker_order_id}")
        if o.status in TERMINAL:
            raise BrokerRejection(f"order {broker_order_id} is {o.status}")
        o.status = OrderStatus.CANCELLED
        await self._emit(o, OrderStatus.CANCELLED)

    async def on_quote(self, ref: ScripRef, quote: Quote) -> None:
        """Let resting LIMIT orders on `ref` fill against this tick."""
        for o in list(self._orders.values()):
            if o.status is not OrderStatus.OPEN or o.contract.ref != ref or o.limit_price is None:
                continue
            px = self.fills.resting_fill(o.req.side, o.limit_price, quote.ltp, o.contract.tick_size)
            if px is not None:
                await self._fill(o, px)

    async def expire_day_orders(self) -> int:
        """End of session: DAY orders still working expire (call after the exchange close)."""
        n = 0
        for o in list(self._orders.values()):
            if o.status not in TERMINAL:
                o.status = OrderStatus.EXPIRED
                await self._emit(o, OrderStatus.EXPIRED)
                n += 1
        return n

    # ---------- restart ----------

    def restore_fill(
        self,
        security_id: str,
        segment: Segment,
        product: Product,
        side: Side,
        qty: int,
        price: Decimal,
        multiplier: Decimal = Decimal(1),
    ) -> None:
        """Rebuild a position from a stored fill (paper state lives in memory; see oms.recovery)."""
        key = (security_id, product)
        pos = self._positions.setdefault(key, _Pos(segment=segment, product=product))
        pos.apply(side, qty, price, multiplier)

    def continue_ids(self, order_ids: Iterable[str], trade_ids: Iterable[str]) -> None:
        """Never reuse an order/trade id from before the restart (events are matched by id)."""

        def last(ids: Iterable[str]) -> int:
            nums = [int(i.rsplit("-", 1)[1]) for i in ids if i.rsplit("-", 1)[-1].isdigit()]
            return max(nums, default=0)

        self._seq = count(last(i for i in order_ids if i.startswith("PAPER-")) + 1)
        self._trade_seq = count(last(i for i in trade_ids if i.startswith("PT-")) + 1)

    # ---------- reads ----------

    async def order_book(self) -> list[BrokerOrder]:
        return [
            BrokerOrder(
                broker_order_id=o.broker_order_id,
                security_id=o.req.security_id,
                segment=o.req.segment,
                side=o.req.side,
                qty=o.qty,
                filled_qty=o.filled_qty,
                status=o.status,
                order_type=OrderType.LIMIT,  # MARKET reads back as LIMIT, like the real broker
                limit_price=o.limit_price,
                avg_price=o.avg_price,
                remarks=o.req.remarks,
            )
            for o in self._orders.values()
        ]

    async def positions(self) -> list[BrokerPosition]:
        return [
            BrokerPosition(sid, p.segment, prod, p.net_qty, p.avg_price or None, p.realised)
            for (sid, prod), p in self._positions.items()
        ]

    # ---------- internals ----------

    def _validate(self, req: OrderRequest, c: Contract) -> None:
        if req.qty % c.lot_size:
            raise BrokerRejection(
                f"quantity {req.qty} isn't a multiple of the lot size {c.lot_size}"
            )
        if c.freeze_qty and req.qty > c.freeze_qty:
            raise BrokerRejection(f"quantity {req.qty} exceeds the freeze quantity {c.freeze_qty}")
        if req.limit_price is not None and (req.limit_price / c.tick_size) % 1:
            raise BrokerRejection(
                f"price {req.limit_price} isn't a multiple of the tick {c.tick_size}"
            )
        if req.product is Product.CNC:
            raise BrokerRejection("CNC isn't valid for derivatives")

    async def _fill(self, o: _PaperOrder, price: Decimal) -> None:
        qty = o.qty - o.filled_qty
        prev = (o.avg_price or Decimal(0)) * o.filled_qty
        o.filled_qty += qty
        o.avg_price = (prev + price * qty) / o.filled_qty
        o.status = OrderStatus.FILLED
        key = (o.req.security_id, o.req.product)
        pos = self._positions.setdefault(key, _Pos(segment=o.req.segment, product=o.req.product))
        pos.apply(o.req.side, qty, price, o.contract.multiplier)
        await self._emit(
            o,
            OrderStatus.FILLED,
            fill_qty=qty,
            fill_price=price,
            trade_id=f"PT-{next(self._trade_seq):06d}",
        )

    async def _emit(
        self,
        o: _PaperOrder,
        status: OrderStatus,
        *,
        fill_qty: int = 0,
        fill_price: Decimal | None = None,
        trade_id: str | None = None,
    ) -> None:
        ev = OrderEvent(
            broker_order_id=o.broker_order_id,
            status=status,
            ts=self.clock.now(),
            filled_qty=o.filled_qty,
            avg_price=o.avg_price,
            fill_qty=fill_qty,
            fill_price=fill_price,
            limit_price=o.limit_price,
            reason=o.reason,
            remarks=o.req.remarks,
            trade_id=trade_id,
        )
        if self._sink is None:
            log.warning("paper.event_dropped", order_id=o.broker_order_id, status=status)
            return
        await self._sink(ev)
