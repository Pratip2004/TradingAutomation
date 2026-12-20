"""Postgres persistence for risk: editable limits (`risk_limits`), kill log (`kill_events`)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import Clock, SystemClock
from app.db.models import KillEventRecord, RiskLimitRecord
from app.risk.kill import KillEvent, KillSource
from app.risk.limits import HardCaps, RiskLimits, clamp

ACCOUNT_SCOPE = "account"


class PostgresKillStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def append(self, event: KillEvent) -> None:
        async with self._sessions.begin() as s:
            s.add(
                KillEventRecord(
                    scope=event.scope,
                    active=event.active,
                    reason=event.reason,
                    source=event.source.value,
                    policy=event.policy,
                    at=event.at,
                )
            )

    async def events(self) -> list[KillEvent]:
        async with self._sessions() as s:
            rows = await s.scalars(select(KillEventRecord).order_by(KillEventRecord.id))
            return [
                KillEvent(r.scope, r.active, r.reason, KillSource(r.source), r.at, r.policy)
                for r in rows
            ]


class RiskLimitsRepository:
    """Account limits = model defaults (the user's numbers) overlaid with stored edits, clamped to
    the env hard caps on every read."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        caps: HardCaps,
        clock: Clock | None = None,
    ) -> None:
        self._sessions = sessions
        self.caps = caps
        self._clock = clock or SystemClock()

    async def load(self) -> tuple[RiskLimits, list[str]]:
        async with self._sessions() as s:
            rows = await s.scalars(
                select(RiskLimitRecord).where(RiskLimitRecord.scope == ACCOUNT_SCOPE)
            )
            stored: dict[str, Any] = {r.key: r.value for r in rows}
        known = {k: v for k, v in stored.items() if k in RiskLimits.model_fields}
        return clamp(RiskLimits.model_validate(known), self.caps)

    async def save(self, limits: RiskLimits) -> tuple[RiskLimits, list[str]]:
        """Validate, clamp, store; returns what is now in force."""
        clamped, notes = clamp(limits, self.caps)
        now = self._clock.now()
        values = clamped.model_dump(mode="json")
        async with self._sessions.begin() as s:
            for key, value in values.items():
                stmt = insert(RiskLimitRecord).values(
                    scope=ACCOUNT_SCOPE, key=key, value=value, updated_at=now
                )
                await s.execute(
                    stmt.on_conflict_do_update(
                        index_elements=["scope", "key"],
                        set_={"value": stmt.excluded.value, "updated_at": now},
                    )
                )
        return clamped, notes
