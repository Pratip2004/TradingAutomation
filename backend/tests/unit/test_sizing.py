"""Phase 4 step 4: position sizing (fixed_lots / risk_pct / capital_pct) and its compile checks."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

import tests.unit.test_runtime as rt
from app.risk.limits import RiskLimits
from app.risk.sizing import SizingInputs, size_lots
from app.strategy.schema import StrategySpec, validate_spec

D = Decimal


def straddle(**patch: Any) -> StrategySpec:
    return rt._spec("nifty_920_short_straddle", **patch)


def inputs(**over: Any) -> SizingInputs:
    base: dict[str, Any] = {
        "capital": D(200000),
        "risk_per_lot": D(1000),
        "margin_per_lot": D(50000),
        "max_leg_lots": 1,
        "max_lots_per_order": 10,
        "risk_pct_ceiling": D(1),
    }
    return SizingInputs(**(base | over))


def test_fixed_lots() -> None:
    assert size_lots(straddle(lots=3), inputs()).lots == 3


def test_risk_pct_uses_the_account_ceiling() -> None:
    s = straddle(sizing={"mode": "risk_pct", "risk_pct": 2})
    # min(2%, 1% ceiling) × ₹2L = ₹2,000 ÷ ₹1,000 per lot = 2
    assert size_lots(s, inputs()).lots == 2
    assert size_lots(s, inputs(risk_pct_ceiling=D(5))).lots == 4
    r = size_lots(s, inputs(risk_per_lot=D(2500)))
    assert r.lots == 0 and "0 lots" in (r.reason or "")
    assert not size_lots(s, inputs(risk_per_lot=None)).ok


def test_capital_pct_and_lot_cap() -> None:
    s = straddle(sizing={"mode": "capital_pct", "capital_pct": 100})
    assert size_lots(s, inputs()).lots == 4  # ₹2L ÷ ₹50k
    r = size_lots(s, inputs(max_lots_per_order=3))
    assert r.lots == 3 and "capped" in (r.reason or "")
    assert size_lots(s, inputs(max_lots_per_order=3, max_leg_lots=2)).lots == 1
    assert not size_lots(s, inputs(max_lots_per_order=1, max_leg_lots=2)).ok
    assert not size_lots(s, inputs(margin_per_lot=None)).ok


@pytest.mark.parametrize(
    ("exits", "needle"),
    [
        ({"combined": {"stop": {"unit": "rupees", "value": 3000}}}, "₹ combined stop"),
        ({"per_leg": {"stop": {"unit": "rupees", "value": 500}}}, "doesn't scale"),
        ({}, "needs a stop"),
    ],
)
def test_risk_pct_needs_a_scalable_stop(exits: dict[str, Any], needle: str) -> None:
    errors, _ = validate_spec(straddle(sizing={"mode": "risk_pct", "risk_pct": 1}, exits=exits))
    assert any(needle in e for e in errors), errors


def test_risk_pct_with_pct_stop_is_valid() -> None:
    s = straddle(sizing={"mode": "risk_pct", "risk_pct": 1},
                 exits={"per_leg": {"stop": {"unit": "pct", "value": 30}}})  # fmt: skip
    assert validate_spec(s)[0] == []


def _sized_env(spec: StrategySpec, **limits: Any) -> rt.Env:
    env = rt.Env(spec, rt.spot_path(rt.flat))
    env.risk.limits = RiskLimits.model_validate(limits)
    return env


async def test_runtime_trades_the_sized_lots() -> None:
    # per-leg 30% stops on a ~₹97 + ~₹86 straddle, 65 per lot: ≈ ₹3,570 at risk per strategy lot
    spec = straddle(
        sizing={"mode": "risk_pct", "risk_pct": 5},
        exits={"per_leg": {"stop": {"unit": "pct", "value": 30}}},
    )
    env = _sized_env(spec, per_trade_risk_pct=5, deployment_capital=200000, max_lots_per_order=10)
    await env.run()
    (t,) = env.trades
    # ₹10,000 ÷ ≈₹3,570 → 2 strategy lots → 130 per leg
    assert t.lots == 2 and {lg.qty for lg in t.legs} == {130}
    entries = [o for o in env.store.orders.values() if o.intent.purpose.value == "ENTRY"]
    assert {o.intent.qty for o in entries} == {130}


async def test_runtime_skips_entry_when_sizing_gives_zero() -> None:
    spec = straddle(
        sizing={"mode": "risk_pct", "risk_pct": 1},
        exits={"per_leg": {"stop": {"unit": "pct", "value": 30}}},
    )
    env = _sized_env(spec, per_trade_risk_pct=1, deployment_capital=100000)  # ₹1,000 < ₹3,570
    await env.run()
    assert env.trades == [] and not env.store.orders
