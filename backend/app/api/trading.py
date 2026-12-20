"""/api: engine state, positions, orders, trades, P&L (daily + equity curve)."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deployments import LegLive
from app.api.deps import State, User
from app.core.clock import IST
from app.db.models import FillRecord, OrderRecord
from app.oms.store import InMemoryOrderStore
from app.portfolio.pnl import PnLLedger

router = APIRouter(prefix="/api", tags=["trading"])


class PnLOut(BaseModel):
    realised: str
    unrealised: str
    charges: str
    net: str
    open_positions: int


class KillStateOut(BaseModel):
    active: bool
    reason: str | None
    since: str | None
    scopes: list[str]


class PositionOut(BaseModel):
    deployment_id: str
    security_id: str
    symbol: str
    exchange: str
    net_qty: int
    avg: str
    ltp: str | None
    realised: str
    unrealised: str
    charges: str


class DeploymentLive(BaseModel):
    id: str
    strategy_id: str
    version: int
    name: str
    mode: str
    status: str
    phase: str
    halt_reason: str | None
    trades_today: int
    day_realised: str
    mtm: str
    kill: dict[str, Any] | None
    legs: list[LegLive]


class PnLBlock(BaseModel):
    account: PnLOut
    by_deployment: dict[str, PnLOut]
    unpriced: list[str]


class FundsOut(BaseModel):
    paper_balance: str
    blocked: str


class EngineState(BaseModel):
    at: str
    day: str
    mode: str
    kill: KillStateOut
    pnl: PnLBlock
    funds: FundsOut
    deployments: list[DeploymentLive]
    positions: list[PositionOut]
    limits: dict[str, Any]


class StateOut(BaseModel):
    worker_up: bool
    heartbeat: str | None
    engine: EngineState | None


class OrderOut(BaseModel):
    internal_id: str
    broker_order_id: str | None
    deployment_id: str
    leg_id: str
    mode: str
    purpose: str
    symbol: str
    security_id: str
    exchange: str
    side: str
    order_type: str
    qty: int
    price: Decimal | None
    filled_qty: int
    avg_price: Decimal | None
    status: str
    reason: str | None
    modifications: int
    created_at: datetime
    updated_at: datetime


class TradeOut(BaseModel):
    order_id: str
    deployment_id: str
    leg_id: str
    symbol: str
    security_id: str
    side: str
    qty: int
    price: Decimal
    ts: datetime
    mode: str


class DailyPnL(BaseModel):
    day: date
    realised: Decimal
    charges: Decimal
    net: Decimal
    trades: int


class EquityPoint(BaseModel):
    day: date
    net: Decimal
    cumulative: Decimal


def _day_bounds(d: date) -> tuple[datetime, datetime]:
    start = datetime.combine(d, datetime.min.time(), tzinfo=IST)
    return start, start + timedelta(days=1)


@router.get("/state")
async def engine_state(st: State, _u: User) -> StateOut:
    hb = await st.commands.heartbeat()
    snap = await st.commands.state()
    return StateOut(
        worker_up=hb is not None,
        heartbeat=hb,
        engine=EngineState.model_validate(snap) if snap else None,
    )


@router.get("/positions")
async def positions(st: State, _u: User) -> list[PositionOut]:
    snap = await st.commands.state()
    return [PositionOut.model_validate(p) for p in (snap or {}).get("positions", [])]


@router.get("/orders")
async def orders(
    st: State,
    _u: User,
    day: date | None = None,
    deployment_id: str | None = None,
    open_only: bool = False,
    limit: int = Query(500, le=5000),
) -> list[OrderOut]:
    q = select(OrderRecord).order_by(OrderRecord.created_at.desc()).limit(limit)
    if day is not None:
        a, b = _day_bounds(day)
        q = q.where(OrderRecord.created_at >= a, OrderRecord.created_at < b)
    if deployment_id:
        q = q.where(OrderRecord.deployment_id == deployment_id)
    if open_only:
        q = q.where(OrderRecord.status.in_(["NEW", "SUBMITTED", "OPEN", "PARTIAL", "UNKNOWN"]))
    async with st.sessions() as s:
        rows = list(await s.scalars(q))
    return [
        OrderOut(
            internal_id=r.internal_id,
            broker_order_id=r.broker_order_id,
            deployment_id=r.deployment_id,
            leg_id=r.leg_id,
            mode=r.mode,
            purpose=r.purpose,
            symbol=str(r.contract.get("trading_symbol") or r.security_id),
            security_id=r.security_id,
            exchange=r.exchange,
            side=r.side,
            order_type=r.order_type,
            qty=r.qty,
            price=r.price,
            filled_qty=r.filled_qty,
            avg_price=r.avg_price,
            status=r.status,
            reason=r.reason,
            modifications=r.modifications,
            created_at=r.created_at,
            updated_at=r.updated_at,
        )
        for r in rows
    ]


@router.get("/trades")
async def trades(
    st: State,
    _u: User,
    day: date | None = None,
    deployment_id: str | None = None,
    limit: int = Query(1000, le=10000),
) -> list[TradeOut]:
    q = (
        select(FillRecord, OrderRecord.contract, OrderRecord.mode)
        .join(OrderRecord, OrderRecord.internal_id == FillRecord.order_id)
        .order_by(FillRecord.ts.desc())
        .limit(limit)
    )
    if day is not None:
        a, b = _day_bounds(day)
        q = q.where(FillRecord.ts >= a, FillRecord.ts < b)
    if deployment_id:
        q = q.where(FillRecord.deployment_id == deployment_id)
    async with st.sessions() as s:
        rows = (await s.execute(q)).all()
    return [
        TradeOut(
            order_id=f.order_id,
            deployment_id=f.deployment_id,
            leg_id=f.leg_id,
            symbol=str(contract.get("trading_symbol") or f.security_id),
            security_id=f.security_id,
            side=f.side,
            qty=f.qty,
            price=f.price,
            ts=f.ts,
            mode=mode,
        )
        for f, contract, mode in rows
    ]


async def _daily(st: State, deployment_id: str | None, days: int) -> list[DailyPnL]:
    """Realised P&L net of charges per IST day, rebuilt from stored fills (the same average-cost
    ledger the risk manager uses)."""
    since = datetime.now(IST) - timedelta(days=days)
    orders = await st.orders.list_orders(deployment_id)
    fills = [f for f in await st.orders.fills(deployment_id) if f.ts >= since]
    by_day: dict[date, list[Any]] = defaultdict(list)
    for f in fills:
        by_day[f.ts.astimezone(IST).date()].append(f)
    out: list[DailyPnL] = []
    for d in sorted(by_day):
        store = InMemoryOrderStore()
        ids = {f.internal_id for f in by_day[d]}
        for o in orders:
            if o.internal_id in ids:
                await store.add(o)
        for f in by_day[d]:
            await store.add_fill(f)
        led = PnLLedger(d)
        await led.load(store)
        snap = led.snapshot(_NoQuotes())
        p = snap.account
        out.append(
            DailyPnL(
                day=d,
                realised=p.realised,
                charges=p.charges,
                net=p.realised - p.charges,
                trades=len(ids),
            )
        )
    return out


class _NoQuotes:
    def quote(self, ref: Any) -> None:
        return None


@router.get("/pnl/daily")
async def pnl_daily(
    st: State, _u: User, deployment_id: str | None = None, days: int = Query(90, le=730)
) -> list[DailyPnL]:
    return await _daily(st, deployment_id, days)


@router.get("/pnl/equity-curve")
async def equity_curve(
    st: State, _u: User, deployment_id: str | None = None, days: int = Query(365, le=730)
) -> list[EquityPoint]:
    cum = Decimal(0)
    out: list[EquityPoint] = []
    for d in await _daily(st, deployment_id, days):
        cum += d.net
        out.append(EquityPoint(day=d.day, net=d.net, cumulative=cum))
    return out
