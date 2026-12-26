"""Postgres store for backtest requests (`backtest_requests`)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import Clock
from app.core.ids import new_id
from app.db.models import BacktestRequestRecord

ACTIVE = "running"
TERMINAL = ("done", "error", "lost")


@dataclass(frozen=True)
class BacktestRow:
    id: str
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None
    name: str
    underlying: str
    strategy_id: str | None
    strategy_version: int | None
    from_date: date
    to_date: date
    status: str
    engine_job_id: str | None
    engine_run_id: str | None
    progress_done: int
    progress_total: int
    message: str
    error: str | None
    summary: dict[str, Any]
    spec: dict[str, Any] | None = None
    engine_spec: dict[str, Any] | None = None
    result: dict[str, Any] | None = None


def _row(r: BacktestRequestRecord, full: bool) -> BacktestRow:
    return BacktestRow(
        id=r.id,
        created_at=r.created_at,
        updated_at=r.updated_at,
        finished_at=r.finished_at,
        name=r.name,
        underlying=r.underlying,
        strategy_id=r.strategy_id,
        strategy_version=r.strategy_version,
        from_date=r.from_date,
        to_date=r.to_date,
        status=r.status,
        engine_job_id=r.engine_job_id,
        engine_run_id=r.engine_run_id,
        progress_done=r.progress_done,
        progress_total=r.progress_total,
        message=r.message,
        error=r.error,
        summary=dict(r.summary or {}),
        spec=r.spec if full else None,
        engine_spec=r.engine_spec if full else None,
        result=r.result if full else None,
    )


_LIST_COLS = [
    c
    for c in BacktestRequestRecord.__table__.columns
    if c.name not in ("spec", "engine_spec", "result")
]


class BacktestStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], clock: Clock) -> None:
        self._sessions = sessions
        self._clock = clock

    async def create(
        self,
        *,
        name: str,
        underlying: str,
        strategy_id: str | None,
        strategy_version: int | None,
        from_date: date,
        to_date: date,
        spec: dict[str, Any],
        engine_spec: dict[str, Any],
        engine_job_id: str,
    ) -> BacktestRow:
        now = self._clock.now()
        rec = BacktestRequestRecord(
            id=new_id("bt"),
            created_at=now,
            updated_at=now,
            name=name[:200],
            underlying=underlying,
            strategy_id=strategy_id,
            strategy_version=strategy_version,
            from_date=from_date,
            to_date=to_date,
            status=ACTIVE,
            engine_job_id=engine_job_id,
            progress_done=0,
            progress_total=0,
            message="Submitted",
            spec=spec,
            engine_spec=engine_spec,
            summary={},
        )
        async with self._sessions() as s, s.begin():
            s.add(rec)
        return _row(rec, full=True)

    async def get(self, bt_id: str) -> BacktestRow | None:
        async with self._sessions() as s:
            rec = await s.get(BacktestRequestRecord, bt_id)
            return _row(rec, full=True) if rec else None

    async def recent(self, limit: int = 100, strategy_id: str | None = None) -> list[BacktestRow]:
        q = select(*_LIST_COLS).order_by(BacktestRequestRecord.created_at.desc()).limit(limit)
        if strategy_id:
            q = q.where(BacktestRequestRecord.strategy_id == strategy_id)
        async with self._sessions() as s:
            rows = (await s.execute(q)).mappings().all()
        return [BacktestRow(**dict(r)) for r in rows]

    async def active(self) -> list[BacktestRow]:
        q = select(*_LIST_COLS).where(BacktestRequestRecord.status == ACTIVE)
        async with self._sessions() as s:
            rows = (await s.execute(q)).mappings().all()
        return [BacktestRow(**dict(r)) for r in rows]

    async def update(self, bt_id: str, **changes: Any) -> None:
        async with self._sessions() as s, s.begin():
            rec = await s.get(BacktestRequestRecord, bt_id)
            if rec is None or rec.status != ACTIVE:
                return  # terminal rows are never rewritten
            for k, v in changes.items():
                setattr(rec, k, v)
            rec.updated_at = self._clock.now()
            if changes.get("status") in TERMINAL:
                rec.finished_at = rec.updated_at

    async def delete(self, bt_id: str) -> bool:
        async with self._sessions() as s, s.begin():
            res = await s.execute(
                delete(BacktestRequestRecord).where(BacktestRequestRecord.id == bt_id)
            )
        return bool(getattr(res, "rowcount", 0))
