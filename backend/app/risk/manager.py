"""Pre-trade risk gate. Every order intent passes `RiskManager.check` before the OMS sends it.

Phase 3 implements the structural rules (§6.6 #1 and the quantity caps); Phase 4 adds daily-loss,
sizing, open-position/order limits, margin, order-value and price-sanity checks here — the OMS
already routes every intent through this single entry point.

Risk-reducing intents (exits, square-off, kill flatten) are never blocked by the kill switch, a
paused deployment or a stale feed: those rules stop *new* risk only.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from app.core.calendar import MarketCalendar
from app.core.clock import Clock
from app.core.logging import get_logger
from app.instruments.ids import ScripRef
from app.oms.models import OrderIntent

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class RiskDecision:
    ok: bool
    reason: str | None = None

    @classmethod
    def allow(cls) -> RiskDecision:
        return cls(True)

    @classmethod
    def reject(cls, reason: str) -> RiskDecision:
        return cls(False, reason)


@dataclass
class KillState:
    """Kill switch state. Persistence (survives restarts until reset) arrives in Phase 4."""

    active: bool = False
    reason: str | None = None
    since: datetime | None = None

    def trigger(self, reason: str, at: datetime) -> None:
        if not self.active:
            self.active, self.reason, self.since = True, reason, at

    def reset(self) -> None:
        self.active, self.reason, self.since = False, None, None


class RiskManager:
    def __init__(
        self,
        *,
        clock: Clock,
        calendar: MarketCalendar,
        kill: KillState,
        hard_max_lots_per_order: int,
        is_paused: Callable[[str], bool] = lambda _d: False,
        is_feed_ok: Callable[[ScripRef], bool] = lambda _r: True,
    ) -> None:
        self.clock = clock
        self.calendar = calendar
        self.kill = kill
        self.hard_max_lots = hard_max_lots_per_order
        self.is_paused = is_paused
        self.is_feed_ok = is_feed_ok

    async def check(self, intent: OrderIntent) -> RiskDecision:
        d = self._check(intent)
        log.info(
            "risk.decision",
            deployment_id=intent.deployment_id,
            leg_id=intent.leg_id,
            security_id=intent.contract.security_id,
            purpose=intent.purpose,
            side=intent.side,
            qty=intent.qty,
            ok=d.ok,
            reason=d.reason,
        )
        return d

    def _check(self, i: OrderIntent) -> RiskDecision:
        c = i.contract
        new_risk = not i.purpose.reduces_risk
        # 1. kill switch, pause, session, feed
        if new_risk and self.kill.active:
            return RiskDecision.reject(f"kill switch active ({self.kill.reason})")
        if new_risk and self.is_paused(i.deployment_id):
            return RiskDecision.reject("deployment is paused")
        if not self.calendar.is_open(c.feed_segment, self.clock.now()):
            return RiskDecision.reject(f"{c.feed_segment} market is closed")
        if new_risk and not self.is_feed_ok(c.ref):
            return RiskDecision.reject("market data is stale")
        # 3./6. quantity: whole lots, hard lot cap (entries), freeze quantity
        if i.qty <= 0 or i.qty % c.lot_size:
            return RiskDecision.reject(
                f"quantity {i.qty} isn't a whole number of lots ({c.lot_size})"
            )
        lots = i.qty // c.lot_size
        if new_risk and lots > self.hard_max_lots:
            return RiskDecision.reject(f"{lots} lots exceeds the hard cap of {self.hard_max_lots}")
        if c.freeze_qty and i.qty > c.freeze_qty:
            return RiskDecision.reject(
                f"quantity {i.qty} exceeds the freeze quantity {c.freeze_qty}"
            )
        return RiskDecision.allow()
