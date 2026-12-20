"""Builder templates (CLAUDE.md §7). The first three are the Phase 3 acceptance strategies."""

from __future__ import annotations

from typing import Any

from app.strategy.schema import StrategySpec


def _ema(period: int) -> dict[str, Any]:
    return {"ind": "ema", "params": {"period": period}}


def _cross(fast: int, slow: int, op: str) -> dict[str, Any]:
    return {"left": _ema(fast), "op": op, "right": _ema(slow)}


TEMPLATES: dict[str, dict[str, Any]] = {
    "nifty_920_short_straddle": {
        "category": "Options selling",
        "description": "Sell ATM CE + PE at 09:20, nearest weekly; 25% stop per leg; out by 15:10.",
        "spec": {
            "name": "NIFTY 09:20 short straddle",
            "underlying": "NIFTY",
            "timeframe": "1m",
            "tags": ["options", "intraday", "selling"],
            "schedule": {"entry": {"type": "time", "time": "09:20"}},
            "position": {
                "legs": [
                    {"id": "CE", "action": "sell", "instrument": "CE"},
                    {"id": "PE", "action": "sell", "instrument": "PE"},
                ]
            },
            "exits": {
                "per_leg": {"stop": {"unit": "pct", "value": 25}, "on_stop": "keep_others"},
                "combined": {"target": {"unit": "pct", "value": 50}},
                "square_off": "15:10",
            },
        },
    },
    "nifty_ema_cross_futures": {
        "category": "Futures",
        "description": "EMA 9/21 crossover on NIFTY 5m: long or short the current-month future; "
        "exit on the opposite signal, a 60-point underlying stop, or 15:10.",
        "spec": {
            "name": "NIFTY EMA 9/21 futures",
            "underlying": "NIFTY",  # signals on the index (as the engine does); trades the future
            "timeframe": "5m",
            "tags": ["futures", "intraday", "trend"],
            "schedule": {
                "entry": {
                    "type": "signal",
                    "bullish": _cross(9, 21, "crosses_above"),
                    "bearish": _cross(9, 21, "crosses_below"),
                    "last_entry": "14:30",
                },
                "max_trades_per_day": 4,
            },
            "position": {
                "bullish": [
                    {
                        "id": "FUT",
                        "action": "buy",
                        "instrument": "FUT",
                        "expiry": {"by": "monthly", "n": 0},
                    }
                ],
                "bearish_mirror": True,
            },
            "exits": {
                "evaluation": {"mode": "close", "every": "5m"},
                "exit_on_opposite_signal": True,
                "underlying_stop": {"atr_mult": None, "points": 60},
                "square_off": "15:10",
            },
            "execution": {"product": "INTRADAY"},
        },
    },
    "goldm_supertrend": {
        "category": "Commodities",
        "description": "Supertrend(10, 3) on GOLDM 15m futures: follow the trend, exit on a flip, "
        "ATR stop, square off 23:15.",
        "spec": {
            "name": "MCX GOLDM Supertrend trend",
            "underlying": "GOLDM",
            "exchange": "MCX",
            "price_source": "futures",
            "timeframe": "15m",
            "tags": ["commodity", "intraday", "trend"],
            "schedule": {
                "entry": {
                    "type": "signal",
                    "window_start": "09:00",
                    "last_entry": "22:30",
                    "bullish": {
                        "left": {"ind": "supertrend", "field": "direction"},
                        "op": ">",
                        "right": {"ind": "value", "params": {"value": 0}},
                    },
                    "bearish": {
                        "left": {"ind": "supertrend", "field": "direction"},
                        "op": "<",
                        "right": {"ind": "value", "params": {"value": 0}},
                    },
                },
                "max_trades_per_day": 3,
            },
            "position": {
                "bullish": [
                    {
                        "id": "FUT",
                        "action": "buy",
                        "instrument": "FUT",
                        "expiry": {"by": "monthly", "n": 0},
                    }
                ],
                "bearish_mirror": True,
            },
            "exits": {
                "evaluation": {"mode": "close", "every": "15m"},
                "exit_on_opposite_signal": True,
                "underlying_stop": {"atr_mult": 2.0, "atr_period": 14, "tf": "15m"},
                "square_off": "23:15",
            },
            "execution": {"product": "INTRADAY"},
        },
    },
    "nifty_short_strangle": {
        "category": "Options selling",
        "description": "Sell 2% OTM CE + PE at 09:30; combined 40% stop, 50% target.",
        "spec": {
            "name": "NIFTY short strangle (2% OTM)",
            "underlying": "NIFTY",
            "timeframe": "1m",
            "schedule": {"entry": {"type": "time", "time": "09:30"}},
            "position": {
                "legs": [
                    {
                        "id": "CE",
                        "action": "sell",
                        "instrument": "CE",
                        "strike": {"by": "pct_otm", "value": 2},
                    },
                    {
                        "id": "PE",
                        "action": "sell",
                        "instrument": "PE",
                        "strike": {"by": "pct_otm", "value": 2},
                    },
                ]
            },
            "exits": {
                "combined": {
                    "stop": {"unit": "pct", "value": 40},
                    "target": {"unit": "pct", "value": 50},
                },
                "square_off": "15:10",
            },
        },
    },
    "nifty_iron_condor": {
        "category": "Options selling",
        "description": "Sell ATM±4 strikes, buy ATM±8 wings (hedges placed first).",
        "spec": {
            "name": "NIFTY iron condor",
            "underlying": "NIFTY",
            "timeframe": "1m",
            "schedule": {"entry": {"type": "time", "time": "09:30"}},
            "position": {
                "legs": [
                    {
                        "id": "CE_wing",
                        "action": "buy",
                        "instrument": "CE",
                        "strike": {"by": "atm_offset", "value": 8},
                    },
                    {
                        "id": "PE_wing",
                        "action": "buy",
                        "instrument": "PE",
                        "strike": {"by": "atm_offset", "value": -8},
                    },
                    {
                        "id": "CE_short",
                        "action": "sell",
                        "instrument": "CE",
                        "strike": {"by": "atm_offset", "value": 4},
                    },
                    {
                        "id": "PE_short",
                        "action": "sell",
                        "instrument": "PE",
                        "strike": {"by": "atm_offset", "value": -4},
                    },
                ]
            },
            "exits": {
                "combined": {
                    "stop": {"unit": "pct", "value": 50},
                    "target": {"unit": "pct", "value": 60},
                },
                "square_off": "15:10",
            },
        },
    },
    "nifty_orb_futures": {
        "category": "Futures",
        "description": "Opening-range (09:15–09:30) breakout on NIFTY futures.",
        "spec": {
            "name": "NIFTY ORB futures",
            "underlying": "NIFTY",
            "timeframe": "5m",
            "schedule": {
                "entry": {
                    "type": "signal",
                    "last_entry": "13:00",
                    "bullish": {
                        "left": {"ind": "price", "field": "close"},
                        "op": "crosses_above",
                        "right": {"ind": "orb", "field": "high"},
                    },
                    "bearish": {
                        "left": {"ind": "price", "field": "close"},
                        "op": "crosses_below",
                        "right": {"ind": "orb", "field": "low"},
                    },
                }
            },
            "position": {
                "bullish": [
                    {
                        "id": "FUT",
                        "action": "buy",
                        "instrument": "FUT",
                        "expiry": {"by": "monthly", "n": 0},
                    }
                ],
                "bearish_mirror": True,
            },
            "exits": {
                "underlying_stop": {"atr_mult": None, "points": 50, "target_mult": 2},
                "square_off": "15:10",
            },
        },
    },
}


def list_templates() -> list[dict[str, Any]]:
    return [{"id": k, **v} for k, v in TEMPLATES.items()]


def template_spec(template_id: str) -> StrategySpec:
    return StrategySpec.model_validate(TEMPLATES[template_id]["spec"])
