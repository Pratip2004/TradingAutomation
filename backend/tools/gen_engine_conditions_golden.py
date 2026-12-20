"""Golden condition hits from the backtesting engine's Evaluator, run in the engine's OWN venv.

    cd /root/pratip/BacktestingEngine && .venv/bin/python -I \
      /root/pratip/TradeAutomation/backend/tools/gen_engine_conditions_golden.py \
      /root/pratip/TradeAutomation/backend/tests/fixtures/engine/conditions_golden.json.gz

Covers crosses, multi-timeframe as-of alignment, groups/votes, shift/mul/add, dte/weekday.
The 1-minute input is stored in the fixture.
"""

from __future__ import annotations

import gzip
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, ".")  # the engine checkout (cwd)
sys.path.insert(0, str(Path(__file__).parent))

import pandas as pd
from app.strategy.signals import Evaluator
from app.strategy.spec import Group
from gen_engine_golden import synthetic_m1


def op(ind: str, **kw: Any) -> dict[str, Any]:
    return {"ind": ind, **kw}


def val(v: float) -> dict[str, Any]:
    return op("value", params={"value": v})


CLOSE = op("price", field="close")

CASES: list[tuple[str, str, dict[str, Any]]] = [
    (
        "ema_cross_up",
        "5m",
        {
            "left": op("ema", params={"period": 9}),
            "op": "crosses_above",
            "right": op("ema", params={"period": 21}),
        },
    ),
    (
        "ema_cross_down",
        "5m",
        {
            "left": op("ema", params={"period": 9}),
            "op": "crosses_below",
            "right": op("ema", params={"period": 21}),
        },
    ),
    ("rsi15_lt_45_on_5m", "5m", {"left": op("rsi", tf="15m"), "op": "<", "right": val(45)}),
    (
        "ema60_cross_close_10m",
        "10m",
        {"left": CLOSE, "op": "crosses_below", "right": op("ema", params={"period": 20}, tf="60m")},
    ),
    (
        "all_vwap_st",
        "5m",
        {
            "all": [
                {"left": CLOSE, "op": ">", "right": op("vwap")},
                {
                    "left": op("supertrend", field="direction", tf="15m"),
                    "op": "==",
                    "right": val(1),
                },
            ]
        },
    ),
    (
        "vote_2_of_3",
        "5m",
        {
            "any": [
                {"left": op("adx"), "op": ">", "right": val(20)},
                {"left": op("macd", field="hist"), "op": ">", "right": val(0)},
                {"left": CLOSE, "op": ">", "right": op("bbands", field="upper", shift=1)},
            ],
            "min": 2,
        },
    ),
    (
        "any_plain",
        "15m",
        {
            "any": [
                {"left": op("stoch", field="k"), "op": "<", "right": val(20)},
                {"left": op("stoch", field="k"), "op": ">", "right": val(80)},
            ]
        },
    ),
    (
        "dte_weekday",
        "15m",
        {
            "all": [
                {"left": op("dte"), "op": "<=", "right": val(2)},
                {"left": op("weekday"), "op": "!=", "right": val(3)},
            ]
        },
    ),
    (
        "orb_break_low",
        "5m",
        {"left": CLOSE, "op": "crosses_below", "right": op("orb", field="low")},
    ),
    (
        "prev_high_mul_add",
        "5m",
        {"left": CLOSE, "op": ">", "right": op("prev_day", field="high", mul=1.001, add=5)},
    ),
    (
        "donchian_breakout",
        "15m",
        {"left": CLOSE, "op": "crosses_above", "right": op("donchian", field="upper", shift=1)},
    ),
    (
        "st_flip",
        "5m",
        {
            "left": op("supertrend", field="direction"),
            "op": "!=",
            "right": op("supertrend", field="direction", shift=1),
        },
    ),
    ("cpr_ge", "30m", {"left": CLOSE, "op": ">=", "right": op("cpr", field="tc")}),
    (
        "nested",
        "5m",
        {
            "all": [
                {
                    "any": [
                        {"left": op("rsi"), "op": ">", "right": val(60)},
                        {"left": op("cci"), "op": ">", "right": val(100)},
                    ]
                },
                {"left": op("ema", params={"period": 50}, tf="15m"), "op": "<", "right": CLOSE},
            ]
        },
    ),
]


def main() -> None:
    m1 = synthetic_m1(days=8, seed=11)
    days = sorted(set(m1["datetime"].dt.date))
    dte = {d: (len(days) - 1 - i) % 5 for i, d in enumerate(days)}  # a weekly-expiry-like countdown
    out = []
    for name, tf, cond in CASES:
        g = Group.model_validate(cond if ("all" in cond or "any" in cond) else {"all": [cond]})
        ev = Evaluator(m1, tf, None, {"dte": dte})
        s = ev.evaluate(g)
        hits = [pd.Timestamp(t).isoformat() for t in s.index[s.to_numpy(dtype=bool)]]
        out.append({"name": name, "tf": tf, "cond": cond, "hits": hits, "n_base": len(s)})
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False
    ).stdout.strip()
    t0 = m1["datetime"].iloc[0]
    doc = {
        "engine_commit": commit,
        "m1": {
            "t0": t0.isoformat(),
            "minute": ((m1["datetime"] - t0).dt.total_seconds() // 60).astype(int).tolist(),
            **{c: m1[c].tolist() for c in ("open", "high", "low", "close", "volume")},
        },
        "dte": {d.isoformat(): v for d, v in dte.items()},
        "cases": out,
    }
    with gzip.open(sys.argv[1], "wt") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    print(f"wrote {len(out)} cases, hits: {[len(c['hits']) for c in out]}")


if __name__ == "__main__":
    main()
