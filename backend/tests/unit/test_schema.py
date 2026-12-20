from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.backtest_bridge.translator import backtestability, to_engine_spec
from app.strategy.schema import (
    StrategySpec,
    legs_for,
    mirror_leg,
    runtime_support,
    validate_spec,
)
from app.strategy.templates import TEMPLATES, template_spec

ENGINE_TEMPLATES = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "engine" / "templates.json").read_text()
)


def spec(**over: Any) -> StrategySpec:
    base: dict[str, Any] = {
        "position": {"legs": [{"id": "CE", "action": "sell", "instrument": "CE"}]},
        "exits": {"combined": {"stop": {"unit": "pct", "value": 30}}},
    }
    base.update(over)
    return StrategySpec.model_validate(base)


@pytest.mark.parametrize("t", ENGINE_TEMPLATES, ids=lambda t: t["id"])
def test_engine_templates_are_valid_indalgo_specs(t: dict[str, Any]) -> None:
    s = StrategySpec.model_validate(t["spec"])
    errors, _ = validate_spec(s)
    assert errors == []
    assert backtestability(s) == []


@pytest.mark.parametrize("tid", list(TEMPLATES))
def test_indalgo_templates_valid_and_runnable(tid: str) -> None:
    s = template_spec(tid)
    errors, _ = validate_spec(s)
    assert errors == []
    assert runtime_support(s) == []


def test_acceptance_templates_backtestability() -> None:
    assert backtestability(template_spec("nifty_920_short_straddle")) == []
    assert backtestability(template_spec("nifty_ema_cross_futures")) == []
    reasons = backtestability(template_spec("goldm_supertrend"))
    assert any("GOLDM" in r for r in reasons) and any("MCX" in r for r in reasons)


def test_translator_strips_extensions() -> None:
    s = spec(tags=["x"], execution={"entry_order": "MARKET"})
    d = to_engine_spec(s)
    for k in ("exchange", "price_source", "execution", "sizing", "tags"):
        assert k not in d
    assert d["position"]["legs"][0] == {
        "id": "CE",
        "action": "sell",
        "instrument": "CE",
        "strike": {"by": "atm_offset", "value": 0.0},
        "expiry": {"by": "weekly", "n": 0, "skip_expiry_day": False, "min_days": 0},
        "lots": 1,
        "exits": None,
    }


def test_leg_extensions_block_backtest() -> None:
    s = spec(
        position={
            "legs": [
                {
                    "id": "CE",
                    "action": "sell",
                    "instrument": "CE",
                    "exits": {"stop": {"unit": "pct", "value": 25}},
                    "trail": {
                        "activate": {"unit": "pct", "value": 10},
                        "trail": {"unit": "pct", "value": 5},
                    },
                    "reentry": {"mode": "new_strike", "max": 2},
                }
            ]
        }
    )
    assert validate_spec(s)[0] == []
    reasons = backtestability(s)
    assert len(reasons) == 2
    with pytest.raises(ValueError, match="IndAlgo-only"):
        to_engine_spec(s)


def test_structural_errors() -> None:
    with pytest.raises(ValidationError, match="unknown indicator"):
        spec(
            schedule={
                "entry": {
                    "type": "signal",
                    "signal": {"left": {"ind": "nope"}, "op": ">", "right": {"ind": "value"}},
                }
            }
        )
    with pytest.raises(ValidationError, match="has no field"):
        spec(
            schedule={
                "entry": {
                    "type": "signal",
                    "signal": {
                        "left": {"ind": "macd", "field": "upper"},
                        "op": ">",
                        "right": {"ind": "value"},
                    },
                }
            }
        )
    with pytest.raises(ValidationError, match="exactly one of"):
        spec(schedule={"entry": {"type": "signal", "signal": {"all": [], "any": []}}})
    with pytest.raises(ValidationError, match="Extra inputs"):
        spec(bogus=1)
    with pytest.raises(ValidationError, match="weekdays"):
        spec(schedule={"weekdays": [5]})


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"schedule": {"entry": {"type": "signal"}}}, "Signal entry needs a condition"),
        ({"schedule": {"entry": {"time": "15:20"}}}, "before the square-off"),
        ({"exchange": "MCX"}, "MCX has no spot price"),
        ({"exchange": "MCX", "price_source": "futures"}, "futures legs only"),
        (
            {"position": {"legs": [{"id": "F", "action": "buy", "instrument": "FUT"}]}},
            "Futures expire monthly",
        ),
        (
            {
                "position": {
                    "legs": [
                        {"id": "A", "action": "buy", "instrument": "CE"},
                        {"id": "A", "action": "buy", "instrument": "PE"},
                    ]
                }
            },
            "unique",
        ),
        (
            {
                "position": {
                    "legs": [
                        {
                            "id": "A",
                            "action": "buy",
                            "instrument": "CE",
                            "strike": {"by": "delta", "value": 25},
                        }
                    ]
                }
            },
            "between 0 and 1",
        ),
        (
            {
                "position": {
                    "legs": [
                        {
                            "id": "A",
                            "action": "buy",
                            "instrument": "CE",
                            "reentry": {"mode": "same_strike"},
                        }
                    ]
                }
            },
            "re-entry needs",
        ),
        ({"sizing": {"mode": "risk_pct"}}, "needs risk_pct"),
        ({"sizing": {"mode": "risk_pct", "risk_pct": 1}, "exits": {}}, "needs a stop"),
    ],
)
def test_semantic_errors(over: dict[str, Any], needle: str) -> None:
    errors, _ = validate_spec(spec(**over))
    assert any(needle in e for e in errors), errors


def test_warnings() -> None:
    s = spec(exits={})
    _, w = validate_spec(s)
    assert any("Short legs with no stop-loss" in x for x in w)
    assert any("held until the square-off" in x for x in w)


def test_runtime_support() -> None:
    assert runtime_support(spec(holding={"mode": "swing"}))
    assert runtime_support(spec(execution={"exit_execution": "broker_gtt"}))
    assert not runtime_support(spec(sizing={"mode": "capital_pct", "capital_pct": 10}))
    regime = {
        "left": {"ind": "regime"},
        "op": "==",
        "right": {"ind": "value", "params": {"value": 1}},
    }
    assert any("regime" in r for r in runtime_support(spec(schedule={"entry": {"filter": regime}})))


def test_mirror_and_directional_legs() -> None:
    s = StrategySpec.model_validate(
        {
            "schedule": {
                "entry": {
                    "type": "signal",
                    "bullish": {"left": {"ind": "ema"}, "op": ">", "right": {"ind": "sma"}},
                    "bearish": {"left": {"ind": "ema"}, "op": "<", "right": {"ind": "sma"}},
                }
            },
            "position": {
                "bullish": [
                    {
                        "id": "C",
                        "action": "buy",
                        "instrument": "CE",
                        "strike": {"by": "atm_offset", "value": 2},
                    }
                ],
                "bearish_mirror": True,
            },
        }
    )
    (bear,) = legs_for(s, "bearish")
    assert bear.instrument == "PE" and bear.strike.value == -2
    fut = mirror_leg(s.position.bullish[0].model_copy(update={"instrument": "FUT"}))  # type: ignore[index]
    assert fut.action == "sell"
