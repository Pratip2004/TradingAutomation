"""BrokerAdapter protocol and the domain models that cross it.

Paper and live share one code path (CLAUDE.md rule 3): Strategy → Risk → OMS → BrokerAdapter, where
the adapter is PaperBroker or IndstocksBroker. Only `oms.OrderManager` holds an adapter (rule 4).
Adapters report order progress as `OrderEvent`s to the sink the OMS registers.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from app.core.enums import (
    Exchange,
    FeedSegment,
    Mode,
    OrderStatus,
    OrderType,
    Product,
    Segment,
    Side,
)

TERMINAL = frozenset(
    {OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED, OrderStatus.EXPIRED}
)


@dataclass(frozen=True, slots=True)
class OrderRequest:
    security_id: str
    exchange: Exchange
    segment: Segment
    feed_segment: FeedSegment
    side: Side
    qty: int
    order_type: OrderType
    product: Product
    limit_price: Decimal | None = None
    remarks: str = ""  # our client tag "IA:<order-short>:<deployment-short>" (≤ 100 chars)
    algo_id: str | None = None
    is_amo: bool = False

    def __post_init__(self) -> None:
        if self.qty <= 0:
            raise ValueError("qty must be positive")
        if self.order_type is OrderType.LIMIT and (
            self.limit_price is None or self.limit_price <= 0
        ):
            raise ValueError("LIMIT orders need a positive limit_price")
        if self.order_type is OrderType.MARKET and self.limit_price is not None:
            raise ValueError("MARKET orders take no limit_price")
        if len(self.remarks) > 100:
            raise ValueError("remarks are limited to 100 characters")


@dataclass(frozen=True, slots=True)
class OrderAck:
    broker_order_id: str
    status: OrderStatus


@dataclass(frozen=True, slots=True)
class OrderEvent:
    """A change in a broker order: status, plus the fill that caused it (if any)."""

    broker_order_id: str
    status: OrderStatus
    ts: datetime
    filled_qty: int = 0  # cumulative
    avg_price: Decimal | None = None  # cumulative average fill price
    fill_qty: int = 0  # this event's fill
    fill_price: Decimal | None = None
    limit_price: Decimal | None = (
        None  # current working price (MARKET → LIMIT conversion shows here)
    )
    reason: str | None = None
    remarks: str | None = None
    trade_id: str | None = None


@dataclass(frozen=True, slots=True)
class BrokerOrder:
    """An order as the broker's order book reports it (for reconciliation)."""

    broker_order_id: str
    security_id: str
    segment: Segment
    side: Side
    qty: int
    filled_qty: int
    status: OrderStatus
    order_type: OrderType
    limit_price: Decimal | None
    avg_price: Decimal | None
    remarks: str | None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class BrokerPosition:
    security_id: str
    segment: Segment
    product: Product
    net_qty: int  # + long, − short
    avg_price: Decimal | None = None
    realised: Decimal = Decimal(0)
    extra: dict[str, str] = field(default_factory=dict)


EventSink = Callable[[OrderEvent], Awaitable[None]]


class BrokerRejection(Exception):
    """The broker refused the request (validation/RMS); definitely not placed."""


class BrokerAmbiguous(Exception):
    """Outcome unknown (timeout, 5xx, 512…): reconcile before doing anything else (rule 5).

    `broker_order_id` is set when the broker returned one (a 512 with an order_id means the
    order was saved)."""

    def __init__(self, message: str, broker_order_id: str | None = None) -> None:
        super().__init__(message)
        self.broker_order_id = broker_order_id


class BrokerAdapter(Protocol):
    mode: Mode

    def set_event_sink(self, sink: EventSink) -> None: ...

    async def place_order(self, req: OrderRequest) -> OrderAck: ...

    async def modify_order(
        self, broker_order_id: str, segment: Segment, qty: int, limit_price: Decimal
    ) -> None: ...

    async def cancel_order(self, broker_order_id: str, segment: Segment) -> None: ...

    async def order_book(self) -> list[BrokerOrder]: ...

    async def positions(self) -> list[BrokerPosition]: ...
