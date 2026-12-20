"""Order persistence protocol + the in-memory store (tests, replays). Postgres: `oms.pg_store`."""

from __future__ import annotations

from typing import Protocol

from app.broker.base import OrderEvent
from app.oms.models import Fill, ManagedOrder


class OrderStore(Protocol):
    async def add(self, order: ManagedOrder) -> None: ...

    async def update(self, order: ManagedOrder, event: OrderEvent | None = None) -> None: ...

    async def add_fill(self, fill: Fill) -> None: ...

    async def get(self, internal_id: str) -> ManagedOrder | None: ...

    async def by_broker_id(self, broker_order_id: str) -> ManagedOrder | None: ...

    async def by_remarks(self, remarks: str) -> ManagedOrder | None: ...

    async def non_terminal(self) -> list[ManagedOrder]: ...

    async def list_orders(self, deployment_id: str | None = None) -> list[ManagedOrder]: ...

    async def fills(self, deployment_id: str | None = None) -> list[Fill]: ...


class InMemoryOrderStore:
    def __init__(self) -> None:
        self.orders: dict[str, ManagedOrder] = {}
        self.events: list[tuple[str, OrderEvent]] = []
        self._fills: list[Fill] = []

    async def add(self, order: ManagedOrder) -> None:
        self.orders[order.internal_id] = order

    async def update(self, order: ManagedOrder, event: OrderEvent | None = None) -> None:
        self.orders[order.internal_id] = order
        if event is not None:
            self.events.append((order.internal_id, event))

    async def add_fill(self, fill: Fill) -> None:
        self._fills.append(fill)

    async def get(self, internal_id: str) -> ManagedOrder | None:
        return self.orders.get(internal_id)

    async def by_broker_id(self, broker_order_id: str) -> ManagedOrder | None:
        return next((o for o in self.orders.values() if o.broker_order_id == broker_order_id), None)

    async def by_remarks(self, remarks: str) -> ManagedOrder | None:
        return next((o for o in self.orders.values() if o.remarks == remarks), None)

    async def non_terminal(self) -> list[ManagedOrder]:
        return [o for o in self.orders.values() if not o.is_terminal]

    async def list_orders(self, deployment_id: str | None = None) -> list[ManagedOrder]:
        return [
            o
            for o in self.orders.values()
            if deployment_id is None or o.intent.deployment_id == deployment_id
        ]

    async def fills(self, deployment_id: str | None = None) -> list[Fill]:
        return [f for f in self._fills if deployment_id is None or f.deployment_id == deployment_id]
