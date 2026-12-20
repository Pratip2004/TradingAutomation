"""Postgres persistence for strategies (immutable versions), deployments and runtime state."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import Clock, SystemClock
from app.core.enums import Mode
from app.core.ids import new_id
from app.db.models import (
    DeploymentRecord,
    RuntimeStateRecord,
    StrategyRecord,
    StrategyVersionRecord,
)
from app.strategy.schema import StrategySpec
from app.strategy.state import RuntimeState


class DeploymentStatus(StrEnum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    STOPPED = "STOPPED"
    HALTED = "HALTED"


@dataclass(frozen=True, slots=True)
class StrategyVersion:
    strategy_id: str
    version: int
    spec: StrategySpec
    created_at: datetime


@dataclass(frozen=True, slots=True)
class StrategySummary:
    id: str
    name: str
    latest_version: int
    tags: list[str]
    created_at: datetime
    updated_at: datetime
    spec: StrategySpec  # latest version


@dataclass(frozen=True, slots=True)
class Deployment:
    id: str
    strategy_id: str
    strategy_version: int
    mode: Mode
    status: DeploymentStatus
    capital: Decimal | None
    risk_overrides: dict[str, Any]
    started_at: datetime | None
    stopped_at: datetime | None


def _deployment(r: DeploymentRecord) -> Deployment:
    return Deployment(
        r.id,
        r.strategy_id,
        r.strategy_version,
        Mode(r.mode),
        DeploymentStatus(r.status),
        r.capital,
        dict(r.risk_overrides),
        r.started_at,
        r.stopped_at,
    )


def _version_record(
    strategy_id: str, version: int, spec: StrategySpec, now: datetime
) -> StrategyVersionRecord:
    return StrategyVersionRecord(
        strategy_id=strategy_id, version=version, spec=spec.model_dump(mode="json"), created_at=now
    )


class StrategyRepository:
    """Versions are append-only: there is deliberately no way to change a stored spec."""

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], clock: Clock | None = None
    ) -> None:
        self._sessions = sessions
        self._clock = clock or SystemClock()

    async def create(self, spec: StrategySpec) -> StrategyVersion:
        sid = new_id("st")
        now = self._clock.now()
        async with self._sessions.begin() as s:
            s.add(
                StrategyRecord(
                    id=sid,
                    name=spec.name,
                    latest_version=1,
                    tags=list(spec.tags),
                    created_at=now,
                    updated_at=now,
                )
            )
            await s.flush()
            s.add(_version_record(sid, 1, spec, now))
        return StrategyVersion(sid, 1, spec, now)

    async def add_version(self, strategy_id: str, spec: StrategySpec) -> StrategyVersion:
        now = self._clock.now()
        async with self._sessions.begin() as s:
            rec = await s.get(StrategyRecord, strategy_id, with_for_update=True)
            if rec is None:
                raise KeyError(strategy_id)
            rec.latest_version += 1
            rec.name, rec.tags, rec.updated_at = spec.name, list(spec.tags), now
            s.add(_version_record(strategy_id, rec.latest_version, spec, now))
            version = rec.latest_version
        return StrategyVersion(strategy_id, version, spec, now)

    async def get_version(self, strategy_id: str, version: int | None = None) -> StrategyVersion:
        async with self._sessions() as s:
            if version is None:
                version = await s.scalar(
                    select(StrategyRecord.latest_version).where(StrategyRecord.id == strategy_id)
                )
                if version is None:
                    raise KeyError(strategy_id)
            r = await s.get(StrategyVersionRecord, (strategy_id, version))
        if r is None:
            raise KeyError(f"{strategy_id} v{version}")
        return StrategyVersion(
            strategy_id, version, StrategySpec.model_validate(r.spec), r.created_at
        )

    async def list_strategies(self) -> list[StrategySummary]:
        q = (
            select(StrategyRecord, StrategyVersionRecord.spec)
            .join(
                StrategyVersionRecord,
                (StrategyVersionRecord.strategy_id == StrategyRecord.id)
                & (StrategyVersionRecord.version == StrategyRecord.latest_version),
            )
            .order_by(StrategyRecord.updated_at.desc())
        )
        async with self._sessions() as s:
            rows = (await s.execute(q)).all()
        return [
            StrategySummary(
                r.id,
                r.name,
                r.latest_version,
                list(r.tags),
                r.created_at,
                r.updated_at,
                StrategySpec.model_validate(spec),
            )
            for r, spec in rows
        ]

    async def summary(self, strategy_id: str) -> StrategySummary:
        for x in await self.list_strategies():
            if x.id == strategy_id:
                return x
        raise KeyError(strategy_id)

    async def versions(self, strategy_id: str) -> list[int]:
        async with self._sessions() as s:
            rows = await s.scalars(
                select(StrategyVersionRecord.version)
                .where(StrategyVersionRecord.strategy_id == strategy_id)
                .order_by(StrategyVersionRecord.version)
            )
            return list(rows)

    # ---------- deployments ----------

    async def create_deployment(
        self,
        strategy_id: str,
        version: int,
        *,
        mode: Mode = Mode.PAPER,
        capital: Decimal | None = None,
        risk_overrides: dict[str, Any] | None = None,
        created_by: str | None = None,
    ) -> Deployment:
        did = new_id("dep")
        async with self._sessions.begin() as s:
            rec = DeploymentRecord(
                id=did,
                strategy_id=strategy_id,
                strategy_version=version,
                mode=mode.value,
                status=DeploymentStatus.CREATED.value,
                capital=capital,
                risk_overrides=risk_overrides or {},
                created_by=created_by,
                created_at=self._clock.now(),
            )
            s.add(rec)
        return _deployment(rec)

    async def get_deployment(self, deployment_id: str) -> Deployment | None:
        async with self._sessions() as s:
            r = await s.get(DeploymentRecord, deployment_id)
        return None if r is None else _deployment(r)

    async def deployments(self, *statuses: DeploymentStatus) -> list[Deployment]:
        q = select(DeploymentRecord).order_by(DeploymentRecord.created_at)
        if statuses:
            q = q.where(DeploymentRecord.status.in_([st.value for st in statuses]))
        async with self._sessions() as s:
            return [_deployment(r) for r in (await s.scalars(q))]

    async def set_status(self, deployment_id: str, status: DeploymentStatus) -> None:
        now = self._clock.now()
        values: dict[str, Any] = {"status": status.value}
        if status is DeploymentStatus.RUNNING:
            values["started_at"] = func.coalesce(DeploymentRecord.started_at, now)
        if status is DeploymentStatus.STOPPED:
            values["stopped_at"] = now
        async with self._sessions.begin() as s:
            res = await s.execute(
                update(DeploymentRecord).where(DeploymentRecord.id == deployment_id).values(values)
            )
            if res.rowcount == 0:  # type: ignore[attr-defined]
                raise KeyError(deployment_id)


class PostgresRuntimeStateStore:
    """RuntimeStateStore on `runtime_state` (one row per deployment, upserted on every save).

    A save never goes backwards: a row with a higher `version` is kept (guards against a stale
    writer after a restart)."""

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], clock: Clock | None = None
    ) -> None:
        self._sessions = sessions
        self._clock = clock or SystemClock()

    async def save(self, state: RuntimeState) -> None:
        values = {
            "deployment_id": state.deployment_id,
            "phase": state.phase.value,
            "version": state.version,
            "state": state.model_dump(mode="json"),
            "updated_at": self._clock.now(),
        }
        stmt = insert(RuntimeStateRecord).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["deployment_id"],
            set_={k: stmt.excluded[k] for k in values if k != "deployment_id"},
            where=RuntimeStateRecord.version <= stmt.excluded.version,
        )
        async with self._sessions.begin() as s:
            await s.execute(stmt)

    async def load(self, deployment_id: str) -> RuntimeState | None:
        async with self._sessions() as s:
            r = await s.get(RuntimeStateRecord, deployment_id)
        return None if r is None else RuntimeState.model_validate(r.state)
