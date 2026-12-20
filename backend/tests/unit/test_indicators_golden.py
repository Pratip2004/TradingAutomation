"""Indicators vs golden values produced by the backtesting engine in its own venv
(tools/gen_engine_golden.py). Identical maths is a Phase 3 acceptance requirement."""

from __future__ import annotations

import gzip
import json
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from app.indicators.catalog import CATALOG
from app.indicators.compute import (
    CONTEXT_INDICATORS,
    compute,
    daily_from_bars,
    lookback_bars,
    resample,
)

GOLDEN = json.loads(
    gzip.decompress(
        (Path(__file__).parents[1] / "fixtures/engine/indicators_golden.json.gz").read_bytes()
    )
)
TF_MIN = {"15m": 15, "5m": 5}


def _bars(tf: str) -> pd.DataFrame:
    raw = GOLDEN["sets"][tf]["bars"]
    idx = pd.DatetimeIndex(pd.to_datetime(raw["start"]), name="start")
    b = pd.DataFrame({c: raw[c] for c in ("open", "high", "low", "close", "volume")}, index=idx)
    b["close_time"] = b.index + pd.Timedelta(minutes=TF_MIN[tf])
    b["date"] = b.index.date
    return b


def _daily() -> pd.DataFrame:
    raw = GOLDEN["daily"]
    d = pd.DataFrame({k: v for k, v in raw.items() if k != "date"}, dtype=float)
    d.index = pd.Index([date.fromisoformat(x) for x in raw["date"]], name="date")
    return d


BARS = {tf: _bars(tf) for tf in GOLDEN["sets"]}
DAILY = _daily()
CASES = [(tf, c) for tf, s in GOLDEN["sets"].items() for c in s["cases"]]


def _id(case: tuple[str, dict[str, Any]]) -> str:
    tf, c = case
    return f"{tf}-{c['ind']}-{c['field']}-{json.dumps(c['params'], sort_keys=True)}"


@pytest.mark.parametrize("case", CASES, ids=[_id(c) for c in CASES])
def test_matches_engine(case: tuple[str, dict[str, Any]]) -> None:
    tf, c = case
    got = compute(c["ind"], BARS[tf], c["params"], c["field"], DAILY).to_numpy(dtype=float)
    want = np.array([np.nan if v is None else v for v in c["values"]], dtype=float)
    assert got.shape == want.shape
    np.testing.assert_array_equal(np.isnan(got), np.isnan(want), err_msg="NaN pattern differs")
    np.testing.assert_allclose(got, want, rtol=1e-9, atol=1e-6, equal_nan=True)


def test_every_catalog_indicator_is_covered() -> None:
    covered = {c["ind"] for _, c in CASES}
    assert set(CATALOG) - covered == CONTEXT_INDICATORS


def test_daily_from_bars_matches_engine_daily() -> None:
    d = daily_from_bars(BARS["15m"])
    pd.testing.assert_frame_equal(d, DAILY, check_names=False, check_index_type=False)


def test_resample_anchors_at_session_open() -> None:
    ts = pd.date_range("2026-12-21 09:08", "2026-12-21 15:39", freq="1min")
    m1 = pd.DataFrame({"datetime": ts, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5})
    m1.loc[m1["datetime"].dt.strftime("%H:%M") == "09:20", "high"] = 9.0
    b = resample(m1, "10m")
    assert b.index[0] == pd.Timestamp("2026-12-21 09:15")
    assert b.index[-1] == pd.Timestamp(
        "2026-12-21 15:25"
    )  # 15:25–15:30 partial last candle, no 15:30+ prints
    assert b["high"].iloc[0] == 9.0 and b["volume"].iloc[0] == 0.0
    assert b["close_time"].iloc[1] == pd.Timestamp("2026-12-21 09:35")
    mcx = resample(m1, "60m", session_open=pd.Timestamp("09:00").time())
    assert mcx.index[0] == pd.Timestamp("2026-12-21 09:00")


def test_unknown_and_context_indicators_rejected() -> None:
    with pytest.raises(ValueError, match="unknown indicator"):
        compute("nope", BARS["5m"])
    with pytest.raises(ValueError, match="condition evaluator"):
        compute("dte", BARS["5m"])
    with pytest.raises(ValueError, match="unknown field"):
        compute("stoch", BARS["5m"], field="x")


def test_lookbacks() -> None:
    assert lookback_bars("ema", {"period": 200}) == 1000
    assert lookback_bars("kama") == 10 + 150
    assert lookback_bars("stoch", {"period": 5}, shift=1) == 5 + 1 + 3 + 1
    assert lookback_bars("price") == 2
