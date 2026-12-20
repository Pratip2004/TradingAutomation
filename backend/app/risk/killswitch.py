"""Kill switch (rule 7): triggers a kill, persists it, and carries out the kill policy.

Scopes: the account (every deployment) or one deployment. Policies (`RiskLimits.kill_policy`):
- square_off_all: cancel working entry orders, halt the runtimes (each flattens its legs with
  KILL orders, short legs bought back before hedges are sold), then flatten any of our positions
  no running runtime owns (orphans), again shorts first.
- flatten_strategy_only: like square_off_all for a deployment-scope kill; an account-scope kill
  still flattens everything (an account breach is an account breach).
- cancel_open_orders: cancel working entry orders and pause the runtimes — positions stay open and
  their stops keep being managed; flattening is left to the user.
Working *exit* orders are never cancelled: they reduce risk.

Triggers: manual (`trigger`), the daily-loss monitor (`watch`, called every heartbeat), N
consecutive broker rejections (`on_order`, an OMS listener) and token failure (`on_token_failure`).
A kill stays active across restarts until `reset`; a reset doesn't un-halt runtimes (manual).
Manual positions (no IA: tag) never pass through our OMS and are never touched here; the
`kill_include_manual` option needs broker-side position flattening (Phase 8, live).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from app.broker.base import OrderEvent
from app.core.clock import Clock
from app.core.enums import Mode, OrderStatus, OrderType, Product, Side
from app.core.logging import get_logger
from app.oms.manager import OmsError, OrderManager
from app.oms.models import ManagedOrder, OrderIntent, OrderPurpose
from app.portfolio.pnl import PnLLedger
from app.risk.kill import ACCOUNT, KillSource, KillState, KillStore
from app.risk.limits import KillPolicy, RiskLimits
from app.strategy.runtime import StrategyRuntime

log = get_logger(__name__)

Alert = Callable[[str, str], Awaitable[None]]  # (level, message)


@dataclass
class KillResult:
    scope: str
    activated: bool
    policy: KillPolicy | None = None
    cancelled: list[str] = field(default_factory=list)
    halted: list[str] = field(default_factory=list)
    paused: list[str] = field(default_factory=list)
    orphan_orders: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class KillSwitch:
    def __init__(
        self,
        *,
        state: KillState,
        store: KillStore,
        oms: OrderManager,
        ledger: Callable[[], PnLLedger | None],
        runtimes: Callable[[], Mapping[str, StrategyRuntime]],
        limits: Callable[[], RiskLimits],
        clock: Clock,
        mode: Mode,
        alert: Alert | None = None,
    ) -> None:
        self.state = state
        self.store = store
        self.oms = oms
        self.ledger = ledger
        self.runtimes = runtimes
        self.limits = limits
        self.clock = clock
        self.mode = mode
        self.alert = alert
        self._rejections = 0

    # ---------- triggers ----------

    async def trigger(
        self, reason: str, *, scope: str = ACCOUNT, source: KillSource = KillSource.MANUAL
    ) -> KillResult:
        policy = self.limits().kill_policy
        now = self.clock.now()
        if not self.state.trigger(reason, now, scope=scope, source=source, policy=policy.value):
            return KillResult(scope, False)
        await self._flush()
        log.error("kill.triggered", scope=scope, reason=reason, source=source, policy=policy)
        await self._alert("critical", f"KILL {scope}: {reason} ({source}, {policy})")
        result = await self._execute(scope, policy, reason)
        if result.errors:
            await self._alert("critical", f"KILL {scope} problems: {'; '.join(result.errors)}")
        return result

    async def reset(self, *, scope: str = ACCOUNT, reason: str = "manual reset") -> bool:
        done = self.state.reset(self.clock.now(), scope=scope, reason=reason)
        if done:
            await self._flush()
            log.warning("kill.reset", scope=scope, reason=reason)
            await self._alert("warning", f"kill reset for {scope}: {reason}")
        return done

    async def watch(self, now: datetime | None = None) -> list[KillResult]:
        """Daily-loss monitor: kill the account or a deployment once its loss reaches the limit."""
        ledger = self.ledger()
        risk = self.oms.risk
        if ledger is None or risk.quotes is None or risk.limits is None:
            return []
        out: list[KillResult] = []
        if not self.state.active and (why := risk.daily_loss_breach()) is not None:
            out.append(await self.trigger(why, source=KillSource.DAILY_LOSS))
            return out
        for dep in sorted(ledger.snapshot(risk.quotes).by_deployment):
            if self.state.blocks(dep) is None and (why := risk.daily_loss_breach(dep)) is not None:
                out.append(await self.trigger(why, scope=dep, source=KillSource.DAILY_LOSS))
        return out

    async def on_order(self, order: ManagedOrder, _ev: OrderEvent | None) -> None:
        """OMS listener: N consecutive broker rejections kill the account. Risk-gate refusals
        don't count (they are our own rules working); a fill or an accepted order resets the run."""
        if order.status is OrderStatus.REJECTED:
            if (order.reason or "").startswith("risk:"):
                return
            self._rejections += 1
            n = self.limits().max_consecutive_rejections
            if self._rejections >= n and not self.state.active:
                await self.trigger(
                    f"{self._rejections} consecutive order rejections (last: {order.reason})",
                    source=KillSource.REJECTIONS,
                )
        elif order.status in (OrderStatus.OPEN, OrderStatus.PARTIAL, OrderStatus.FILLED):
            self._rejections = 0

    async def on_token_failure(self, detail: str) -> KillResult | None:
        """The token can't be renewed: with positions open, flatten while orders may still go
        through (the runtimes' square-off ladder keeps retrying)."""
        ledger = self.ledger()
        if ledger is None or not ledger.open_books():
            await self._alert("critical", f"token failure (no open positions): {detail}")
            return None
        return await self.trigger(f"token failure: {detail}", source=KillSource.TOKEN)

    # ---------- execution ----------

    async def _execute(self, scope: str, policy: KillPolicy, reason: str) -> KillResult:
        res = KillResult(scope, True, policy)
        runtimes = self.runtimes()
        targets = [d for d in runtimes if scope == ACCOUNT or d == scope]
        await self._cancel_entries(scope, res)
        flatten = policy is not KillPolicy.CANCEL_OPEN_ORDERS
        for dep in targets:
            rt = runtimes[dep]
            try:
                if flatten:
                    await rt.halt(f"kill: {reason}")
                    res.halted.append(dep)
                else:
                    await rt.pause()
                    res.paused.append(dep)
            except Exception as e:  # one runtime's failure must not stop the others
                res.errors.append(f"{dep}: {e}")
                log.exception("kill.runtime_failed", deployment_id=dep)
        if flatten:
            await self._flatten_orphans(scope, set(runtimes), res)
        log.warning(
            "kill.executed",
            scope=scope,
            policy=policy,
            cancelled=len(res.cancelled),
            halted=res.halted,
            paused=res.paused,
            orphans=len(res.orphan_orders),
        )
        return res

    async def _cancel_entries(self, scope: str, res: KillResult) -> None:
        for o in await self.oms.store.non_terminal():
            if o.intent.purpose.reduces_risk:
                continue
            if scope != ACCOUNT and o.intent.deployment_id != scope:
                continue
            if o.broker_order_id is None:
                continue  # not at the broker yet; the risk gate refuses it
            try:
                await self.oms.cancel(o.internal_id)
                res.cancelled.append(o.internal_id)
            except OmsError as e:
                res.errors.append(f"cancel {o.internal_id}: {e}")

    async def _flatten_orphans(self, scope: str, owned: set[str], res: KillResult) -> None:
        """Our positions that no running runtime manages (e.g. a stopped deployment)."""
        ledger = self.ledger()
        if ledger is None:
            return
        books = [
            (dep, c, q)
            for dep, c, q in ledger.open_books()
            if dep not in owned and (scope == ACCOUNT or dep == scope)
        ]
        # shorts first (buy back), hedges last
        books.sort(key=lambda b: b[2] > 0)
        for dep, c, qty in books:
            intent = OrderIntent(
                deployment_id=dep,
                leg_id="kill",
                contract=c,
                side=Side.SELL if qty > 0 else Side.BUY,
                qty=abs(qty),
                order_type=OrderType.MARKET,
                product=Product.INTRADAY,
                mode=self.mode,
                purpose=OrderPurpose.KILL,
            )
            try:
                o = await self.oms.submit(intent)
                res.orphan_orders.append(o.internal_id)
                if o.status is OrderStatus.REJECTED:
                    res.errors.append(f"flatten {c.trading_symbol}: {o.reason}")
            except OmsError as e:
                res.errors.append(f"flatten {c.trading_symbol}: {e}")

    async def _flush(self) -> None:
        for e in self.state.drain():
            try:
                await self.store.append(e)
            except Exception:  # the kill is active in memory regardless; say so loudly
                log.exception("kill.persist_failed", scope=e.scope)
                await self._alert("critical", f"kill state for {e.scope} could not be saved")

    async def _alert(self, level: str, message: str) -> None:
        if self.alert is not None:
            try:
                await self.alert(level, message)
            except Exception:
                log.exception("kill.alert_failed")
