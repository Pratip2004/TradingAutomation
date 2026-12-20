"""Postgres OrderStore: `orders` (one row per managed order, upserted on every change),
`order_events` (every broker event, append-only) and `fills` (append-only)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.broker.base import TERMINAL, OrderEvent
from app.core.enums import Exchange, FeedSegment, Mode, OrderStatus, OrderType, Product, Side
from app.db.models import FillRecord, OrderEventRecord, OrderRecord
from app.instruments.contracts import Contract, ContractKind
from app.oms.models import Fill, ManagedOrder, OrderIntent, OrderPurpose


def contract_to_json(c: Contract) -> dict[str, Any]:
    return {
        "security_id": c.security_id,
        "exchange": c.exchange.value,
        "feed_segment": c.feed_segment.value,
        "trading_symbol": c.trading_symbol,
        "root": c.root,
        "kind": c.kind.value,
        "expiry": c.expiry.isoformat(),
        "strike": None if c.strike is None else str(c.strike),
        "lot_size": c.lot_size,
        "tick_size": str(c.tick_size),
        "freeze_qty": c.freeze_qty,
        "multiplier": str(c.multiplier),
    }


def contract_from_json(d: dict[str, Any]) -> Contract:
    return Contract(
        security_id=d["security_id"],
        exchange=Exchange(d["exchange"]),
        feed_segment=FeedSegment(d["feed_segment"]),
        trading_symbol=d["trading_symbol"],
        root=d["root"],
        kind=ContractKind(d["kind"]),
        expiry=date.fromisoformat(d["expiry"]),
        strike=None if d["strike"] is None else Decimal(d["strike"]),
        lot_size=int(d["lot_size"]),
        tick_size=Decimal(d["tick_size"]),
        freeze_qty=d["freeze_qty"],
        multiplier=Decimal(d.get("multiplier", "1")),
    )


def _row_values(o: ManagedOrder) -> dict[str, Any]:
    i = o.intent
    assert o.created_at is not None
    assert o.updated_at is not None
    return {
        "internal_id": o.internal_id,
        "broker_order_id": o.broker_order_id,
        "deployment_id": i.deployment_id,
        "leg_id": i.leg_id,
        "mode": i.mode.value,
        "purpose": i.purpose.value,
        "security_id": i.contract.security_id,
        "exchange": i.contract.exchange.value,
        "segment": i.segment.value,
        "product": i.product.value,
        "side": i.side.value,
        "order_type": i.order_type.value,
        "intent_qty": i.qty,
        "intent_price": i.limit_price,
        "contract": contract_to_json(i.contract),
        "qty": o.qty,
        "price": o.limit_price,
        "filled_qty": o.filled_qty,
        "avg_price": o.avg_price,
        "status": o.status.value,
        "remarks": o.remarks,
        "reason": o.reason,
        "modifications": o.modifications,
        "needs_reconcile": o.needs_reconcile,
        "raw": [[ts.isoformat(), st.value] for ts, st in o.events],
        "created_at": o.created_at,
        "updated_at": o.updated_at,
    }


def _from_row(r: OrderRecord) -> ManagedOrder:
    intent = OrderIntent(
        deployment_id=r.deployment_id,
        leg_id=r.leg_id,
        contract=contract_from_json(r.contract),
        side=Side(r.side),
        qty=r.intent_qty,
        order_type=OrderType(r.order_type),
        product=Product(r.product),
        mode=Mode(r.mode),
        purpose=OrderPurpose(r.purpose),
        limit_price=r.intent_price,
    )
    return ManagedOrder(
        internal_id=r.internal_id,
        intent=intent,
        remarks=r.remarks,
        status=OrderStatus(r.status),
        broker_order_id=r.broker_order_id,
        limit_price=r.price,
        qty=r.qty,
        filled_qty=r.filled_qty,
        avg_price=r.avg_price,
        modifications=r.modifications,
        reason=r.reason,
        needs_reconcile=r.needs_reconcile,
        created_at=r.created_at,
        updated_at=r.updated_at,
        events=[(datetime.fromisoformat(ts), OrderStatus(st)) for ts, st in r.raw],
    )


def _event_payload(ev: OrderEvent) -> dict[str, Any]:
    return {
        "broker_order_id": ev.broker_order_id,
        "status": ev.status.value,
        "ts": ev.ts.isoformat(),
        "filled_qty": ev.filled_qty,
        "avg_price": None if ev.avg_price is None else str(ev.avg_price),
        "fill_qty": ev.fill_qty,
        "fill_price": None if ev.fill_price is None else str(ev.fill_price),
        "limit_price": None if ev.limit_price is None else str(ev.limit_price),
        "reason": ev.reason,
        "remarks": ev.remarks,
        "trade_id": ev.trade_id,
    }


class PostgresOrderStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def _upsert(self, s: AsyncSession, o: ManagedOrder) -> None:
        values = _row_values(o)
        stmt = insert(OrderRecord).values(**values)
        update = {k: stmt.excluded[k] for k in values if k != "internal_id"}
        await s.execute(stmt.on_conflict_do_update(index_elements=["internal_id"], set_=update))

    async def add(self, order: ManagedOrder) -> None:
        async with self._sessions.begin() as s:
            await self._upsert(s, order)

    async def update(self, order: ManagedOrder, event: OrderEvent | None = None) -> None:
        async with self._sessions.begin() as s:
            await self._upsert(s, order)
            if event is not None:
                s.add(
                    OrderEventRecord(
                        order_id=order.internal_id,
                        status=event.status.value,
                        payload=_event_payload(event),
                        ts=event.ts,
                    )
                )

    async def add_fill(self, fill: Fill) -> None:
        async with self._sessions.begin() as s:
            s.add(
                FillRecord(
                    order_id=fill.internal_id,
                    deployment_id=fill.deployment_id,
                    leg_id=fill.leg_id,
                    security_id=fill.security_id,
                    side=fill.side.value,
                    qty=fill.qty,
                    price=fill.price,
                    ts=fill.ts,
                    trade_id=fill.trade_id,
                )
            )

    async def _one(self, *where: Any) -> ManagedOrder | None:
        async with self._sessions() as s:
            r = (await s.execute(select(OrderRecord).where(*where).limit(1))).scalar_one_or_none()
        return None if r is None else _from_row(r)

    async def get(self, internal_id: str) -> ManagedOrder | None:
        return await self._one(OrderRecord.internal_id == internal_id)

    async def by_broker_id(self, broker_order_id: str) -> ManagedOrder | None:
        return await self._one(OrderRecord.broker_order_id == broker_order_id)

    async def by_remarks(self, remarks: str) -> ManagedOrder | None:
        return await self._one(OrderRecord.remarks == remarks)

    async def non_terminal(self) -> list[ManagedOrder]:
        terminal = [st.value for st in TERMINAL]
        async with self._sessions() as s:
            rows = (
                await s.execute(
                    select(OrderRecord)
                    .where(OrderRecord.status.not_in(terminal))
                    .order_by(OrderRecord.created_at)
                )
            ).scalars()
            return [_from_row(r) for r in rows]

    async def list_orders(self, deployment_id: str | None = None) -> list[ManagedOrder]:
        q = select(OrderRecord).order_by(OrderRecord.created_at, OrderRecord.internal_id)
        if deployment_id is not None:
            q = q.where(OrderRecord.deployment_id == deployment_id)
        async with self._sessions() as s:
            return [_from_row(r) for r in (await s.execute(q)).scalars()]

    async def fills(self, deployment_id: str | None = None) -> list[Fill]:
        q = select(FillRecord).order_by(FillRecord.id)
        if deployment_id is not None:
            q = q.where(FillRecord.deployment_id == deployment_id)
        async with self._sessions() as s:
            rows = (await s.execute(q)).scalars()
            return [
                Fill(
                    r.order_id,
                    r.deployment_id,
                    r.leg_id,
                    r.security_id,
                    Side(r.side),
                    r.qty,
                    r.price,
                    r.ts,
                    r.trade_id,
                )
                for r in rows
            ]
