"""OMS domain: intents (what a strategy wants), managed orders (what we track), fills."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from app.broker.base import TERMINAL
from app.core.enums import Mode, OrderStatus, OrderType, Product, Segment, Side
from app.instruments.contracts import Contract


class OrderPurpose(StrEnum):
    ENTRY = "ENTRY"  # opens/increases risk: blocked by kill switch, pause, stale feed
    EXIT = "EXIT"  # reduces risk: SL/target/signal exits
    SQUARE_OFF = "SQUARE_OFF"  # time-based flatten
    KILL = "KILL"  # kill-switch flatten

    @property
    def reduces_risk(self) -> bool:
        return self is not OrderPurpose.ENTRY


@dataclass(frozen=True, slots=True)
class OrderIntent:
    deployment_id: str
    leg_id: str
    contract: Contract
    side: Side
    qty: int
    order_type: OrderType
    product: Product
    mode: Mode
    purpose: OrderPurpose
    limit_price: Decimal | None = None
    basket_id: str | None = None  # set when the risk gate approved this entry's margin as a basket

    @property
    def segment(self) -> Segment:
        return Segment.COMMODITY if self.contract.exchange.value == "MCX" else Segment.DERIVATIVE


# Order of progress; an event may only move an order forward (terminal states are final).
_RANK = {
    OrderStatus.NEW: 0,
    OrderStatus.UNKNOWN: 0,
    OrderStatus.SUBMITTED: 1,
    OrderStatus.OPEN: 2,
    OrderStatus.PARTIAL: 3,
    OrderStatus.FILLED: 4,
    OrderStatus.CANCELLED: 4,
    OrderStatus.REJECTED: 4,
    OrderStatus.EXPIRED: 4,
}


def can_transition(current: OrderStatus, new: OrderStatus) -> bool:
    if current in TERMINAL:
        return False
    return _RANK[new] >= _RANK[current]


@dataclass
class ManagedOrder:
    internal_id: str
    intent: OrderIntent
    remarks: str
    status: OrderStatus = OrderStatus.NEW
    broker_order_id: str | None = None
    limit_price: Decimal | None = None
    qty: int = 0
    filled_qty: int = 0
    avg_price: Decimal | None = None
    modifications: int = 0
    reason: str | None = None
    needs_reconcile: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None
    events: list[tuple[datetime, OrderStatus]] = field(default_factory=list)

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL

    @property
    def remaining(self) -> int:
        return self.qty - self.filled_qty


@dataclass(frozen=True, slots=True)
class Fill:
    internal_id: str
    deployment_id: str
    leg_id: str
    security_id: str
    side: Side
    qty: int
    price: Decimal
    ts: datetime
    trade_id: str | None = None
