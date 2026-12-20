"""The engine's built-in indicators (signals.indicator), same maths.

`weekday`, `dte` and `regime` aren't candle maths: the condition evaluator supplies them.
"""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np
import pandas as pd

from app.indicators.core import Params, Series, by_date, p_float, p_int, rsi, true_range, wilder

BuiltinFn = Callable[[pd.DataFrame, Params, str | None, pd.DataFrame], Series]

_SOURCED = ("ema", "sma", "rsi", "bbands", "bb_width")


def _src(b: pd.DataFrame, p: Params) -> Series:
    col = str(p.get("source", "close"))
    if col not in ("open", "high", "low", "close", "volume"):
        raise ValueError(f"unknown source {col!r}")
    return b[col]


def _value(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return pd.Series(float(p.get("value", 0)), index=b.index)


def _price(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return b[f or "close"]


def _ema(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return _src(b, p).ewm(span=p_int(p, "period", 20), adjust=False).mean()


def _sma(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return _src(b, p).rolling(p_int(p, "period", 20)).mean()


def _rsi(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return rsi(_src(b, p), p_int(p, "period", 14))


def _atr(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return wilder(true_range(b), p_int(p, "period", 14))


def _macd(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    c = b["close"]
    line = (
        c.ewm(span=p_int(p, "fast", 12), adjust=False).mean()
        - c.ewm(span=p_int(p, "slow", 26), adjust=False).mean()
    )
    signal = line.ewm(span=p_int(p, "signal", 9), adjust=False).mean()
    return {"signal": signal, "hist": line - signal}.get(f or "line", line)


def _bands(b: pd.DataFrame, p: Params) -> tuple[Series, Series, float]:
    period, k = p_int(p, "period", 20), p_float(p, "std", 2)
    src = _src(b, p)
    return src.rolling(period).mean(), src.rolling(period).std(ddof=0), k


def _bbands(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    mid, sd, k = _bands(b, p)
    return {"upper": mid + k * sd, "lower": mid - k * sd}.get(f or "mid", mid)


def _bb_width(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    mid, sd, k = _bands(b, p)
    return 2 * k * sd / mid * 100


def supertrend(b: pd.DataFrame, period: int, mult: float, field: str) -> Series:
    atr = wilder(true_range(b), period)
    hl2 = (b["high"] + b["low"]) / 2
    upper, lower = (hl2 + mult * atr).to_numpy(), (hl2 - mult * atr).to_numpy()
    close = b["close"].to_numpy()
    st, direction = np.full(len(b), np.nan), np.ones(len(b))
    fu, fl = upper.copy(), lower.copy()
    for i in range(1, len(b)):
        fu[i] = upper[i] if (upper[i] < fu[i - 1] or close[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lower[i] if (lower[i] > fl[i - 1] or close[i - 1] < fl[i - 1]) else fl[i - 1]
        if direction[i - 1] == 1:
            direction[i] = -1 if close[i] < fl[i] else 1
        else:
            direction[i] = 1 if close[i] > fu[i] else -1
        st[i] = fl[i] if direction[i] == 1 else fu[i]
    if field == "direction":
        return pd.Series(direction, index=b.index)
    return pd.Series(st, index=b.index)


def _supertrend(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return supertrend(b, p_int(p, "period", 10), p_float(p, "multiplier", 3), f or "value")


def _vwap(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    tp = (b["high"] + b["low"] + b["close"]) / 3
    vol = b["volume"].fillna(0)
    day = b["date"]
    cum_v = vol.groupby(day).cumsum()
    vwap = (tp * vol).groupby(day).cumsum() / cum_v.replace(0, np.nan)
    # Indices have no volume: fall back to the session's average typical price (TWAP).
    twap = tp.groupby(day).cumsum() / tp.groupby(day).cumcount().add(1)
    return vwap.fillna(twap)


def _orb(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    start, end = str(p.get("start", "09:15")), str(p.get("end", "09:30"))
    hhmm = pd.DatetimeIndex(b.index).strftime("%H:%M")
    in_range = (hhmm >= start) & (hhmm < end)
    hi = b["high"].where(in_range).groupby(b["date"]).transform("max")
    lo = b["low"].where(in_range).groupby(b["date"]).transform("min")
    known = b["close_time"].dt.strftime("%H:%M") >= end  # the range is only known once it's over
    return (lo if f == "low" else hi).where(known)


def _prev_day(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    col = {"high": "prev_high", "low": "prev_low", "close": "prev_close"}[f or "close"]
    return by_date(b, daily[col])


def _day_open(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return by_date(b, daily["open"])


def _chg_pct(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    """% change of the close from the previous close (default) or today's open (field "open")."""
    base = by_date(b, daily["open"] if f == "open" else daily["prev_close"])
    return (b["close"] - base) / base * 100


def _adx(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    period = p_int(p, "period", 14)
    up, down = b["high"].diff(), -b["low"].diff()
    plus = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=b.index)
    minus = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=b.index)
    atr = wilder(true_range(b), period)
    pdi, mdi = 100 * wilder(plus, period) / atr, 100 * wilder(minus, period) / atr
    dx = (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan) * 100
    return {"plus": pdi, "minus": mdi}.get(f or "adx", wilder(dx.fillna(0), period))


def _rv(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    """Realised vol of this timeframe's closes over `period` candles, scaled to one day, %."""
    per_day = float(b.groupby("date").size().median() or 1)
    return b["close"].pct_change().rolling(p_int(p, "period", 20)).std() * math.sqrt(per_day) * 100


def _hv(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    """Annualised volatility of daily closes over the `period` days before today, %."""
    hv = (
        daily["close"].pct_change().rolling(p_int(p, "period", 20)).std().shift(1)
        * math.sqrt(252)
        * 100
    )
    return by_date(b, hv)


def _prev_range_pct(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    rng = (daily["prev_high"] - daily["prev_low"]) / daily["prev_close"] * 100
    return by_date(b, rng)


def _gap_pct(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    gap = (daily["open"] - daily["prev_close"]) / daily["prev_close"] * 100
    return by_date(b, gap)


BUILTIN_FNS: dict[str, BuiltinFn] = {
    "value": _value,
    "price": _price,
    "ema": _ema,
    "sma": _sma,
    "rsi": _rsi,
    "atr": _atr,
    "macd": _macd,
    "bbands": _bbands,
    "supertrend": _supertrend,
    "vwap": _vwap,
    "orb": _orb,
    "prev_day": _prev_day,
    "day_open": _day_open,
    "chg_pct": _chg_pct,
    "adx": _adx,
    "bb_width": _bb_width,
    "rv": _rv,
    "hv": _hv,
    "prev_range_pct": _prev_range_pct,
    "gap_pct": _gap_pct,
}

# Warm-up in candles (engine signals.lookback_minutes); hv is in days and handled by the caller.
BUILTIN_LOOKBACK: dict[str, Callable[[Params], int]] = {
    "ema": lambda p: 5 * p_int(p, "period", 20),
    "macd": lambda p: 5 * p_int(p, "slow", 26) + p_int(p, "signal", 9),
    "rsi": lambda p: 5 * p_int(p, "period", 14),
    "atr": lambda p: 5 * p_int(p, "period", 14),
    "supertrend": lambda p: 5 * p_int(p, "period", 10),
    "sma": lambda p: p_int(p, "period", 20),
    "bbands": lambda p: p_int(p, "period", 20),
    "bb_width": lambda p: p_int(p, "period", 20),
    "adx": lambda p: 5 * p_int(p, "period", 14),
    "rv": lambda p: p_int(p, "period", 20) + 1,
}
