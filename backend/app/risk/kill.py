"""Kill-switch state (rule 7): per scope — the account, or one deployment — persisted as an
append-only event log (`kill_events`) so a kill survives restarts until it is manually reset.

This module is only the state; `risk.killswitch.KillSwitch` carries out a kill (cancel, flatten).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

ACCOUNT = "account"


class KillSource(StrEnum):
    MANUAL = "manual"  # UI / Telegram / MCP / CLI
    DAILY_LOSS = "daily_loss"
    REJECTIONS = "rejections"  # N consecutive order rejections
    RECONCILE = "reconcile"  # unresolvable reconciliation mismatch
    TOKEN = "token"  # noqa: S105  (token failure with an open intraday position)
    FAULT = "fault"


@dataclass(frozen=True, slots=True)
class KillEvent:
    scope: str  # ACCOUNT or a deployment id
    active: bool  # True = trigger, False = reset
    reason: str
    source: KillSource
    at: datetime
    policy: str | None = None


class KillStore(Protocol):
    async def append(self, event: KillEvent) -> None: ...

    async def events(self) -> list[KillEvent]: ...


class InMemoryKillStore:
    def __init__(self) -> None:
        self.log: list[KillEvent] = []

    async def append(self, event: KillEvent) -> None:
        self.log.append(event)

    async def events(self) -> list[KillEvent]:
        return list(self.log)


@dataclass
class KillState:
    """Active kills by scope. Synchronous reads (the risk gate runs on every order); writes are
    recorded in `pending` and flushed to the store by the caller (`KillSwitch`)."""

    _active: dict[str, KillEvent] = field(default_factory=dict)
    pending: list[KillEvent] = field(default_factory=list)

    # ---------- reads ----------

    @property
    def active(self) -> bool:
        """The account-wide kill."""
        return ACCOUNT in self._active

    @property
    def reason(self) -> str | None:
        e = self._active.get(ACCOUNT)
        return e.reason if e else None

    @property
    def since(self) -> datetime | None:
        e = self._active.get(ACCOUNT)
        return e.at if e else None

    def blocks(self, deployment_id: str) -> KillEvent | None:
        """The kill that stops new risk for this deployment (account first), if any."""
        return self._active.get(ACCOUNT) or self._active.get(deployment_id)

    def scopes(self) -> dict[str, KillEvent]:
        return dict(self._active)

    # ---------- writes ----------

    def trigger(
        self,
        reason: str,
        at: datetime,
        *,
        scope: str = ACCOUNT,
        source: KillSource = KillSource.MANUAL,
        policy: str | None = None,
    ) -> bool:
        """True when this activated the kill (False: that scope was already killed)."""
        if scope in self._active:
            return False
        e = KillEvent(scope, True, reason, source, at, policy)
        self._active[scope] = e
        self.pending.append(e)
        return True

    def reset(self, at: datetime, *, scope: str = ACCOUNT, reason: str = "manual reset") -> bool:
        if scope not in self._active:
            return False
        del self._active[scope]
        self.pending.append(KillEvent(scope, False, reason, KillSource.MANUAL, at))
        return True

    def drain(self) -> list[KillEvent]:
        out, self.pending = self.pending, []
        return out

    @classmethod
    def restore(cls, events: list[KillEvent]) -> KillState:
        """Replay the event log: the last event per scope wins."""
        s = cls()
        s.load(events)
        return s

    def load(self, events: list[KillEvent]) -> None:
        """`restore` in place (the state object is shared by the risk gate and the switch)."""
        self._active.clear()
        for e in sorted(events, key=lambda e: e.at):
            if e.active:
                self._active[e.scope] = e
            else:
                self._active.pop(e.scope, None)
