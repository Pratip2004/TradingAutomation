"""Generate golden indicator values by running the backtesting engine in its OWN venv.

IndAlgo never imports the engine; this script is executed by the engine's interpreter and only
writes a JSON fixture that IndAlgo's tests compare against:

    cd /root/pratip/BacktestingEngine && \
      .venv/bin/python /root/pratip/TradeAutomation/backend/tools/gen_engine_golden.py \
      /root/pratip/TradeAutomation/backend/tests/fixtures/engine/indicators_golden.json.gz

Input data is synthetic (seeded random walk) and stored in the fixture, so the test is independent
of how it was generated. It deliberately contains a zero-volume day (VWAP → TWAP fallback), a flat
stretch (zero-range / zero-loss branches) and overnight gaps.
"""

from __future__ import annotations

import gzip
import json
import math
import subprocess
import sys
from typing import Any

sys.path.insert(0, ".")  # the engine checkout (cwd)

import numpy as np
import pandas as pd
from app.strategy.indicators import REGISTRY
from app.strategy.signals import _daily, indicator, resample
from app.strategy.spec import Operand

BUILTIN_COMPUTED = [
    ("value", {"value": 42.5}, [None]),
    ("price", {}, ["open", "high", "low", "close"]),
    ("ema", {}, [None]),
    ("ema", {"period": 9, "source": "high"}, [None]),
    ("sma", {}, [None]),
    ("sma", {"period": 5, "source": "low"}, [None]),
    ("rsi", {}, [None]),
    ("rsi", {"period": 7}, [None]),
    ("atr", {}, [None]),
    ("macd", {}, ["line", "signal", "hist"]),
    ("bbands", {}, ["upper", "mid", "lower"]),
    ("bbands", {"period": 10, "std": 1.5}, ["upper", "lower"]),
    ("supertrend", {}, ["value", "direction"]),
    ("supertrend", {"period": 7, "multiplier": 2}, ["value", "direction"]),
    ("vwap", {}, [None]),
    ("orb", {}, ["high", "low"]),
    ("orb", {"start": "09:15", "end": "10:15"}, ["high", "low"]),
    ("prev_day", {}, ["high", "low", "close"]),
    ("day_open", {}, [None]),
    ("chg_pct", {}, [None, "open"]),
    ("adx", {}, ["adx", "plus", "minus"]),
    ("bb_width", {}, [None]),
    ("rv", {}, [None]),
    ("hv", {}, [None]),
    ("hv", {"period": 5}, [None]),
    ("prev_range_pct", {}, [None]),
    ("gap_pct", {}, [None]),
]

EXTRA_VARIANTS = [
    ("wma", {"source": "hl2"}),
    ("wma", {"source": "hlc3", "period": 4}),
    ("hma", {"source": "ohlc4", "period": 16}),
    ("ma_distance", {"kind": "sma"}),
    ("kama", {"period": 5}),
    ("hv_percentile", {"period": 10, "lookback": 50}),
    ("stoch", {"smooth_k": 3}),
    ("alma", {"offset": 0.5, "sigma": 4}),
]


def synthetic_m1(days: int = 20, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    sessions = pd.bdate_range("2026-11-02", periods=days)
    rows: list[dict[str, Any]] = []
    price = 24000.0
    for di, d in enumerate(sessions):
        price *= 1 + rng.normal(0, 0.004)  # overnight gap
        for m in range(375):
            ts = d + pd.Timedelta(minutes=9 * 60 + 15 + m)
            flat = di == 7 and m < 95  # a flat stretch: 6+ identical 15m candles
            if flat:
                o = h = lo = c = round(price, 2)
            else:
                o = price
                c = o * (1 + rng.normal(0, 0.0006))
                h = max(o, c) * (1 + abs(rng.normal(0, 0.0003)))
                lo = min(o, c) * (1 - abs(rng.normal(0, 0.0003)))
                o, h, lo, c = (round(x, 2) for x in (o, h, lo, c))
                price = c
            vol = 0.0 if di == 4 else float(rng.integers(100, 5000))
            rows.append(
                {"datetime": ts, "open": o, "high": h, "low": lo, "close": c, "volume": vol}
            )
    return pd.DataFrame(rows)


def ser(s: pd.Series) -> list[float | None]:
    return [
        None if (v is None or (isinstance(v, float) and math.isnan(v))) else float(f"{v:.12g}")
        for v in s.astype(float).tolist()
    ]


def bars_json(b: pd.DataFrame) -> dict[str, Any]:
    return {
        "start": [t.isoformat() for t in b.index],
        **{c: b[c].astype(float).tolist() for c in ("open", "high", "low", "close", "volume")},
    }


def cases(b: pd.DataFrame, daily: pd.DataFrame) -> list[dict[str, Any]]:
    out = []

    def run(ind: str, params: dict[str, Any], field: str | None) -> None:
        op = Operand(ind=ind, params=params, field=field)
        out.append(
            {"ind": ind, "params": params, "field": field, "values": ser(indicator(b, op, daily))}
        )

    for ind, params, fields in BUILTIN_COMPUTED:
        for f in fields:
            run(ind, params, f)
    for name, spec in sorted(REGISTRY.items()):
        for f in spec.fields or (None,):
            run(name, {}, f)
    for name, params in EXTRA_VARIANTS:
        run(name, params, None)
    return out


def main() -> None:
    m1 = synthetic_m1()
    daily = _daily(m1)
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    sets = {}
    for tf in ("15m", "5m"):
        b = resample(m1, tf)
        if tf == "5m":  # keep the fixture small: 3 sessions incl. the zero-volume day
            b = b[b["date"].isin(sorted(set(b["date"]))[3:6])]
        sets[tf] = {"bars": bars_json(b), "cases": cases(b, daily)}
    doc = {
        "engine_commit": commit,
        "pandas": pd.__version__,
        "numpy": np.__version__,
        "daily": {
            "date": [d.isoformat() for d in daily.index],
            **{c: ser(daily[c]) for c in daily.columns},
        },
        "sets": sets,
    }
    with gzip.open(sys.argv[1], "wt") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    n = sum(len(s["cases"]) for s in sets.values())
    print(f"wrote {n} cases from engine {commit}")


if __name__ == "__main__":
    main()
