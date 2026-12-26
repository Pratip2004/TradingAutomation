"""TradingEngine: the worker's paper trading stack, running every active deployment on live data.

One stack per worker: QuoteBook → PaperBroker ← OrderManager (Postgres order store) ← RiskManager
(account limits, persistent kill state, day P&L ledger, paper funds, /margin) — plus the
KillSwitch and one StrategyRuntime per deployment. The engine is fed from outside:
`on_tick` (price feed), `on_bar` (1-minute candles) and `on_clock` (every second); it publishes
state for the API/UI through `EngineSink`.

LIVE deployments are refused here until Phase 8 (`IndstocksBroker` order paths).

Deployment lifecycle (`deployments.status`): CREATED → RUNNING ⇄ PAUSED → STOPPED; HALTED by a kill
(or the exit ladder). STOPPED with open legs keeps its runtime until flat (it squares off first).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

import pandas as pd

from app.broker.indstocks.ratelimit import TokenBucket
from app.broker.paper.adapter import PaperBroker
from app.broker.paper.fill_model import FillModel
from app.core.calendar import MarketCalendar
from app.core.clock import IST, Clock
from app.core.enums import CandleInterval, Exchange, Mode
from app.core.logging import get_logger
from app.instruments.contracts import Contract, ContractUniverse
from app.instruments.ids import ScripRef
from app.marketdata.candles import Bar
from app.marketdata.quotebook import QuoteBook
from app.marketdata.ticks import FeedMode
from app.oms.manager import OrderManager
from app.oms.models import ManagedOrder
from app.oms.reconciler import Reconciler
from app.oms.recovery import restore_paper_book
from app.oms.store import OrderStore
from app.portfolio.pnl import PnLLedger
from app.risk.kill import ACCOUNT, KillSource, KillState, KillStore
from app.risk.killswitch import KillResult, KillSwitch
from app.risk.limits import RiskLimits
from app.risk.manager import RiskManager
from app.risk.margin import MarginSource, PaperFunds
from app.strategy.compiler import compile_spec
from app.strategy.paper_replay import ContractSource, _refs, _warmup_minutes
from app.strategy.repository import Deployment, DeploymentStatus, StrategyRepository
from app.strategy.runtime import RuntimeDeps, RuntimeStateStore, StrategyRuntime
from app.strategy.state import Phase, RuntimeState

log = get_logger(__name__)

RECONCILE_EVERY = timedelta(seconds=60)

QuoteSeeder = Callable[[list[ScripRef]], Awaitable[dict[ScripRef, Decimal]]]  # REST LTP snapshot
CandleHistory = Callable[[ScripRef, date, int], Awaitable[pd.DataFrame]]  # bars before the day
TodayBars = Callable[[ScripRef, date], Awaitable[pd.DataFrame]]
ACTIVE = (DeploymentStatus.RUNNING, DeploymentStatus.PAUSED, DeploymentStatus.HALTED)


class EngineError(Exception):
    """A command the engine refuses (shown to the user as is)."""


class Feed(Protocol):
    async def watch(self, owner: str, refs: Iterable[ScripRef], mode: FeedMode) -> None: ...

    def is_fresh(self, ref: ScripRef, now: datetime) -> bool: ...


class EngineSink(Protocol):
    async def event(self, kind: str, payload: dict[str, Any]) -> None: ...

    async def snapshot(self, payload: dict[str, Any]) -> None: ...


class LimitsSource(Protocol):
    async def load(self) -> tuple[RiskLimits, list[str]]: ...


@dataclass
class EngineDeps:
    clock: Clock
    calendar: MarketCalendar
    strategies: StrategyRepository
    states: RuntimeStateStore
    orders: OrderStore
    kill_store: KillStore
    limits: LimitsSource
    contracts: ContractSource
    history: CandleHistory
    today_bars: TodayBars
    feed: Feed
    sink: EngineSink
    hard_max_lots_per_order: int
    paper_funds: Decimal
    margin: MarginSource | None = None
    seed_quotes: QuoteSeeder | None = None  # first price for a new subscription (live: REST LTP)
    ops_bucket: TokenBucket | None = None
    fill: FillModel = field(default_factory=FillModel)


@dataclass
class _Running:
    dep: Deployment
    rt: StrategyRuntime
    universe: ContractUniverse
    name: str


class TradingEngine:
    def __init__(self, d: EngineDeps) -> None:
        self.d = d
        self.clock = d.clock
        self.quotes = QuoteBook()
        self.kill = KillState()
        self.contracts: dict[str, Contract] = {}
        self.running: dict[str, _Running] = {}
        self.limits = RiskLimits()
        self.day = d.clock.now().astimezone(IST).date()
        self.ledger = PnLLedger(self.day)
        self.funds = PaperFunds(d.paper_funds, self.ledger)
        self.broker = PaperBroker(
            self.quotes, lambda _seg, sid: self.contracts.get(sid), d.clock, d.calendar,
            fills=d.fill,
        )  # fmt: skip
        self.risk = RiskManager(
            clock=d.clock,
            calendar=d.calendar,
            kill=self.kill,
            hard_max_lots_per_order=d.hard_max_lots_per_order,
            is_paused=self._is_paused,
            is_feed_ok=lambda ref: d.feed.is_fresh(ref, d.clock.now()),
            limits=self.limits,
            overrides_for=self._overrides,
            ledger=self.ledger,
            quotes=self.quotes,
            open_orders=d.orders.non_terminal,
            margin=d.margin,
            funds=self.funds,
        )
        self.oms = OrderManager(
            self.broker, d.orders, self.risk, clock=d.clock,
            ops_bucket=d.ops_bucket or TokenBucket(8),
        )  # fmt: skip
        self.oms.subscribe(self._on_order)
        self.switch = KillSwitch(
            state=self.kill,
            store=d.kill_store,
            oms=self.oms,
            ledger=lambda: self.ledger,
            runtimes=lambda: {k: r.rt for k, r in self.running.items()},
            limits=lambda: self.limits,
            clock=d.clock,
            mode=Mode.PAPER,
            alert=self._alert,
        )
        self.oms.subscribe(self.switch.on_order)
        self._last_watch: datetime | None = None
        self._last_reconcile: datetime | None = None
        self._reconcile_issues: frozenset[str] = frozenset()
        self._last_snapshot: datetime | None = None

    # ================================================================ lifecycle

    async def start(self) -> None:
        """Worker start: limits, kill state, the paper book, then every active deployment."""
        await self.reload_limits()
        self.kill.load(await self.d.kill_store.events())
        now = self.clock.now()
        dropped = await restore_paper_book(self.broker, self.d.orders, now)
        await self.ledger.load(self.d.orders)
        report = await Reconciler(self.oms, clock=self.clock).run()
        log.info("engine.restored", dropped_orders=len(dropped), reconcile_clean=report.clean)
        for dep in await self.d.strategies.deployments(*ACTIVE, DeploymentStatus.STOPPED):
            if dep.mode is not Mode.PAPER:
                log.error("engine.live_deployment_skipped", deployment_id=dep.id)
                continue
            if dep.status is DeploymentStatus.STOPPED and not await self._has_open_legs(dep.id):
                continue
            try:
                await self._boot(dep)
            except Exception as e:
                log.exception("engine.boot_failed", deployment_id=dep.id)
                await self._alert("error", f"deployment {dep.id} failed to start: {e}")
        await self.publish(force=True)

    async def reload_limits(self) -> RiskLimits:
        self.limits, notes = await self.d.limits.load()
        self.risk.limits = self.limits
        for n in notes:
            log.warning("engine.limits_clamped", note=n)
        return self.limits

    async def _has_open_legs(self, dep_id: str) -> bool:
        st = await self.d.states.load(dep_id)
        return bool(st and st.trade and st.trade.open_legs)

    async def _boot(self, dep: Deployment) -> _Running:
        sv = await self.d.strategies.get_version(dep.strategy_id, dep.strategy_version)
        spec = sv.spec
        compiled = compile_spec(spec)
        ex = Exchange(spec.exchange)
        listed = await self.d.contracts.contracts_for(ex, spec.underlying)
        live = [c for c in listed if c.expiry >= self.day]
        if not live:
            raise EngineError(f"no live {spec.underlying} contracts in the instruments master")
        universe = ContractUniverse(spec.underlying, ex, live)
        for c in live:
            self.contracts[c.security_id] = c
        spot = await self.d.contracts.spot_for(ex, spec.underlying)
        signal_ref, ref_price_ref = _refs(spec, universe, spot, self.day)
        history = await self._warmup(signal_ref, _warmup_minutes(compiled))
        state = await self.d.states.load(dep.id)

        async def universe_for() -> ContractUniverse:
            return universe

        async def subscribe(refs: list[ScripRef]) -> None:
            await self.d.feed.watch(dep.id, refs, FeedMode.FULL)
            await self._seed(refs)

        async def events(kind: str, payload: dict[str, Any]) -> None:
            await self.d.sink.event(
                "trade", {"type": kind, "name": spec.name, "mode": dep.mode.value, **payload}
            )

        deps = RuntimeDeps(
            self.oms, self.quotes, self.clock, self.d.calendar, self.d.states, universe_for,
            subscribe, events=events,
        )  # fmt: skip
        rt = StrategyRuntime(
            dep.id, compiled, deps, mode=Mode.PAPER, signal_ref=signal_ref,
            ref_price_ref=ref_price_ref, state=state, history=history,
        )  # fmt: skip
        run = _Running(dep, rt, universe, spec.name)
        self.running[dep.id] = run
        await subscribe([signal_ref, ref_price_ref])
        await rt.start_day(self.day)
        notes = await rt.recover()
        if dep.status is DeploymentStatus.PAUSED:
            await rt.pause()
        if dep.status is DeploymentStatus.STOPPED and rt.state.phase is not Phase.HALTED:
            await rt.halt("stopped: squaring off")
        if dep.status is DeploymentStatus.HALTED and rt.state.phase is not Phase.HALTED:
            await rt.halt(rt.state.halt_reason or "halted")
        log.info("engine.deployment_up", deployment_id=dep.id, phase=rt.state.phase, notes=notes)
        return run

    async def _seed(self, refs: list[ScripRef]) -> None:
        """A leg is ordered right after it is subscribed, before the feed's first tick: price it
        from a REST LTP snapshot (read-only) so MARKET orders and margin have a quote."""
        missing = [r for r in refs if self.quotes.quote(r) is None]
        if not missing or self.d.seed_quotes is None:
            return
        try:
            got = await self.d.seed_quotes(missing)
        except Exception as e:
            log.warning("engine.seed_quotes_failed", refs=[r.ws for r in missing], error=str(e))
            return
        now = self.clock.now()
        for ref, px in got.items():
            if self.quotes.quote(ref) is None:
                self.quotes.update(ref, px, now)

    async def _warmup(self, ref: ScripRef, minutes: int) -> pd.DataFrame:
        before = await self.d.history(ref, self.day, minutes)
        today = await self.d.today_bars(ref, self.day)
        if len(today):
            cutoff = self.clock.now().replace(second=0, microsecond=0)
            today = today[today["datetime"] < cutoff]  # closed candles only
        frames = [f for f in (before, today) if len(f)]
        return pd.concat(frames, ignore_index=True) if frames else before

    # ================================================================ feed

    async def on_tick(
        self,
        ref: ScripRef,
        ltp: Decimal,
        ts: datetime,
        bid: Decimal | None = None,
        ask: Decimal | None = None,
    ) -> None:
        q = self.quotes.update(ref, ltp, ts, bid, ask)
        await self.broker.on_quote(ref, q)
        for r in list(self.running.values()):
            try:
                await r.rt.on_tick(ref, ltp, ts)
            except Exception:
                log.exception("engine.tick_failed", deployment_id=r.dep.id)

    async def on_bar(self, bar: Bar) -> None:
        if bar.interval is not CandleInterval.M1:
            return
        for r in list(self.running.values()):
            if r.rt.signal_ref != bar.ref:
                continue
            try:
                await r.rt.on_minute_bar(
                    bar.start, float(bar.open), float(bar.high), float(bar.low),
                    float(bar.close), float(bar.volume),
                )  # fmt: skip
            except Exception:
                log.exception("engine.bar_failed", deployment_id=r.dep.id)

    async def on_clock(self, now: datetime) -> None:
        day = now.astimezone(IST).date()
        if day != self.day:
            await self._new_day(day)
        for r in list(self.running.values()):
            try:
                await r.rt.on_time(now)
            except Exception:
                log.exception("engine.time_failed", deployment_id=r.dep.id)
            await self._sync_status(r)
        if self._last_watch is None or now - self._last_watch >= timedelta(seconds=2):
            self._last_watch = now
            for res in await self.switch.watch(now):
                await self._after_kill(res)
        if self._last_reconcile is None or now - self._last_reconcile >= RECONCILE_EVERY:
            await self.reconcile()
        await self.publish()

    async def reconcile(self) -> dict[str, Any]:
        """§6.8: diff our orders/positions with the broker's. Alerts when the issue set changes;
        never places orders to "fix" anything."""
        self._last_reconcile = self.clock.now()
        report = await Reconciler(self.oms, clock=self.clock).run()
        issues = frozenset(f"{i.kind.value}: {i.detail}" for i in report.issues)
        if issues != self._reconcile_issues:
            if issues:
                await self._alert("critical", "Reconcile mismatch: " + "; ".join(sorted(issues)))
            elif self._reconcile_issues:
                await self._alert("info", "Reconcile clean again")
            self._reconcile_issues = issues
        return {"clean": report.clean, "updated": report.updated, "issues": sorted(issues)}

    async def _new_day(self, day: date) -> None:
        log.info("engine.new_day", day=str(day))
        self.day = day
        self.ledger = PnLLedger(day)
        self.funds.ledger = self.ledger
        self.risk.ledger = self.ledger
        await self.broker.expire_day_orders()
        for r in list(self.running.values()):
            await r.rt.start_day(day)

    async def _on_order(self, o: ManagedOrder, ev: object) -> None:
        await self.ledger.on_order(o, ev)  # type: ignore[arg-type]
        await self.funds.on_order(o, ev)  # type: ignore[arg-type]
        await self.d.sink.event("order", order_payload(o))

    # ================================================================ commands

    def _get(self, dep_id: str) -> _Running:
        r = self.running.get(dep_id)
        if r is None:
            raise EngineError(f"deployment {dep_id} isn't running")
        return r

    async def start_deployment(self, dep_id: str) -> dict[str, Any]:
        dep = await self.d.strategies.get_deployment(dep_id)
        if dep is None:
            raise EngineError(f"unknown deployment {dep_id}")
        if dep.mode is not Mode.PAPER:
            raise EngineError("LIVE deployments arrive in Phase 8")
        if dep_id in self.running:
            raise EngineError("already running")
        if self.kill.blocks(dep_id):
            raise EngineError(f"kill switch active: {self.kill.blocks(dep_id)}")
        await self.d.strategies.set_status(dep_id, DeploymentStatus.RUNNING)
        dep = await self.d.strategies.get_deployment(dep_id)
        assert dep is not None
        try:
            run = await self._boot(dep)
        except Exception:
            await self.d.strategies.set_status(dep_id, DeploymentStatus.STOPPED)
            raise
        await self.publish(force=True)
        return deployment_payload(run, self)

    async def pause(self, dep_id: str) -> dict[str, Any]:
        r = self._get(dep_id)
        await r.rt.pause()
        await self._set_status(r, DeploymentStatus.PAUSED)
        return deployment_payload(r, self)

    async def resume(self, dep_id: str) -> dict[str, Any]:
        r = self._get(dep_id)
        if r.rt.state.phase is Phase.HALTED:
            raise EngineError("halted: reset the kill and un-halt it first")
        await r.rt.resume()
        await self._set_status(r, DeploymentStatus.RUNNING)
        return deployment_payload(r, self)

    async def stop(self, dep_id: str) -> dict[str, Any]:
        """Stop: square off anything open (KILL orders), then the deployment is done."""
        r = self._get(dep_id)
        t = r.rt.state.trade
        if t is not None and t.open_legs:
            await r.rt.halt("stopped by user: squaring off")
        await self._set_status(r, DeploymentStatus.STOPPED)
        if not (t and t.open_legs):
            self.running.pop(dep_id, None)
        await self.publish(force=True)
        return {"id": dep_id, "status": DeploymentStatus.STOPPED.value}

    async def unhalt(self, dep_id: str) -> dict[str, Any]:
        r = self._get(dep_id)
        if self.kill.blocks(dep_id):
            raise EngineError("the kill switch is still active: reset it first")
        try:
            await r.rt.unhalt()
        except RuntimeError as e:
            raise EngineError(str(e)) from e
        await self._set_status(r, DeploymentStatus.RUNNING)
        return deployment_payload(r, self)

    async def kill_now(self, reason: str, scope: str = ACCOUNT) -> dict[str, Any]:
        res = await self.switch.trigger(reason, scope=scope, source=KillSource.MANUAL)
        await self._after_kill(res)
        if not res.activated:
            raise EngineError(f"kill already active for {scope}")
        return kill_payload(res)

    async def kill_reset(self, scope: str = ACCOUNT, reason: str = "manual reset") -> bool:
        done = await self.switch.reset(scope=scope, reason=reason)
        await self.publish(force=True)
        return done

    async def _after_kill(self, res: KillResult) -> None:
        if not res.activated:
            return
        for dep_id in res.halted:
            if dep_id in self.running:
                await self._set_status(self.running[dep_id], DeploymentStatus.HALTED)
        for dep_id in res.paused:
            if dep_id in self.running:
                await self._set_status(self.running[dep_id], DeploymentStatus.PAUSED)
        await self.d.sink.event("kill", kill_payload(res) | {"reason": self.kill.reason})
        await self.publish(force=True)

    async def _set_status(self, r: _Running, status: DeploymentStatus) -> None:
        await self.d.strategies.set_status(r.dep.id, status)
        r.dep = replace(r.dep, status=status)
        await self.d.sink.event("deployment_state", deployment_payload(r, self))

    async def _sync_status(self, r: _Running) -> None:
        """The runtime can halt itself (exit ladder); a stopped one leaves once flat."""
        ph = r.rt.state.phase
        if ph is Phase.HALTED and r.dep.status in (
            DeploymentStatus.RUNNING, DeploymentStatus.PAUSED
        ):  # fmt: skip
            await self._set_status(r, DeploymentStatus.HALTED)
        t = r.rt.state.trade
        if r.dep.status is DeploymentStatus.STOPPED and not (t and t.open_legs):
            self.running.pop(r.dep.id, None)

    def _is_paused(self, dep_id: str) -> bool:
        r = self.running.get(dep_id)
        return r is not None and r.dep.status is DeploymentStatus.PAUSED

    def _overrides(self, dep_id: str) -> dict[str, Any] | None:
        r = self.running.get(dep_id)
        if r is None:
            return None
        o = dict(r.dep.risk_overrides)
        if r.dep.capital is not None:
            o["capital"] = r.dep.capital
        return o

    async def _alert(self, level: str, message: str) -> None:
        log.warning("engine.alert", level=level, message=message)
        await self.d.sink.event(
            "alert", {"level": level, "message": message, "at": self.clock.now().isoformat()}
        )

    # ================================================================ state out

    def state(self) -> dict[str, Any]:
        snap = self.ledger.snapshot(self.quotes)
        return {
            "at": self.clock.now().isoformat(),
            "day": str(self.day),
            "mode": Mode.PAPER.value,
            "kill": {
                "active": self.kill.active,
                "reason": self.kill.reason,
                "since": self.kill.since.isoformat() if self.kill.since else None,
                "scopes": sorted(self.kill.scopes()),
            },
            "pnl": {
                "account": pnl_payload(snap.account),
                "by_deployment": {k: pnl_payload(v) for k, v in snap.by_deployment.items()},
                "unpriced": list(snap.unpriced),
            },
            "funds": {
                "paper_balance": str(self.funds.balance),
                "blocked": str(self.funds.blocked),
            },
            "deployments": [deployment_payload(r, self) for r in self.running.values()],
            "positions": [
                {
                    "deployment_id": p.deployment_id,
                    "security_id": p.contract.security_id,
                    "symbol": p.contract.trading_symbol,
                    "exchange": p.contract.exchange.value,
                    "net_qty": p.net_qty,
                    "avg": str(p.avg),
                    "ltp": str(p.ltp) if p.ltp is not None else None,
                    "realised": str(p.realised),
                    "unrealised": str(p.unrealised),
                    "charges": str(p.charges),
                }
                for p in self.ledger.rows(self.quotes)
            ],
            "limits": self.limits.model_dump(mode="json"),
        }

    async def publish(self, *, force: bool = False) -> None:
        now = self.clock.now()
        if not force and self._last_snapshot and now - self._last_snapshot < timedelta(seconds=1):
            return
        self._last_snapshot = now
        await self.d.sink.snapshot(self.state())


def pnl_payload(p: Any) -> dict[str, Any]:
    return {
        "realised": str(p.realised),
        "unrealised": str(p.unrealised),
        "charges": str(p.charges),
        "net": str(p.net),
        "open_positions": p.open_positions,
    }


def order_payload(o: ManagedOrder) -> dict[str, Any]:
    i = o.intent
    return {
        "internal_id": o.internal_id,
        "broker_order_id": o.broker_order_id,
        "deployment_id": i.deployment_id,
        "leg_id": i.leg_id,
        "symbol": i.contract.trading_symbol,
        "security_id": i.contract.security_id,
        "side": i.side.value,
        "qty": i.qty,
        "filled_qty": o.filled_qty,
        "avg_price": str(o.avg_price) if o.avg_price is not None else None,
        "order_type": i.order_type.value,
        "limit_price": str(o.limit_price) if o.limit_price is not None else None,
        "status": o.status.value,
        "purpose": i.purpose.value,
        "mode": i.mode.value,
        "reason": o.reason,
    }


def deployment_payload(r: _Running, eng: TradingEngine) -> dict[str, Any]:
    st: RuntimeState = r.rt.state
    t = st.trade
    pnl = eng.ledger.snapshot(eng.quotes).by_deployment.get(r.dep.id)
    return {
        "id": r.dep.id,
        "strategy_id": r.dep.strategy_id,
        "version": r.dep.strategy_version,
        "name": r.name,
        "mode": r.dep.mode.value,
        "status": r.dep.status.value,
        "phase": st.phase.value,
        "halt_reason": st.halt_reason,
        "trades_today": st.trades_today,
        "day_realised": str(st.day_realised),
        "mtm": str(pnl.net) if pnl else "0",
        "kill": eng.kill.blocks(r.dep.id),
        "legs": [
            {
                "leg_id": lg.leg_id,
                "symbol": lg.trading_symbol,
                "side": lg.side,
                "qty": lg.qty,
                "entry_price": str(lg.entry_price) if lg.entry_price is not None else None,
                "ltp": _ltp(eng, lg.feed_segment, lg.security_id),
                "stop": str(lg.stop_px) if lg.stop_px is not None else None,
                "target": str(lg.target_px) if lg.target_px is not None else None,
                "open": lg.is_open,
            }
            for lg in (t.legs if t else [])
        ],
    }


def _ltp(eng: TradingEngine, seg: str, sid: str) -> str | None:
    c = eng.contracts.get(sid)
    if c is None:
        return None
    q = eng.quotes.quote(c.ref)
    return str(q.ltp) if q is not None else None


def kill_payload(res: KillResult) -> dict[str, Any]:
    return {
        "scope": res.scope,
        "activated": res.activated,
        "policy": res.policy.value if res.policy else None,
        "cancelled": res.cancelled,
        "halted": res.halted,
        "paused": res.paused,
        "orphan_orders": res.orphan_orders,
        "errors": res.errors,
    }
