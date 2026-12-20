"""Phase 4 step 3: the kill-switch service (policies, triggers, persistence) and the exit ladder."""

from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
from typing import Any

import tests.unit.test_risk_rules as rr
import tests.unit.test_runtime as rt
from app.core.clock import IST
from app.core.enums import OrderStatus, Side
from app.oms.models import ManagedOrder, OrderIntent, OrderPurpose
from app.portfolio.pnl import PnLLedger
from app.risk.kill import ACCOUNT, InMemoryKillStore, KillSource
from app.risk.killswitch import KillSwitch
from app.risk.limits import KillPolicy, RiskLimits
from app.risk.manager import RiskDecision
from app.strategy.state import Phase

D = Decimal


def straddle_env() -> rt.Env:
    spec = rt._spec("nifty_920_short_straddle", exits__per_leg=None, exits__combined__target=None)
    return rt.Env(spec, rt.spot_path(rt.flat))


def switch_for(env: rt.Env, policy: KillPolicy = KillPolicy.SQUARE_OFF_ALL) -> KillSwitch:
    ledger = PnLLedger(rt.DAY)
    env.oms.subscribe(ledger.on_order)
    return KillSwitch(
        state=env.kill,
        store=InMemoryKillStore(),
        oms=env.oms,
        ledger=lambda: ledger,
        runtimes=lambda: {env.rt.id: env.rt},
        limits=lambda: RiskLimits(kill_policy=policy),
        clock=env.clock,
        mode=rt.Mode.PAPER,
    )


def at(hh: int, mm: int, fn: Any) -> Any:
    async def hook(now: datetime) -> None:
        if now.astimezone(IST).time() == time(hh, mm):
            await fn()

    return hook


# ---------- policies ----------


async def test_manual_kill_squares_off_and_persists() -> None:
    env = straddle_env()
    ks = switch_for(env)
    results = []

    async def kill() -> None:
        results.append(await ks.trigger("panic button"))
        results.append(await ks.trigger("again"))  # already active: no-op

    env.harness.after_minute = at(11, 0, kill)
    await env.run()
    first, second = results
    assert first.activated and first.halted == [env.rt.id] and not first.errors
    assert not second.activated
    (t,) = env.trades
    assert t.exit_reason == "kill" and env.rt.state.phase is Phase.HALTED
    assert [p.net_qty for p in await env.broker.positions()] == [0, 0]
    store = ks.store
    assert isinstance(store, InMemoryKillStore)
    (ev,) = store.log
    assert ev.scope == ACCOUNT and ev.source is KillSource.MANUAL and ev.active
    # reset lifts the kill but the runtime stays halted until un-halted by hand
    assert await ks.reset(reason="reviewed")
    assert not env.kill.active and env.rt.state.phase is Phase.HALTED
    await env.rt.unhalt()
    assert env.rt.state.phase is not Phase.HALTED


async def test_cancel_open_orders_policy_pauses_and_keeps_managing() -> None:
    env = straddle_env()
    ks = switch_for(env, KillPolicy.CANCEL_OPEN_ORDERS)
    env.harness.after_minute = at(11, 0, lambda: ks.trigger("stop entries"))
    await env.run()
    (t,) = env.trades
    assert t.exit_reason == "time"  # left open (paused, not halted), squared off at the cutoff
    assert env.rt.state.resume_phase is Phase.IN_POSITION and env.kill.active


async def test_deployment_scope_kill_leaves_others() -> None:
    env = straddle_env()
    ks = switch_for(env, KillPolicy.FLATTEN_STRATEGY_ONLY)
    res = []

    async def kill_other() -> None:
        res.append(await ks.trigger("other one", scope="dep_other"))

    env.harness.after_minute = at(11, 0, kill_other)
    await env.run()
    assert res[0].activated and res[0].halted == []
    (t,) = env.trades
    assert t.exit_reason == "time"
    assert env.kill.blocks("dep_other") is not None and env.kill.blocks(env.rt.id) is None


# ---------- triggers (fake OMS) ----------


class FakeOms:
    def __init__(self, w: rr.World) -> None:
        self.risk = w.risk
        self.store = w.store
        self.submitted: list[OrderIntent] = []

    async def submit(self, intent: OrderIntent) -> ManagedOrder:
        self.submitted.append(intent)
        return ManagedOrder(f"io_k{len(self.submitted)}", intent, "IA:k", OrderStatus.SUBMITTED)

    async def cancel(self, internal_id: str) -> None:
        return None


def switch_world(w: rr.World, **limits: Any) -> tuple[KillSwitch, FakeOms]:
    oms = FakeOms(w)
    ks = KillSwitch(
        state=w.kill,
        store=InMemoryKillStore(),
        oms=oms,  # type: ignore[arg-type]
        ledger=lambda: w.ledger,
        runtimes=dict,
        limits=lambda: RiskLimits.model_validate(limits),
        clock=w.clock,
        mode=rt.Mode.PAPER,
    )
    return ks, oms


async def test_daily_loss_watch_kills_account_and_flattens_orphans() -> None:
    w = rr.World()
    ks, oms = switch_world(w)
    await w.fill(rr.LC, Side.BUY, 1, "40")
    await w.fill(rr.SC, Side.SELL, 1, "100")
    assert await ks.watch() == []
    w.quotes.update(rr.SC.ref, D("180"), rr.T0)  # −5,200 on the short
    (res,) = await ks.watch()
    assert res.scope == ACCOUNT and w.kill.active and "account daily loss" in (w.kill.reason or "")
    # no runtime owns dep_a: the switch flattens it itself — the short first, the hedge last
    assert [(i.contract.security_id, i.side, i.purpose) for i in oms.submitted] == [
        ("1", Side.BUY, OrderPurpose.KILL), ("2", Side.SELL, OrderPurpose.KILL)]  # fmt: skip
    assert await ks.watch() == []  # already killed


async def test_daily_loss_watch_deployment_scope() -> None:
    w = rr.World()
    ks, oms = switch_world(w)
    await w.fill(rr.SC, Side.SELL, 1, "100")
    await w.fill(rr.SP, Side.SELL, 1, "90", dep="dep_b")
    w.quotes.update(rr.SC.ref, D("150"), rr.T0)  # dep_a −3,250 > ₹3,000; account < ₹5,000
    (res,) = await ks.watch()
    assert res.scope == "dep_a" and not w.kill.active and w.kill.blocks("dep_a") is not None
    assert [i.deployment_id for i in oms.submitted] == ["dep_a"]
    assert await ks.watch() == []


def _order(status: OrderStatus, reason: str | None = None) -> ManagedOrder:
    return ManagedOrder("io_x", rr.intent(rr.SC), "IA:x", status, reason=reason)


async def test_consecutive_rejections_kill() -> None:
    w = rr.World()
    ks, _ = switch_world(w, max_consecutive_rejections=3)
    await ks.on_order(_order(OrderStatus.REJECTED, "RMS: margin"), None)
    await ks.on_order(_order(OrderStatus.REJECTED, "RMS: margin"), None)
    await ks.on_order(_order(OrderStatus.FILLED), None)  # resets the run
    await ks.on_order(_order(OrderStatus.REJECTED, "RMS: margin"), None)
    await ks.on_order(_order(OrderStatus.REJECTED, "risk: our own gate"), None)  # not counted
    await ks.on_order(_order(OrderStatus.REJECTED, "RMS: circuit"), None)
    assert not w.kill.active
    await ks.on_order(_order(OrderStatus.REJECTED, "RMS: circuit"), None)
    assert w.kill.active and "3 consecutive" in (w.kill.reason or "")
    assert isinstance(ks.store, InMemoryKillStore)
    assert ks.store.log[-1].source is KillSource.REJECTIONS


async def test_token_failure_kills_only_with_open_positions() -> None:
    w = rr.World()
    ks, _ = switch_world(w)
    assert await ks.on_token_failure("TOTP rejected twice") is None and not w.kill.active
    await w.fill(rr.SC, Side.SELL, 1, "100")
    res = await ks.on_token_failure("TOTP rejected twice")
    assert res is not None and res.activated and w.kill.active


# ---------- square-off ladder ----------


async def test_exit_ladder_retries_with_backoff_until_flat() -> None:
    env = straddle_env()
    blocked = {"on": False}
    real_check = env.risk.check

    async def check(i: OrderIntent, *, order_id: str | None = None) -> RiskDecision:
        if blocked["on"] and i.purpose.reduces_risk:
            return RiskDecision.reject("broker down (test)")
        return await real_check(i, order_id=order_id)

    env.risk.check = check  # type: ignore[method-assign]

    async def hook(now: datetime) -> None:
        t = now.astimezone(IST).time()
        if t == time(11, 0):
            blocked["on"] = True
            await env.rt.halt("kill")
        elif t == time(11, 10):
            blocked["on"] = False

    env.harness.after_minute = hook
    await env.run()
    (t,) = env.trades
    assert t.exit_reason == "kill" and t.exit_at.astimezone(IST).time() >= time(11, 10)
    assert [p.net_qty for p in await env.broker.positions()] == [0, 0]
    rejected = [
        o
        for o in env.store.orders.values()
        if o.intent.purpose.reduces_risk and o.status is OrderStatus.REJECTED
    ]
    # 10 minutes of ticks would be hundreds of attempts; the ladder backs off to one a minute
    assert 2 * 4 <= len(rejected) <= 2 * 20


# ---------- acceptance: a daily-loss breach in paper kills and flattens ----------


async def test_paper_daily_loss_breach_kills_and_flattens() -> None:
    def rally(i: int) -> float:  # a strong rally from 10:30: the short straddle bleeds
        return 24010 + (0 if i < 75 else (i - 75) * 3.0)

    spec = rt._spec(
        "nifty_920_short_straddle",
        exits__per_leg=None,
        exits__combined__stop=None,
        exits__combined__target=None,
    )
    env = rt.Env(spec, rt.spot_path(rally))
    ledger = PnLLedger(rt.DAY)
    env.oms.subscribe(ledger.on_order)
    env.risk.limits = RiskLimits()  # ₹3,000 per deployment, ₹5,000 account
    env.risk.ledger, env.risk.quotes = ledger, env.quotes
    ks = KillSwitch(
        state=env.kill,
        store=InMemoryKillStore(),
        oms=env.oms,
        ledger=lambda: ledger,
        runtimes=lambda: {env.rt.id: env.rt},
        limits=RiskLimits,
        clock=env.clock,
        mode=rt.Mode.PAPER,
    )

    async def watch(_now: datetime) -> None:
        await ks.watch()

    env.harness.after_minute = watch
    await env.run()
    (t,) = env.trades
    assert t.exit_reason == "kill" and env.rt.state.phase is Phase.HALTED
    assert env.kill.blocks(env.rt.id) is not None
    assert [p.net_qty for p in await env.broker.positions()] == [0, 0]
    # the loss stopped near the limit instead of running to the 15:10 square-off
    assert D(-4000) < t.net < D(-3000)
    assert t.exit_at.astimezone(IST).time() < time(15, 0)
