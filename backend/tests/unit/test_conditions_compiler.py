from __future__ import annotations

import gzip
import json
from datetime import date, time
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from app.core.calendar import MarketCalendar
from app.core.clock import ist_combine
from app.core.enums import FeedSegment
from app.indicators.compute import resample
from app.strategy.compiler import CompileError, check_resolvable, compile_spec
from app.strategy.conditions import ConditionEvaluator
from app.strategy.schema import Group, Rule, StrategySpec
from app.strategy.templates import TEMPLATES, template_spec

G = json.loads(
    gzip.decompress(
        (Path(__file__).parents[1] / "fixtures/engine/conditions_golden.json.gz").read_bytes()
    )
)


def _m1() -> pd.DataFrame:
    raw = G["m1"]
    t0 = pd.Timestamp(raw["t0"])
    dt = t0 + pd.to_timedelta(raw["minute"], unit="min")
    return pd.DataFrame(
        {"datetime": dt, **{c: raw[c] for c in ("open", "high", "low", "close", "volume")}}
    )


M1 = _m1()
DTE = {date.fromisoformat(k): v for k, v in G["dte"].items()}
FRAMES = {tf: resample(M1, tf) for tf in ("5m", "10m", "15m", "30m", "60m")}


def _cond(c: dict[str, Any]) -> Group:
    return Group.model_validate(c if ("all" in c or "any" in c) else {"all": [c]})


@pytest.mark.parametrize("case", G["cases"], ids=[c["name"] for c in G["cases"]])
def test_condition_hits_match_engine(case: dict[str, Any]) -> None:
    ev = ConditionEvaluator(case["tf"], FRAMES, dte=DTE)
    s = ev.evaluate(_cond(case["cond"]))
    assert len(s) == case["n_base"]
    assert [t.isoformat() for t in ev.hits(_cond(case["cond"]))] == case["hits"]
    assert case["hits"], "golden case should exercise at least one hit"


def test_rolling_window_latest_equals_full_history() -> None:
    """Live: evaluate on a bounded window ending at each bar; must equal the full-history value."""
    cond = _cond(G["cases"][0]["cond"])  # EMA 9/21 cross on 5m
    full = ConditionEvaluator("5m", FRAMES).evaluate(cond)
    b = FRAMES["5m"]
    window = 5 * 21 + 10
    mismatches = 0
    for i in range(window, len(b)):
        ev = ConditionEvaluator("5m", {"5m": b.iloc[i - window : i + 1]})
        mismatches += ev.latest(cond) != bool(full.iloc[i])
    assert mismatches == 0


def test_operand_latest_and_missing_tf() -> None:
    ev = ConditionEvaluator("5m", {"5m": FRAMES["5m"]})
    r = Rule.model_validate(
        {"left": {"ind": "price"}, "op": ">", "right": {"ind": "ema", "tf": "15m"}}
    )
    with pytest.raises(ValueError, match="no bars for timeframe 15m"):
        ev.evaluate(r)
    assert ev.operand_latest(r.left) == FRAMES["5m"]["close"].iloc[-1]


# ---------- compiler ----------


@pytest.mark.parametrize("tid", list(TEMPLATES))
def test_templates_compile(tid: str) -> None:
    c = compile_spec(template_spec(tid))
    assert c.base_tf in c.warmup_bars
    if c.is_signal_entry:
        assert c.conditions


def test_ema_cross_warmup() -> None:
    c = compile_spec(template_spec("nifty_ema_cross_futures"))
    assert set(c.conditions) >= {"bullish", "bearish"}
    assert c.warmup_bars["5m"] == 5 * 21 + 10  # EMA21 settles in 5×21 bars, plus pad
    assert c.daily_bars == 0  # points-based underlying stop needs no daily ATR
    spec = template_spec("nifty_ema_cross_futures").model_copy(deep=True)
    assert spec.exits.underlying_stop is not None
    spec.exits.underlying_stop.atr_mult = 1.5
    assert compile_spec(spec).daily_bars == 5 * 14 + 1 + 10


def test_goldm_mcx_anchor_and_dst_warning() -> None:
    c = compile_spec(template_spec("goldm_supertrend"))
    assert c.session_open == time(9, 0)
    spec = template_spec("goldm_supertrend").model_copy(deep=True)
    spec.exits.square_off = "23:30"
    c2 = compile_spec(spec)
    assert any("US DST" in w for w in c2.warnings)
    spec.exits.square_off = "23:50"
    with pytest.raises(CompileError, match="23:45"):
        compile_spec(spec)


def test_nse_square_off_after_cutoff_rejected() -> None:
    spec = template_spec("nifty_920_short_straddle").model_copy(deep=True)
    spec.exits.square_off = "15:25"
    with pytest.raises(CompileError) as ei:
        compile_spec(spec)
    assert any("15:20" in e for e in ei.value.errors)


def test_runtime_unsupported_rejected() -> None:
    spec = StrategySpec.model_validate(
        {
            "holding": {"mode": "swing"},
            "position": {"legs": [{"id": "A", "action": "buy", "instrument": "CE"}]},
        }
    )
    with pytest.raises(CompileError, match="swing"):
        compile_spec(spec)


def test_daily_operands_and_prev_day_need_daily_bars() -> None:
    spec = StrategySpec.model_validate(
        {
            "timeframe": "5m",
            "schedule": {
                "entry": {
                    "type": "signal",
                    "signal": {
                        "all": [
                            {"left": {"ind": "price"}, "op": ">",
                             "right": {"ind": "ema", "params": {"period": 20}, "tf": "1d"}},
                            {"left": {"ind": "price"}, "op": ">",
                             "right": {"ind": "prev_day", "field": "high"}},
                            {"left": {"ind": "rsi", "tf": "15m", "shift": 2}, "op": ">",
                             "right": {"ind": "value", "params": {"value": 50}}},
                        ]
                    },
                }
            },
            "position": {"legs": [{"id": "A", "action": "buy", "instrument": "CE"}]},
        }
    )  # fmt: skip
    c = compile_spec(spec)
    assert c.daily_bars == 100 + 10
    assert c.warmup_bars["15m"] == 5 * 14 + 10  # BUILTIN rsi lookback ignores shift (engine parity)
    assert set(c.timeframes) == {"5m", "15m"}


def test_check_resolvable() -> None:
    spec = template_spec("goldm_supertrend")
    assert check_resolvable(spec, lambda u, ex: (u, ex) == ("GOLDM", "MCX")) == []
    assert check_resolvable(spec, lambda u, ex: False)


def test_calendar_square_off_clamps() -> None:
    cal = MarketCalendar(mcx_no_evening={date(2026, 12, 25)})
    jul = date(2026, 7, 15)  # US DST
    jan = date(2026, 1, 15)
    assert cal.square_off_at(FeedSegment.MCX, jul, time(23, 30)) == ist_combine(jul, time(23, 10))
    assert cal.square_off_at(FeedSegment.MCX, jan, time(23, 30)) == ist_combine(jan, time(23, 30))
    xmas = date(2026, 12, 25)
    assert cal.square_off_at(FeedSegment.MCX, xmas, time(23, 30)) == ist_combine(xmas, time(16, 40))
    d = date(2026, 12, 29)
    assert cal.square_off_at(FeedSegment.NFO, d, time(15, 15)) == ist_combine(d, time(15, 10))
    assert cal.square_off_at(FeedSegment.NFO, d, time(15, 0), stock_fno_expiry=True) == ist_combine(
        d, time(14, 5)
    )
