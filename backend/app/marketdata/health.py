"""Feed health (§6.4): per-connection liveness + per-instrument tick age.

A connection is STALE when it is connected, at least one of its instruments' exchanges is in
session, and no message has arrived for `stale_after`. Outside sessions silence is normal
(verified: the feed sends nothing, not even heartbeats, when markets are closed).
Strategies must check `is_fresh(ref)` before entering.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from app.core.calendar import MarketCalendar
from app.core.clock import IST
from app.core.logging import get_logger
from app.instruments.ids import ScripRef

log = get_logger(__name__)


class FeedState(StrEnum):
    OK = "ok"
    STALE = "stale"
    DISCONNECTED = "disconnected"
    IDLE = "idle"  # connected/subscribed but no exchange in session
    EMPTY = "empty"  # no subscriptions


@dataclass
class _Conn:
    connected: bool = False
    last_message_at: datetime | None = None
    connected_at: datetime | None = None


RefsOf = Callable[[str], list[ScripRef]]
StatusCallback = Callable[[dict[str, Any]], None]


@dataclass
class FeedHealth:
    calendar: MarketCalendar
    refs_of: RefsOf  # conn_id -> instruments on it
    conn_of: Callable[[ScripRef], str | None]
    stale_after: timedelta = timedelta(seconds=30)
    on_change: StatusCallback | None = None
    _conns: dict[str, _Conn] = field(default_factory=dict)
    _last_tick: dict[ScripRef, datetime] = field(default_factory=dict)
    _states: dict[str, FeedState] = field(default_factory=dict)

    def on_state(self, conn_id: str, connected: bool, at: datetime) -> None:
        c = self._conns.setdefault(conn_id, _Conn())
        c.connected = connected
        if connected:
            c.connected_at = at

    def on_message(self, conn_id: str, at: datetime) -> None:
        self._conns.setdefault(conn_id, _Conn()).last_message_at = at

    def on_tick(self, ref: ScripRef, at: datetime) -> None:
        self._last_tick[ref] = at

    def tick_age(self, ref: ScripRef, now: datetime) -> timedelta | None:
        t = self._last_tick.get(ref)
        return None if t is None else now - t

    def conn_state(self, conn_id: str, now: datetime) -> FeedState:
        refs = self.refs_of(conn_id)
        if not refs:
            return FeedState.EMPTY
        c = self._conns.get(conn_id)
        in_session = any(self.calendar.is_open(r.segment, now) for r in refs)
        if c is None or not c.connected:
            return FeedState.DISCONNECTED if in_session else FeedState.IDLE
        if not in_session:
            return FeedState.IDLE
        last = c.last_message_at or c.connected_at
        session_start = max(
            (
                s[0]
                for r in refs
                if (s := self.calendar.session(r.segment, now.astimezone(IST).date())) is not None
            ),
            default=None,
        )
        if session_start is not None and last is not None and last < session_start:
            last = max(session_start, c.connected_at or session_start)
        if last is None or now - last > self.stale_after:
            return FeedState.STALE
        return FeedState.OK

    def is_fresh(self, ref: ScripRef, now: datetime) -> bool:
        conn = self.conn_of(ref)
        return conn is not None and self.conn_state(conn, now) is FeedState.OK

    def evaluate(self, now: datetime, conn_ids: list[str]) -> dict[str, Any]:
        states = {cid: self.conn_state(cid, now) for cid in conn_ids}
        changed = {cid: s for cid, s in states.items() if self._states.get(cid) is not s}
        self._states.update(states)
        overall = (
            FeedState.STALE
            if FeedState.STALE in states.values()
            else FeedState.DISCONNECTED
            if FeedState.DISCONNECTED in states.values()
            else FeedState.OK
            if FeedState.OK in states.values()
            else FeedState.IDLE
        )
        status = {
            "at": now.isoformat(),
            "overall": overall.value,
            "connections": {
                cid: {
                    "state": s.value,
                    "instruments": len(self.refs_of(cid)),
                    "last_message_at": (
                        lm.isoformat()
                        if (lm := self._conns.get(cid, _Conn()).last_message_at)
                        else None
                    ),
                }
                for cid, s in states.items()
            },
        }
        if changed:
            for cid, s in changed.items():
                level = "warning" if s in (FeedState.STALE, FeedState.DISCONNECTED) else "info"
                getattr(log, level)("feed_state_changed", conn=cid, state=s.value)
            if self.on_change:
                self.on_change(status)
        return status
