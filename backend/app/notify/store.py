"""The `alerts` table."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import AlertRecord
from app.notify.format import Notification


@dataclass(frozen=True, slots=True)
class StoredAlert:
    id: int
    at: datetime
    level: str
    category: str
    title: str
    message: str
    deployment_id: str | None
    sent_at: datetime | None
    send_error: str | None


def _out(r: AlertRecord) -> StoredAlert:
    return StoredAlert(
        r.id,
        r.at,
        r.level,
        r.category,
        r.title,
        r.message,
        r.deployment_id,
        r.sent_at,
        r.send_error,
    )


class AlertStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def add(self, n: Notification, at: datetime) -> int:
        async with self._sessions.begin() as s:
            r = AlertRecord(
                at=at,
                level=n.level,
                category=n.category,
                title=n.title[:200],
                message=n.message,
                deployment_id=n.deployment_id,
                data=n.data,
            )
            s.add(r)
            await s.flush()
            return int(r.id)

    async def mark(self, alert_id: int, *, sent_at: datetime | None, error: str | None) -> None:
        async with self._sessions.begin() as s:
            await s.execute(
                update(AlertRecord)
                .where(AlertRecord.id == alert_id)
                .values(sent_at=sent_at, send_error=error)
            )

    async def recent(
        self, limit: int = 200, *, category: str | None = None, before_id: int | None = None
    ) -> list[StoredAlert]:
        q = select(AlertRecord).order_by(AlertRecord.id.desc()).limit(limit)
        if category:
            q = q.where(AlertRecord.category == category)
        if before_id:
            q = q.where(AlertRecord.id < before_id)
        async with self._sessions() as s:
            return [_out(r) for r in await s.scalars(q)]
