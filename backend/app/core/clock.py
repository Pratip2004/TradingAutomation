"""Timezone-aware clock. Store UTC, display/schedule in Asia/Kolkata. No naive datetimes."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FixedClock:
    """Test clock; advance manually."""

    def __init__(self, at: datetime) -> None:
        require_aware(at)
        self._at = at.astimezone(UTC)

    def now(self) -> datetime:
        return self._at

    def advance(self, delta: timedelta) -> None:
        self._at += delta

    def set(self, at: datetime) -> None:
        require_aware(at)
        self._at = at.astimezone(UTC)


def require_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise ValueError(f"naive datetime not allowed: {dt!r}")
    return dt


def to_ist(dt: datetime) -> datetime:
    return require_aware(dt).astimezone(IST)


def ist_combine(d: date, t: time) -> datetime:
    return datetime.combine(d, t, tzinfo=IST)


def from_epoch_s(ts: int | float) -> datetime:
    return datetime.fromtimestamp(ts, tz=UTC)


def to_epoch_ms(dt: datetime) -> int:
    return int(require_aware(dt).timestamp() * 1000)
