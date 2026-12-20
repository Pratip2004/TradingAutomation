"""Worker restart mid-day: the resumed run must match an uninterrupted one, and orders in flight at
the crash are settled safely (never an orphaned position)."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any

import pytest

import tests.unit.test_runtime as base
from app.core.clock import IST
from app.core.enums import OrderStatus
from app.oms.models import OrderPurpose
from app.oms.recovery import RESTART_REASON
from app.strategy.state import Phase
from app.strategy.templates import template_spec
from tests.unit.restart_env import RestartEnv, trade_summary


def at(hh: int, mm: int) -> datetime:
    return datetime.combine(base.DAY, time(hh, mm), tzinfo=IST)


async def _both(make: Any, crash_at: datetime) -> tuple[RestartEnv, RestartEnv]:
    straight = make()
    await straight.run()
    resumed = make()
    await resumed.run(until=crash_at)
    _notes, report = await resumed.restart(crash_at)
    assert report.clean, report.issues
    await resumed.run(resume_at=crash_at)
    return straight, resumed


async def _flat_book(env: RestartEnv) -> None:
    assert all(p.net_qty == 0 for p in await env.broker.positions())


def _straddle(**patch: Any) -> Any:
    return base._spec("nifty_920_short_straddle", **patch)


@pytest.mark.parametrize("crash", [at(9, 25), at(11, 0), at(15, 5)])
async def test_straddle_restart_in_position_matches(crash: datetime) -> None:
    spec = _straddle(exits__per_leg=None, exits__combined__target=None)
    straight, resumed = await _both(lambda: RestartEnv(spec, base.spot_path(base.flat)), crash)
    assert trade_summary(resumed.trades) == trade_summary(straight.trades)
    assert resumed.trades and resumed.trades[0].exit_reason == "time"
    assert resumed.rt.state.phase is straight.rt.state.phase is Phase.DONE
    await _flat_book(resumed)


async def test_restart_before_reentry_after_stop_matches() -> None:
    def rally(i: int) -> float:
        return 24010 + (0 if i < 75 else (i - 75) * 2.0)

    spec = _straddle(exits__per_leg=None, exits__combined__target=None,
                     exits__combined__stop={"unit": "rupees", "value": 3000},
                     schedule__reentry_after_stop=1, schedule__max_trades_per_day=3)  # fmt: skip
    straight, resumed = await _both(lambda: RestartEnv(spec, base.spot_path(rally)), at(10, 40))
    assert [t.exit_reason for t in straight.trades] == ["stop", "stop"]
    assert trade_summary(resumed.trades) == trade_summary(straight.trades)
    await _flat_book(resumed)


async def test_leg_reentry_restart_matches() -> None:
    def wave(i: int) -> float:
        return 24010 + (0 if i < 30 else 120 if i < 60 else 0)

    d = template_spec("nifty_920_short_straddle").model_dump(mode="json")
    d["exits"]["combined"]["target"] = None
    d["position"]["legs"][0]["reentry"] = {"mode": "same_strike", "max": 1}
    spec = base.StrategySpec.model_validate(d)
    straight, resumed = await _both(lambda: RestartEnv(spec, base.spot_path(wave)), at(10, 30))
    assert len([lg for lg in straight.trades[0].legs if lg.leg_id == "CE"]) == 2
    assert trade_summary(resumed.trades) == trade_summary(straight.trades)


@pytest.mark.parametrize("crash", [at(11, 0), at(12, 30)])
async def test_ema_futures_restart_matches(crash: datetime) -> None:
    def make() -> RestartEnv:
        return RestartEnv(template_spec("nifty_ema_cross_futures"), base.spot_path(base.vee),
                          history=base._history(lambda i: 24300.0))  # fmt: skip

    straight, resumed = await _both(make, crash)
    assert any(t.direction == "bullish" for t in straight.trades)
    assert trade_summary(resumed.trades) == trade_summary(straight.trades)
    await _flat_book(resumed)


class Crash(Exception):
    pass


async def test_crash_mid_entry_unwinds_the_filled_leg() -> None:
    """Dies after the CE leg filled, before PE was placed: the restart closes the CE short."""
    spec = _straddle(exits__per_leg=None, exits__combined__target=None)
    env = RestartEnv(spec, base.spot_path(base.flat))
    real_submit = env.oms.submit
    entries = 0

    async def dying_submit(intent: Any, **kw: Any) -> Any:
        nonlocal entries
        if intent.purpose is OrderPurpose.ENTRY:
            entries += 1
            if entries == 2:
                raise Crash
        return await real_submit(intent, **kw)

    env.oms.submit = dying_submit  # type: ignore[method-assign]
    with pytest.raises(Crash):
        await env.run()
    crash_at = env.clock.now().replace(second=0)
    saved = await env.states.load(env.dep)
    assert saved is not None and saved.phase is Phase.ENTERING
    assert saved.trade is not None and saved.trade.legs[0].entry_order is not None  # write-ahead
    _notes, report = await env.restart(crash_at)
    assert report.clean
    (t,) = env.trades  # the unwind (paper) filled during recover()
    assert t.exit_reason == "entry_failed" and t.exit_at == crash_at
    await env.run(resume_at=crash_at)
    assert len(env.trades) == 1
    ce, pe = t.legs
    assert ce.entry_price is not None and ce.exit_price is not None
    assert pe.entry_price is None and pe.entry_order is None
    assert env.rt.state.trades_today == 0 and env.rt.state.phase is Phase.DONE
    await _flat_book(env)


async def test_crash_with_order_written_but_not_sent() -> None:
    """The order row and the runtime state exist, but the broker never got it (paper: dropped)."""
    spec = _straddle(exits__per_leg=None, exits__combined__target=None)
    env = RestartEnv(spec, base.spot_path(base.flat))
    real_place = env.broker.place_order

    async def dying_place(req: Any) -> Any:
        raise Crash

    env.broker.place_order = dying_place  # type: ignore[method-assign]
    with pytest.raises(Crash):
        await env.run()
    env.broker.place_order = real_place  # type: ignore[method-assign]
    crash_at = env.clock.now().replace(second=0)
    _notes, _report = await env.restart(crash_at)
    (o,) = await env.store.list_orders()
    assert o.status is OrderStatus.CANCELLED and o.reason == RESTART_REASON
    assert env.rt.state.trade is None and env.rt.state.phase is Phase.WAITING_ENTRY
    await env.run(resume_at=crash_at)
    assert env.trades == []  # the 09:20 entry time has passed; nothing is retried blindly
    await _flat_book(env)


async def test_crash_mid_exit_reissues_the_exit() -> None:
    spec = _straddle(exits__per_leg=None, exits__combined__target=None)
    env = RestartEnv(spec, base.spot_path(base.flat))
    real_submit = env.oms.submit

    async def dying_submit(intent: Any, **kw: Any) -> Any:
        if intent.purpose is OrderPurpose.SQUARE_OFF and intent.leg_id == "PE":
            raise Crash
        return await real_submit(intent, **kw)

    env.oms.submit = dying_submit  # type: ignore[method-assign]
    with pytest.raises(Crash):
        await env.run()
    crash_at = env.clock.now().replace(second=0) + timedelta(minutes=1)
    saved = await env.states.load(env.dep)
    assert saved is not None and saved.phase is Phase.EXITING
    _notes, report = await env.restart(crash_at)
    assert report.clean
    await env.run(resume_at=crash_at)
    (t,) = env.trades
    assert t.exit_reason == "time" and all(lg.exit_price is not None for lg in t.legs)
    assert env.rt.state.phase is Phase.DONE
    await _flat_book(env)


async def test_restart_keeps_a_finished_day_done() -> None:
    spec = _straddle(exits__per_leg=None, exits__combined__target=None)
    env = RestartEnv(spec, base.spot_path(base.flat))
    await env.run(until=at(15, 15))
    assert env.rt.state.phase is Phase.DONE
    await env.restart(at(15, 15))
    assert env.rt.state.phase is Phase.DONE and len(env.trades) == 1
