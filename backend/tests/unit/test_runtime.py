"""StrategyRuntime end-to-end through OMS → RiskManager → PaperBroker, on a synthetic market
replayed minute by minute (ReplayHarness)."""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pandas as pd
import pytest

from app.broker.indstocks.ratelimit import TokenBucket
from app.broker.paper.adapter import PaperBroker
from app.core.calendar import MarketCalendar
from app.core.clock import IST, FixedClock
from app.core.enums import Exchange, FeedSegment, Mode, OrderStatus, Side
from app.instruments.contracts import Contract, ContractKind, ContractUniverse
from app.instruments.ids import ScripRef
from app.marketdata.quotebook import QuoteBook
from app.oms.manager import OrderManager
from app.oms.store import InMemoryOrderStore
from app.risk.manager import KillState, RiskManager
from app.strategy.compiler import compile_spec
from app.strategy.replay import ReplayHarness
from app.strategy.runtime import InMemoryRuntimeStateStore, RuntimeDeps, StrategyRuntime
from app.strategy.schema import StrategySpec
from app.strategy.state import Phase
from app.strategy.templates import template_spec

D = Decimal
DAY = date(2026, 12, 21)  # Monday; weekly expiry Tue 22nd
EXPIRY, FUT_EXPIRY = date(2026, 12, 22), date(2026, 12, 29)
SPOT = ScripRef(FeedSegment.NIDX, "40000001")
OPEN = datetime.combine(DAY, time(9, 15), tzinfo=IST)


# ---------- synthetic market ----------


def _contracts() -> list[Contract]:
    out, sid = [], 100000
    for k in range(22000, 26001, 50):
        for kind in (ContractKind.CE, ContractKind.PE):
            sid += 1
            out.append(Contract(str(sid), Exchange.NSE, FeedSegment.NFO, f"NIFTY-{k}-{kind}", "NIFTY",
                                kind, EXPIRY, D(k), 65, D("0.05"), 1755))  # fmt: skip
    out.append(Contract("59000", Exchange.NSE, FeedSegment.NFO, "NIFTY-Dec2026-FUT", "NIFTY",
                        ContractKind.FUT, FUT_EXPIRY, None, 65, D("0.10"), 1755))  # fmt: skip
    return out


CONTRACTS = _contracts()
BY_ID = {c.security_id: c for c in CONTRACTS}
UNIVERSE = ContractUniverse("NIFTY", Exchange.NSE, CONTRACTS)


def option_px(c: Contract, spot: float) -> float:
    assert c.strike is not None
    k = float(c.strike)
    intrinsic = max(spot - k, 0) if c.kind is ContractKind.CE else max(k - spot, 0)
    return round((intrinsic + 90 * math.exp(-abs(spot - k) / 250)) * 20) / 20


def price_of(c: Contract, spot: float) -> float:
    return (
        round((spot + 50) * 10) / 10
        if c.kind is ContractKind.FUT
        else max(option_px(c, spot), 0.05)
    )


def spot_path(fn: Callable[[int], float]) -> pd.DataFrame:
    rows = []
    for i in range(375):
        o, cl = fn(i), fn(i + 1)
        rows.append({"datetime": OPEN + timedelta(minutes=i), "open": o, "high": max(o, cl) + 2,
                     "low": min(o, cl) - 2, "close": cl, "volume": 0.0})  # fmt: skip
    return pd.DataFrame(rows)


class World:
    def __init__(self, spot: pd.DataFrame) -> None:
        self.spot = spot

    async def __call__(self, ref: ScripRef, day: date) -> pd.DataFrame:
        if ref == SPOT:
            return self.spot
        c = BY_ID[ref.security_id]
        df = self.spot.copy()
        for col in ("open", "close"):
            df[col] = [price_of(c, s) for s in self.spot[col]]
        a = [price_of(c, s) for s in self.spot["high"]]
        b = [price_of(c, s) for s in self.spot["low"]]
        df["high"] = [
            max(x, y, o, cl) for x, y, o, cl in zip(a, b, df["open"], df["close"], strict=True)
        ]
        df["low"] = [
            min(x, y, o, cl) for x, y, o, cl in zip(a, b, df["open"], df["close"], strict=True)
        ]
        return df


def _bucket() -> TokenBucket:
    async def nosleep(_s: float) -> None:
        return None

    return TokenBucket(8, monotonic=lambda: 0.0, sleep=nosleep)


class Env:
    def __init__(
        self, spec: StrategySpec, spot: pd.DataFrame, history: pd.DataFrame | None = None
    ) -> None:
        self.clock = FixedClock(OPEN)
        self.cal = MarketCalendar()
        self.quotes = QuoteBook()
        self.kill = KillState()
        self.broker = PaperBroker(self.quotes, lambda s, i: BY_ID.get(i), self.clock, self.cal)
        self.risk = RiskManager(
            clock=self.clock, calendar=self.cal, kill=self.kill, hard_max_lots_per_order=10
        )
        self.store = InMemoryOrderStore()
        self.oms = OrderManager(
            self.broker, self.store, self.risk, clock=self.clock, ops_bucket=_bucket()
        )
        self.states = InMemoryRuntimeStateStore()
        self.world = World(spot)
        self.harness: ReplayHarness

        async def universe() -> ContractUniverse:
            return UNIVERSE

        async def subscribe(refs: list[ScripRef]) -> None:
            await self.harness.subscribe(refs)

        deps = RuntimeDeps(
            self.oms, self.quotes, self.clock, self.cal, self.states, universe, subscribe
        )
        self.rt = StrategyRuntime("dep_test0001", compile_spec(spec), deps, mode=Mode.PAPER,
                                  signal_ref=SPOT, history=history)  # fmt: skip
        self.harness = ReplayHarness(self.rt, self.broker, self.quotes, self.clock, self.world)

    async def run(self) -> None:
        await self.harness.run_day(DAY)

    @property
    def trades(self) -> list[Any]:
        return self.rt.state.closed_trades


def _spec(base: str, **patch: Any) -> StrategySpec:
    d = template_spec(base).model_dump(mode="json")
    for path, v in patch.items():
        cur = d
        keys = path.split("__")
        for k in keys[:-1]:
            cur = (
                cur.setdefault(k, {})
                if cur.get(k) is not None
                else cur.__setitem__(k, {}) or cur[k]
            )
        cur[keys[-1]] = v
    return StrategySpec.model_validate(d)


def flat(i: int) -> float:
    return 24010 + 3 * math.sin(i / 7)


# ---------- straddle ----------


async def test_short_straddle_square_off() -> None:
    env = Env(
        _spec("nifty_920_short_straddle", exits__per_leg=None, exits__combined__target=None),
        spot_path(flat),
    )
    await env.run()
    (t,) = env.trades
    assert t.exit_reason == "time" and t.entry_at.astimezone(IST).time() == time(9, 20)
    assert t.exit_at.astimezone(IST).time() == time(15, 10)
    assert {(lg.instrument, lg.strike, lg.side, lg.qty) for lg in t.legs} == {
        ("CE", D(24000), -1, 65), ("PE", D(24000), -1, 65)}  # fmt: skip
    assert t.premium < 0 and t.entry_cost > 0 and t.exit_cost > 0
    assert t.net == t.gross - t.entry_cost - t.exit_cost
    assert env.rt.state.phase is Phase.DONE
    assert all(o.status is OrderStatus.FILLED for o in env.store.orders.values())
    assert [p.net_qty for p in await env.broker.positions()] == [0, 0]
    sells = [o for o in env.store.orders.values() if o.intent.side is Side.SELL]
    assert len(sells) == 2 and all(o.remarks.startswith("IA:") for o in sells)


async def test_combined_stop_then_reentry_after_stop() -> None:
    def rally(i: int) -> float:  # flat, then a strong rally from 10:30: the short straddle bleeds
        return 24010 + (0 if i < 75 else (i - 75) * 2.0)

    spec = _spec("nifty_920_short_straddle", exits__per_leg=None, exits__combined__target=None,
                 exits__combined__stop={"unit": "rupees", "value": 3000},
                 schedule__reentry_after_stop=1, schedule__max_trades_per_day=3)  # fmt: skip
    env = Env(spec, spot_path(rally))
    await env.run()
    assert [t.exit_reason for t in env.trades][:2] == ["stop", "stop"]
    first, second = env.trades[0], env.trades[1]
    assert second.entry_at - first.exit_at <= timedelta(minutes=2)  # re-entered a minute later
    assert first.legs[0].strike != second.legs[0].strike  # new ATM
    assert env.rt.state.reentries_left == 0
    assert len(env.trades) == 2


async def test_per_leg_stop_keep_others() -> None:
    def rally(i: int) -> float:
        return 24010 + (0 if i < 60 else min((i - 60) * 1.5, 150))

    env = Env(template_spec("nifty_920_short_straddle").model_copy(
        update={"exits": template_spec("nifty_920_short_straddle").exits.model_copy(
            update={"combined": template_spec("nifty_920_short_straddle").exits.combined.model_copy(
                update={"target": None})})}), spot_path(rally))  # fmt: skip
    await env.run()
    (t,) = env.trades
    reasons = {lg.instrument: lg.exit_reason for lg in t.legs}
    assert reasons["CE"] == "leg_stop"  # CE +25% → stopped
    assert reasons["PE"] == "time"  # PE kept until square-off
    ce = next(lg for lg in t.legs if lg.instrument == "CE")
    assert ce.exit_price >= ce.stop_px  # type: ignore[operator]


async def test_leg_reentry_same_strike() -> None:
    def wave(i: int) -> float:  # up (CE stop), back down, flat
        return 24010 + (0 if i < 30 else 120 if i < 60 else 0)

    d = template_spec("nifty_920_short_straddle").model_dump(mode="json")
    d["exits"]["combined"]["target"] = None
    d["position"]["legs"][0]["reentry"] = {"mode": "same_strike", "max": 1}
    env = Env(StrategySpec.model_validate(d), spot_path(wave))
    await env.run()
    (t,) = env.trades
    ce_legs = [lg for lg in t.legs if lg.leg_id == "CE"]
    assert len(ce_legs) == 2 and ce_legs[0].exit_reason == "leg_stop"
    assert ce_legs[1].security_id == ce_legs[0].security_id and ce_legs[1].entry_price is not None


# ---------- EMA crossover futures (signals, close-mode checks, opposite signal) ----------


def vee(i: int) -> float:  # down until 11:15, then up: a bullish EMA cross, later flat
    return 24300 - 2.5 * i if i < 120 else 24000 + 2.5 * (i - 120) if i < 240 else 24337.5


def _history(fn: Callable[[int], float]) -> pd.DataFrame:
    prev = spot_path(fn)
    prev["datetime"] = prev["datetime"] - timedelta(days=3)  # previous Friday: warm-up
    return prev


async def test_ema_cross_futures_enters_on_signal_and_exits() -> None:
    env = Env(
        template_spec("nifty_ema_cross_futures"),
        spot_path(vee),
        history=_history(lambda i: 24300.0),
    )
    await env.run()
    assert env.trades, "expected at least one trade"
    t = env.trades[0]
    (leg,) = t.legs
    assert leg.instrument == "FUT" and leg.expiry == FUT_EXPIRY
    assert t.direction in ("bullish", "bearish")
    if t.direction == "bullish":
        assert leg.side == 1
    assert t.entry_at.astimezone(IST).minute % 5 == 0  # entered at a 5-minute candle close
    assert t.exit_reason in ("opposite_signal", "underlying_stop", "time")
    assert t.entry_at.astimezone(IST).time() <= time(14, 30)


async def test_bullish_trade_on_reversal() -> None:
    env = Env(
        template_spec("nifty_ema_cross_futures"),
        spot_path(vee),
        history=_history(lambda i: 24300.0),
    )
    await env.run()
    bull = [t for t in env.trades if t.direction == "bullish"]
    assert bull, [(t.direction, t.entry_at, t.exit_reason) for t in env.trades]
    b = bull[0]
    assert time(11, 15) < b.entry_at.astimezone(IST).time() < time(12, 30)
    assert b.legs[0].side == 1 and b.gross > 0


# ---------- control ----------


async def test_halt_flattens_and_blocks_entries() -> None:
    spec = _spec("nifty_920_short_straddle", exits__per_leg=None, exits__combined__target=None)
    env = Env(spec, spot_path(flat))

    async def kill_at_11(now: datetime) -> None:
        if now.time() == time(11, 0):
            env.kill.trigger("test", now)
            await env.rt.halt("test kill")

    env.harness.after_minute = kill_at_11
    await env.run()
    (t,) = env.trades
    assert t.exit_reason == "kill" and t.exit_at.astimezone(IST).time() <= time(11, 1)
    assert env.rt.state.phase is Phase.HALTED


async def test_pause_blocks_new_entries_but_manages_position() -> None:
    spec = _spec("nifty_920_short_straddle", exits__per_leg=None, exits__combined__target=None)
    env = Env(spec, spot_path(flat))

    async def pause_early(now: datetime) -> None:
        if now.time() == time(9, 17):
            await env.rt.pause()

    env.harness.after_minute = pause_early
    await env.run()
    assert env.trades == [] and env.rt.state.phase is Phase.PAUSED

    env2 = Env(spec, spot_path(flat))

    async def pause_in_trade(now: datetime) -> None:
        if now.time() == time(10, 0):
            await env2.rt.pause()

    env2.harness.after_minute = pause_in_trade
    await env2.run()
    (t,) = env2.trades
    assert t.exit_reason == "time"  # still squared off while paused


async def test_state_is_persisted_on_transitions() -> None:
    env = Env(_spec("nifty_920_short_straddle", exits__per_leg=None), spot_path(flat))
    await env.run()
    saved = await env.states.load("dep_test0001")
    assert saved is not None and saved.phase is env.rt.state.phase
    assert saved.closed_trades[0].net == env.trades[0].net


@pytest.mark.parametrize("weekday", [[1, 2]])
async def test_weekday_filter(weekday: list[int]) -> None:
    env = Env(_spec("nifty_920_short_straddle", schedule__weekdays=weekday), spot_path(flat))
    await env.run()
    assert env.trades == [] and env.rt.state.phase is Phase.DONE


def zigzag(i: int) -> float:  # down, up, down: EMA crosses both ways
    return (
        24300 - 2.5 * i
        if i < 120
        else 24000 + 2.5 * (i - 120)
        if i < 240
        else 24300 - 2.5 * (i - 240)
    )


async def test_opposite_signal_exit_reverses_on_the_same_candle() -> None:
    """Engine parity (close mode: free_at = exit_at): the signal that closes a trade as
    `opposite_signal` also opens the next one at that candle."""
    env = Env(template_spec("nifty_ema_cross_futures"), spot_path(zigzag),
              history=_history(lambda i: 24300.0))  # fmt: skip
    await env.run()
    pairs = list(zip(env.trades, env.trades[1:], strict=False))
    reversals = [(a, b) for a, b in pairs if a.exit_reason == "opposite_signal"]
    assert reversals, [(t.direction, t.entry_at, t.exit_reason) for t in env.trades]
    for a, b in reversals:
        assert b.entry_at == a.exit_at and b.direction != a.direction
