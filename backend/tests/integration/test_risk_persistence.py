"""Phase 4 persistence on Postgres: the kill log survives a restart; limits are clamped on read."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.risk.kill import ACCOUNT, KillSource, KillState
from app.risk.limits import HardCaps, KillPolicy, RiskLimits
from app.risk.store import PostgresKillStore, RiskLimitsRepository

T0 = datetime(2026, 12, 21, 4, 0, tzinfo=UTC)
CAPS = HardCaps(daily_loss=Decimal(10000), open_positions=10, lots_per_order=10, max_ops=8)


async def test_kill_log_round_trip(sessions: async_sessionmaker[AsyncSession]) -> None:
    store = PostgresKillStore(sessions)
    k = KillState()
    k.trigger("daily loss ₹5,200", T0, source=KillSource.DAILY_LOSS, policy="square_off_all")
    k.trigger("rejections", T0 + timedelta(seconds=5), scope="dep_x",
              source=KillSource.REJECTIONS)  # fmt: skip
    for e in k.drain():
        await store.append(e)
    restored = KillState.restore(await store.events())  # a fresh worker
    assert restored.active and restored.reason == "daily loss ₹5,200"
    assert restored.scopes()[ACCOUNT].policy == "square_off_all"
    assert restored.blocks("dep_x") is not None
    restored.reset(T0 + timedelta(minutes=1))
    for e in restored.drain():
        await store.append(e)
    again = KillState.restore(await store.events())
    assert not again.active and set(again.scopes()) == {"dep_x"}


async def test_limits_repository(sessions: async_sessionmaker[AsyncSession]) -> None:
    repo = RiskLimitsRepository(sessions, CAPS)
    assert await repo.load() == (RiskLimits(), [])  # nothing stored: the defaults
    saved, notes = await repo.save(
        RiskLimits(account_daily_loss=Decimal(25000), kill_policy=KillPolicy.CANCEL_OPEN_ORDERS)
    )
    assert saved.account_daily_loss == Decimal(10000) and notes
    loaded, _ = await repo.load()
    assert loaded == saved and loaded.kill_policy is KillPolicy.CANCEL_OPEN_ORDERS
    # the env cap is lowered later: stored values are clamped again on read
    tighter = RiskLimitsRepository(sessions, CAPS.model_copy(update={"daily_loss": Decimal(4000)}))
    got, notes = await tighter.load()
    assert got.account_daily_loss == Decimal(4000) and got.deployment_daily_loss == Decimal(3000)
