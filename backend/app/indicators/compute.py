"""Public indicator API: compute(), warm-up, bar frames.

Bar frame shape (same as the engine's resample() output):
  index start (tz-aware IST in IndAlgo; naive in the engine — the maths doesn't care)
  columns open, high, low, close, volume (floats), close_time, date
"""

from __future__ import annotations

from datetime import time
from typing import Any, cast

import pandas as pd

from app.indicators.builtin import BUILTIN_FNS, BUILTIN_LOOKBACK
from app.indicators.catalog import CATALOG
from app.indicators.core import Params, Series
from app.indicators.extended import EXTENDED_FNS

# Not candle maths: the condition evaluator provides these from calendar/contract context.
CONTEXT_INDICATORS = frozenset({"weekday", "dte", "regime"})

TF_MINUTES: dict[str, int] = {"1m": 1, "3m": 3, "5m": 5, "10m": 10, "15m": 15, "30m": 30, "60m": 60}
DAILY_TFS = frozenset({"1d", "1w"})
SESSION_MINUTES_NSE = 375  # 09:15–15:30, for day-scaled warm-ups (engine uses 375 for hv)


def compute(
    ind: str,
    bars: pd.DataFrame,
    params: Params | None = None,
    field: str | None = None,
    daily: pd.DataFrame | None = None,
) -> Series:
    """Indicator series aligned to `bars` (NaN where not yet defined)."""
    p: Params = dict(params or {})
    d = daily if daily is not None else daily_from_bars(bars)
    if ind in BUILTIN_FNS:
        return BUILTIN_FNS[ind](bars, p, field, d)
    if ind in EXTENDED_FNS:
        defaults = CATALOG[ind].params
        return EXTENDED_FNS[ind].fn(bars, {**defaults, **p}, field, d)
    if ind in CONTEXT_INDICATORS:
        raise ValueError(f"{ind} is provided by the condition evaluator, not computed from candles")
    raise ValueError(f"unknown indicator {ind!r}")


def lookback_bars(ind: str, params: Params | None = None, shift: int = 0) -> int:
    """Candles of the operand's own timeframe needed to settle
    (engine lookback_minutes / tf).

    `hv` is day-based: it returns the equivalent in NSE 1-minute bars; callers on other
    timeframes should use `lookback_days` instead.
    """
    p: Params = dict(params or {})
    if ind in EXTENDED_FNS:
        return EXTENDED_FNS[ind].lookback({**CATALOG[ind].params, **p}) + shift
    if ind == "hv":
        return (int(p.get("period", 20)) + 2) * SESSION_MINUTES_NSE
    return BUILTIN_LOOKBACK.get(ind, lambda _p: 2)(p)


def lookback_days(ind: str, params: Params | None = None) -> int:
    """Previous sessions an indicator needs from the daily frame (0 if it doesn't use it)."""
    p: Params = dict(params or {})
    if ind == "hv":
        return int(p.get("period", 20)) + 2
    if ind in ("prev_day", "prev_range_pct", "gap_pct", "chg_pct", "pivots", "camarilla", "cpr"):
        return 1
    return 0


def daily_from_bars(bars: pd.DataFrame) -> pd.DataFrame:
    """Date-indexed daily OHLC + prev_high/low/close (engine signals._daily) from intraday bars."""
    if bars.empty:
        return pd.DataFrame(
            columns=["open", "high", "low", "close", "prev_high", "prev_low", "prev_close"]
        )
    d = bars.groupby("date").agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last")
    )
    d["prev_high"], d["prev_low"], d["prev_close"] = (
        d["high"].shift(1),
        d["low"].shift(1),
        d["close"].shift(1),
    )
    return d


def resample(
    m1: pd.DataFrame, tf: str, session_open: time = time(9, 15), session_close: time = time(15, 30)
) -> pd.DataFrame:
    """1-minute candles (datetime, open, high, low, close[, volume]) → `tf` candles anchored at
    the session open, one session at a time, indexed by candle start; adds close_time and date.

    Only minutes inside [session_open, session_close) are used, so pre-open / post-close
    prints don't leak in.
    MCX: pass session_open=09:00 and that day's close. Sessions crossing midnight aren't supported.
    """
    minutes = TF_MINUTES[tf]
    open_min = session_open.hour * 60 + session_open.minute
    close_min = session_close.hour * 60 + session_close.minute
    ts_all = m1["datetime"]
    mod = ts_all.dt.hour * 60 + ts_all.dt.minute
    df = m1[(mod >= open_min) & (mod < close_min)].copy()
    if "volume" not in df:
        df["volume"] = 0.0
    ts = df["datetime"]
    since_open = (ts.dt.hour * 60 + ts.dt.minute - open_min).clip(lower=0)
    bucket = ts.dt.normalize() + pd.to_timedelta(
        open_min + since_open // minutes * minutes, unit="min"
    )
    out = df.groupby(bucket).agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    )
    out.index.name = "start"
    out["close_time"] = out.index + pd.Timedelta(minutes=minutes)
    out["date"] = pd.DatetimeIndex(out.index).date
    return cast(pd.DataFrame, out)


def bars_frame(rows: list[dict[str, Any]], tf: str) -> pd.DataFrame:
    """Bar frame from records with start/open/high/low/close[/volume] (e.g. CandleBuilder bars)."""
    df = pd.DataFrame(rows)
    df = df.set_index(pd.DatetimeIndex(df.pop("start"), name="start"))
    for c in ("open", "high", "low", "close"):
        df[c] = df[c].astype(float)
    df["volume"] = df["volume"].astype(float) if "volume" in df else 0.0
    df["close_time"] = pd.DatetimeIndex(df.index) + pd.Timedelta(minutes=TF_MINUTES[tf])
    df["date"] = pd.DatetimeIndex(df.index).date
    return df
