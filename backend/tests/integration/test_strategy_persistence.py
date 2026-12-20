"""Phase 3 persistence on Postgres: strategy versions, deployments, runtime state, the order store,
and a full crash/restart replay with every store in the database."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import tests.unit.test_runtime as base
from app.broker.base import OrderEvent
from app.core.clock import IST
from app.core.enums import Exchange, FeedSegment, Mode, OrderStatus, OrderType, Product, Side
from app.db.models import OrderEventRecord
from app.instruments.contracts import Contract, ContractKind
from app.oms.models import Fill, ManagedOrder, OrderIntent, OrderPurpose
from app.oms.pg_store import PostgresOrderStore
from app.strategy.repository import (
    DeploymentStatus,
    PostgresRuntimeStateStore,
    StrategyRepository,
)
from app.strategy.state import Phase, RuntimeState, TradeState
from app.strategy.templates import template_spec
from tests.unit.restart_env import RestartEnv, trade_summary

T0 = datetime(2026, 12, 21, 4, 0, tzinfo=UTC)
CONTRACT = Contract("58666", Exchange.NSE, FeedSegment.NFO, "NIFTY-22Dec2026-25750-CE", "NIFTY",
                    ContractKind.CE, date(2026, 12, 22), Decimal(25750), 65, Decimal("0.05"),
                    1755)  # fmt: skip


async def test_strategy_versions_and_deployments(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    repo = StrategyRepository(sessions)
    spec = template_spec("nifty_920_short_straddle")
    v1 = await repo.create(spec)
    v2 = await repo.add_version(v1.strategy_id, spec.model_copy(update={"lots": 2}))
    assert (v1.version, v2.version) == (1, 2)
    assert await repo.versions(v1.strategy_id) == [1, 2]
    assert (await repo.get_version(v1.strategy_id, 1)).spec == spec  # v1 is unchanged
    assert (await repo.get_version(v1.strategy_id)).spec.lots == 2
    with pytest.raises(KeyError):
        await repo.get_version("st_missing")

    dep = await repo.create_deployment(v1.strategy_id, 1, capital=Decimal("200000"))
    assert dep.mode is Mode.PAPER and dep.status is DeploymentStatus.CREATED
    await repo.set_status(dep.id, DeploymentStatus.RUNNING)
    await repo.set_status(dep.id, DeploymentStatus.PAUSED)
    await repo.set_status(dep.id, DeploymentStatus.RUNNING)
    got = await repo.get_deployment(dep.id)
    assert got is not None and got.status is DeploymentStatus.RUNNING and got.started_at
    assert [d.id for d in await repo.deployments(DeploymentStatus.RUNNING)] == [dep.id]
    with pytest.raises(KeyError):
        await repo.set_status("dep_missing", DeploymentStatus.STOPPED)


async def test_runtime_state_store_never_goes_backwards(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    repo = StrategyRepository(sessions)
    v = await repo.create(template_spec("nifty_920_short_straddle"))
    dep = await repo.create_deployment(v.strategy_id, v.version)
    store = PostgresRuntimeStateStore(sessions)
    assert await store.load(dep.id) is None
    trade = TradeState(n=1, signal_at=T0, triggers=[(T0, "signal")], spot_hi=Decimal("24010.5"))
    state = RuntimeState(deployment_id=dep.id, phase=Phase.IN_POSITION, trade=trade, version=5)
    await store.save(state)
    stale = state.model_copy(update={"phase": Phase.WAITING_ENTRY, "version": 4})
    await store.save(stale)
    loaded = await store.load(dep.id)
    assert loaded == state
    assert loaded is not None and loaded.trade is not None
    assert loaded.trade.triggers == [(T0, "signal")]


def _order() -> ManagedOrder:
    intent = OrderIntent("dep_x", "CE", CONTRACT, Side.SELL, 65, OrderType.LIMIT,
                         Product.INTRADAY, Mode.PAPER, OrderPurpose.ENTRY,
                         Decimal("120.05"))  # fmt: skip
    return ManagedOrder("io_TEST1", intent, "IA:TEST1:dep_x", limit_price=Decimal("120.05"),
                        qty=65, created_at=T0, updated_at=T0)  # fmt: skip


async def test_order_store_round_trip(sessions: async_sessionmaker[AsyncSession]) -> None:
    store = PostgresOrderStore(sessions)
    o = _order()
    await store.add(o)
    assert await store.get("io_TEST1") == o
    assert [x.internal_id for x in await store.non_terminal()] == ["io_TEST1"]

    t1 = T0 + timedelta(seconds=1)
    o.broker_order_id, o.status = "PAPER-DRV-000001", OrderStatus.FILLED
    o.filled_qty, o.avg_price, o.updated_at = 65, Decimal("120.1"), t1
    o.events.append((t1, OrderStatus.FILLED))
    ev = OrderEvent("PAPER-DRV-000001", OrderStatus.FILLED, t1, filled_qty=65,
                    avg_price=Decimal("120.1"), fill_qty=65, fill_price=Decimal("120.1"),
                    remarks=o.remarks, trade_id="PT-000001")  # fmt: skip
    await store.update(o, ev)
    await store.add_fill(Fill("io_TEST1", "dep_x", "CE", "58666", Side.SELL, 65,
                              Decimal("120.1"), t1, "PT-000001"))  # fmt: skip

    assert await store.by_broker_id("PAPER-DRV-000001") == o
    assert await store.by_remarks("IA:TEST1:dep_x") == o
    assert await store.non_terminal() == []
    assert [x.internal_id for x in await store.list_orders("dep_x")] == ["io_TEST1"]
    assert await store.list_orders("dep_other") == []
    (f,) = await store.fills("dep_x")
    assert f.price == Decimal("120.1") and f.side is Side.SELL and f.trade_id == "PT-000001"
    got = await store.get("io_TEST1")
    assert got is not None and got.intent.contract == CONTRACT
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(OrderEventRecord)) == 1


def _at(hh: int, mm: int) -> datetime:
    return datetime.combine(base.DAY, time(hh, mm), tzinfo=IST)


async def test_restart_mid_trade_on_postgres(sessions: async_sessionmaker[AsyncSession]) -> None:
    """The acceptance case: a full replay day, a worker crash mid-trade, a restart from what is in
    Postgres only, and the same trades as an uninterrupted run."""

    def rally(i: int) -> float:
        return 24010 + (0 if i < 75 else (i - 75) * 2.0)

    spec = base._spec("nifty_920_short_straddle", exits__per_leg=None,
                      exits__combined__target=None,
                      exits__combined__stop={"unit": "rupees", "value": 3000},
                      schedule__reentry_after_stop=1,
                      schedule__max_trades_per_day=3)  # fmt: skip
    straight = RestartEnv(spec, base.spot_path(rally))
    await straight.run()

    repo = StrategyRepository(sessions)
    v = await repo.create(spec)
    dep = await repo.create_deployment(v.strategy_id, v.version)
    env = RestartEnv(spec, base.spot_path(rally), deployment_id=dep.id,
                     orders=PostgresOrderStore(sessions),
                     states=PostgresRuntimeStateStore(sessions))  # fmt: skip
    crash = _at(10, 40)
    await env.run(until=crash)
    assert env.rt.state.phase is Phase.IN_POSITION
    _notes, report = await env.restart(crash)
    assert report.clean, report.issues
    await env.run(resume_at=crash)

    assert trade_summary(env.trades) == trade_summary(straight.trades)
    assert [t.exit_reason for t in env.trades] == ["stop", "stop"]
    assert all(p.net_qty == 0 for p in await env.broker.positions())
    fills = await env.store.fills(dep.id)
    assert len(fills) == 8  # 2 trades × 2 legs × (entry + exit)
    saved = await env.states.load(dep.id)
    assert saved is not None and saved.closed_trades == env.trades
