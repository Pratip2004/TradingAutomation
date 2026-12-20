"""Pre-trade risk gate (§6.6). Every order intent passes `RiskManager.check` before the OMS sends
it (the OMS is the only holder of the broker adapter), in this order:

1. kill switch (account / deployment), paused deployment, session open, feed fresh
2. daily loss: account and deployment net P&L (realised + unrealised − charges) above −limit
3. quantity: whole lots, lots ≤ min(hard cap, deployment limit), ≤ freeze qty
4. open positions (account / deployment) and open orders (account / deployment)
5. margin: a basket approved by `approve_basket`, else this order alone vs available funds
6. order value ≤ ₹1 cr (equity/derivatives) or ₹3.5 cr (commodity)
7. price: LIMIT price on the tick grid and within ±price_band_pct of LTP
(8. the 8 OPS bucket and the 25-modification limit live in the OMS.)

Risk-reducing intents (exits, square-off, kill flatten) only face the checks the broker would
reject them on anyway (session, quantity grid, value, price). Kill, pause, stale feed, loss limits,
position/order caps and margin stop *new* risk only — never a way out.

A rule whose dependency isn't wired (no limits, ledger, margin source) is skipped: replays and unit
tests wire only what they exercise; the worker wires everything.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from app.broker.paper.adapter import QuoteSource
from app.core.calendar import MarketCalendar
from app.core.clock import Clock
from app.core.enums import Exchange, OrderType
from app.core.ids import new_id
from app.core.logging import get_logger
from app.instruments.ids import ScripRef
from app.oms.models import ManagedOrder, OrderIntent
from app.portfolio.pnl import PnLLedger
from app.risk.kill import KillState
from app.risk.limits import DeploymentLimits, RiskLimits, deployment_limits
from app.risk.margin import BasketMargin, FundsSource, MarginSource, PaperFunds, basket_margin
from app.risk.sizing import SizingInputs, SizingResult, size_lots
from app.strategy.schema import StrategySpec

log = get_logger(__name__)

__all__ = ["BasketApproval", "KillState", "RiskDecision", "RiskManager"]

ORDER_VALUE_CAP = {
    Exchange.NSE: Decimal(10_000_000),
    Exchange.BSE: Decimal(10_000_000),
    Exchange.MCX: Decimal(35_000_000),
}
HUNDRED = Decimal(100)

OpenOrders = Callable[[], Awaitable[list[ManagedOrder]]]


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


@dataclass(frozen=True, slots=True)
class BasketApproval:
    ok: bool
    basket_id: str | None = None
    reason: str | None = None
    margin: BasketMargin | None = None
    available: Decimal | None = None


@dataclass
class _Basket:
    deployment_id: str
    remaining: dict[str, int]  # leg_id → qty still to place under this approval
    securities: tuple[str, ...]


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
        limits: RiskLimits | None = None,
        overrides_for: Callable[[str], dict[str, object] | None] = lambda _d: None,
        ledger: PnLLedger | None = None,
        quotes: QuoteSource | None = None,
        open_orders: OpenOrders | None = None,
        margin: MarginSource | None = None,
        funds: FundsSource | None = None,
    ) -> None:
        self.clock = clock
        self.calendar = calendar
        self.kill = kill
        self.hard_max_lots = hard_max_lots_per_order
        self.is_paused = is_paused
        self.is_feed_ok = is_feed_ok
        self.limits = limits
        self.overrides_for = overrides_for
        self.ledger = ledger
        self.quotes = quotes
        self.open_orders = open_orders
        self.margin = margin
        self.funds = funds
        self._baskets: dict[str, _Basket] = {}

    # ---------- per order ----------

    async def check(self, intent: OrderIntent, *, order_id: str | None = None) -> RiskDecision:
        d = self._sync_checks(intent)
        if d.ok and not intent.purpose.reduces_risk:
            d = await self._async_checks(intent, order_id)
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

    def deployment_limits(self, deployment_id: str) -> DeploymentLimits | None:
        if self.limits is None:
            return None
        return deployment_limits(self.limits, self.overrides_for(deployment_id))

    def _sync_checks(self, i: OrderIntent) -> RiskDecision:
        c = i.contract
        new_risk = not i.purpose.reduces_risk
        # 1. kill switch, pause, session, feed
        killed = self.kill.blocks(i.deployment_id) if new_risk else None
        if killed is not None:
            return RiskDecision.reject(f"kill switch active ({killed.scope}: {killed.reason})")
        if new_risk and self.is_paused(i.deployment_id):
            return RiskDecision.reject("deployment is paused")
        if not self.calendar.is_open(c.feed_segment, self.clock.now()):
            return RiskDecision.reject(f"{c.feed_segment} market is closed")
        if new_risk and not self.is_feed_ok(c.ref):
            return RiskDecision.reject("market data is stale")
        # 2. daily loss
        if new_risk and (loss := self.daily_loss_breach(i.deployment_id)) is not None:
            return RiskDecision.reject(loss)
        # 3. quantity
        if i.qty <= 0 or i.qty % c.lot_size:
            return RiskDecision.reject(
                f"quantity {i.qty} isn't a whole number of lots ({c.lot_size})"
            )
        lots = i.qty // c.lot_size
        if new_risk:
            cap, what = self.hard_max_lots, "hard cap"
            dl = self.deployment_limits(i.deployment_id)
            if dl is not None and dl.max_lots_per_order < cap:
                cap, what = dl.max_lots_per_order, "lots-per-order limit"
            if lots > cap:
                return RiskDecision.reject(f"{lots} lots exceeds the {what} of {cap}")
        if c.freeze_qty and i.qty > c.freeze_qty:
            return RiskDecision.reject(
                f"quantity {i.qty} exceeds the freeze quantity {c.freeze_qty}"
            )
        # 6. order value
        ltp = self._ltp(c.ref)
        price = i.limit_price if i.order_type is OrderType.LIMIT else ltp
        if price is not None:
            value = price * i.qty * c.multiplier
            cap_value = ORDER_VALUE_CAP[c.exchange]
            if value > cap_value:
                return RiskDecision.reject(
                    f"order value ₹{value:,.0f} exceeds the ₹{cap_value:,.0f} per-order cap"
                )
        # 7. price sanity
        if i.order_type is OrderType.LIMIT:
            if i.limit_price is None or i.limit_price <= 0:
                return RiskDecision.reject("LIMIT order without a positive price")
            if (i.limit_price / c.tick_size) % 1:
                return RiskDecision.reject(
                    f"price {i.limit_price} isn't a multiple of the tick {c.tick_size}"
                )
            if ltp is not None and self.limits is not None:
                band = self.limits.price_band_pct / HUNDRED * ltp
                if abs(i.limit_price - ltp) > band:
                    return RiskDecision.reject(
                        f"limit {i.limit_price} is more than {self.limits.price_band_pct}% "
                        f"from LTP {ltp}"
                    )
        return RiskDecision.allow()

    def _ltp(self, ref: ScripRef) -> Decimal | None:
        if self.quotes is None:
            return None
        q = self.quotes.quote(ref)
        return q.ltp if q is not None else None

    def daily_loss_breach(self, deployment_id: str | None = None) -> str | None:
        """Why new risk is blocked by a daily loss limit (account, or this deployment), if it is."""
        if self.ledger is None or self.quotes is None or self.limits is None:
            return None
        snap = self.ledger.snapshot(self.quotes)
        if snap.account.net <= -self.limits.account_daily_loss:
            return (
                f"account daily loss ₹{-snap.account.net:,.2f} reached the "
                f"₹{self.limits.account_daily_loss:,.0f} limit"
            )
        if deployment_id is None:
            return None
        dep = snap.by_deployment.get(deployment_id)
        dl = self.deployment_limits(deployment_id)
        if dep is not None and dl is not None and dep.net <= -dl.daily_loss:
            return f"deployment daily loss ₹{-dep.net:,.2f} reached the ₹{dl.daily_loss:,.0f} limit"
        return None

    async def _async_checks(self, i: OrderIntent, order_id: str | None) -> RiskDecision:
        # 4. open positions / open orders
        if self.open_orders is not None and self.limits is not None:
            working = [o for o in await self.open_orders() if o.internal_id != order_id]
            capped = self._caps(i, working)
            if capped is not None:
                return RiskDecision.reject(capped)
        # 5. margin
        if self.margin is None or self.funds is None:
            return RiskDecision.allow()
        basket = self._baskets.get(i.basket_id) if i.basket_id else None
        if basket is not None and basket.remaining.get(i.leg_id, 0) >= i.qty:
            basket.remaining[i.leg_id] -= i.qty
            if not any(basket.remaining.values()):
                del self._baskets[i.basket_id or ""]
            return RiskDecision.allow()
        try:
            need = await self.margin.required(i)
            have = await self.funds.available(i)
        except Exception as e:  # a failed margin lookup must block, not crash
            return RiskDecision.reject(f"margin check failed: {e}")
        d = self._enough(need, have)
        if d.ok and isinstance(self.funds, PaperFunds):
            self.funds.block(i.deployment_id, i.contract.security_id, need)
        return d

    def _caps(self, i: OrderIntent, working: list[ManagedOrder]) -> str | None:
        assert self.limits is not None
        dep = i.deployment_id
        dl = self.deployment_limits(dep)
        assert dl is not None
        n_all = len(working) + 1
        n_dep = sum(1 for o in working if o.intent.deployment_id == dep) + 1
        if n_all > self.limits.max_open_orders:
            return f"{n_all} open orders exceeds the limit of {self.limits.max_open_orders}"
        if n_dep > dl.max_open_orders:
            return (
                f"{n_dep} open orders for the deployment exceeds the limit of {dl.max_open_orders}"
            )
        if self.ledger is None:
            return None
        key = (dep, i.contract.security_id)
        taken = self.ledger.positions() | {
            (o.intent.deployment_id, o.intent.contract.security_id)
            for o in working
            if not o.intent.purpose.reduces_risk
        }
        if key in taken:
            return None  # adding to / working on a position already counted
        after = taken | {key}
        if len(after) > self.limits.max_open_positions:
            return (
                f"{len(after)} open positions exceeds the limit of {self.limits.max_open_positions}"
            )
        n_dep_pos = sum(1 for d, _s in after if d == dep)
        if n_dep_pos > dl.max_open_positions:
            return (
                f"{n_dep_pos} open positions for the deployment exceeds the limit of "
                f"{dl.max_open_positions}"
            )
        return None

    def _enough(self, need: Decimal, have: Decimal) -> RiskDecision:
        buffer = self.limits.margin_buffer_pct if self.limits is not None else Decimal(10)
        want = need * (1 + buffer / HUNDRED)
        if have < want:
            return RiskDecision.reject(
                f"insufficient margin: need ₹{need:,.2f} (+{buffer}% buffer), "
                f"available ₹{have:,.2f}"
            )
        return RiskDecision.allow()

    # ---------- baskets ----------

    async def approve_basket(self, intents: Sequence[OrderIntent]) -> BasketApproval:
        """Approve a multi-leg entry's margin as a whole (hedge-aware) before its first order.
        Each leg's order then passes rule 5 against this approval instead of alone; every other
        rule still runs per order."""
        if not intents:
            return BasketApproval(False, reason="empty basket")
        if self.margin is None or self.funds is None:
            return BasketApproval(True)  # no margin gate wired
        dep = intents[0].deployment_id
        try:
            bm = await basket_margin(intents, self.margin)
            have = await self.funds.available(intents[0])
        except Exception as e:
            return BasketApproval(False, reason=f"margin check failed: {e}")
        d = self._enough(bm.required, have)
        log.info(
            "risk.basket",
            deployment_id=dep,
            legs=[i.leg_id for i in intents],
            required=str(bm.required),
            available=str(have),
            capped=bm.capped_legs,
            ok=d.ok,
        )
        if not d.ok:
            return BasketApproval(False, reason=d.reason, margin=bm, available=have)
        bid = new_id("bk")
        self._baskets[bid] = _Basket(
            dep,
            {i.leg_id: i.qty for i in intents},
            tuple(i.contract.security_id for i in intents),
        )
        if isinstance(self.funds, PaperFunds):
            for i, need in zip(intents, bm.per_leg, strict=True):
                self.funds.block(dep, i.contract.security_id, need)
        return BasketApproval(True, bid, margin=bm, available=have)

    async def size_entry(
        self,
        spec: StrategySpec,
        deployment_id: str,
        unit_basket: Sequence[OrderIntent],
        *,
        risk_per_lot: Decimal | None,
        max_leg_lots: int,
    ) -> SizingResult:
        """Strategy lots for an entry (rule 3); `unit_basket` is the entry at one strategy lot."""
        if spec.sizing.mode == "fixed_lots":
            return SizingResult(spec.lots)
        limits = self.limits or RiskLimits()
        dl = deployment_limits(limits, self.overrides_for(deployment_id))
        margin_per_lot: Decimal | None = None
        if spec.sizing.mode == "capital_pct" and self.margin is not None and unit_basket:
            try:
                margin_per_lot = (await basket_margin(unit_basket, self.margin)).required
            except Exception as e:
                return SizingResult(0, f"capital_pct sizing: margin check failed: {e}")
        res = size_lots(
            spec,
            SizingInputs(
                capital=dl.capital,
                risk_per_lot=risk_per_lot,
                margin_per_lot=margin_per_lot,
                max_leg_lots=max_leg_lots,
                max_lots_per_order=self.hard_max_lots
                if self.limits is None
                else min(dl.max_lots_per_order, self.hard_max_lots),
                risk_pct_ceiling=limits.per_trade_risk_pct,
            ),
        )
        log.info(
            "risk.sizing",
            deployment_id=deployment_id,
            mode=spec.sizing.mode,
            lots=res.lots,
            risk_per_lot=str(risk_per_lot) if risk_per_lot is not None else None,
            margin_per_lot=str(margin_per_lot) if margin_per_lot is not None else None,
            reason=res.reason,
        )
        return res

    def release_basket(self, basket_id: str | None) -> None:
        """Drop an approval whose remaining legs won't be placed (failed / aborted entry), and
        unblock paper margin for legs that never opened a position."""
        b = self._baskets.pop(basket_id, None) if basket_id else None
        if b is None or not isinstance(self.funds, PaperFunds):
            return
        for sid in b.securities:
            held = self.ledger.net_qty(b.deployment_id, sid) if self.ledger is not None else 0
            if held == 0:
                self.funds.release(b.deployment_id, sid)
