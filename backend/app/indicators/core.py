"""Shared indicator primitives — maths identical to the backtesting engine
(reference-only, not imported).

Conventions (same as the engine):
  bars   candles of one timeframe, indexed by candle start, columns open/high/low/close/volume,
         close_time and date (session date)
  daily  daily candles by date: open/high/low/close and prev_high/prev_low/prev_close
A value at row i uses only rows ≤ i, so reading it at candle close is look-ahead free.
Floats are deliberate here (CLAUDE.md rule 11: floats are fine in indicator maths).
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

type Series = pd.Series[float]
type Params = dict[str, Any]


def p_int(p: Params, key: str, default: int) -> int:
    return int(p.get(key, default))


def p_float(p: Params, key: str, default: float) -> float:
    return float(p.get(key, default))


def wilder(s: Series, period: int) -> Series:
    return s.ewm(alpha=1 / period, adjust=False).mean()


def ema(s: Series, n: int) -> Series:
    return s.ewm(span=n, adjust=False).mean()


def true_range(b: pd.DataFrame) -> Series:
    prev = b["close"].shift(1)
    parts = [b["high"] - b["low"], (b["high"] - prev).abs(), (b["low"] - prev).abs()]
    return pd.concat(parts, axis=1).max(axis=1)


def source(b: pd.DataFrame, p: Params, default: str = "close") -> Series:
    """params.source: a column (open/high/low/close/volume) or hl2 / hlc3 / ohlc4."""
    src = str(p.get("source", default))
    if src == "hl2":
        return (b["high"] + b["low"]) / 2
    if src == "hlc3":
        return (b["high"] + b["low"] + b["close"]) / 3
    if src == "ohlc4":
        return (b["open"] + b["high"] + b["low"] + b["close"]) / 4
    if src not in ("open", "high", "low", "close", "volume"):
        raise ValueError(f"unknown source {src!r}")
    return b[src].astype(float)


def pick(out: dict[str, Series], f: str | None, default: str) -> Series:
    """One output of a multi-output indicator; field None → `default`."""
    key = f or default
    if key not in out:
        raise ValueError(f"unknown field {key!r} (one of {', '.join(out)})")
    return out[key]


def wsum(s: Series, w: np.ndarray[Any, np.dtype[np.float64]]) -> Series:
    """Rolling dot product with weights `w` (oldest first);
    NaN until the window is full or holds a NaN."""
    x, n = s.to_numpy(dtype=float), len(w)
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1 :] = np.lib.stride_tricks.sliding_window_view(x, n) @ w
    return pd.Series(out, index=s.index)


def wma(s: Series, n: int) -> Series:
    w = np.arange(1, n + 1, dtype=float)
    return wsum(s, w / w.sum())


def roc(s: Series, n: int) -> Series:
    return (s / s.shift(n) - 1) * 100


def rsi(s: Series, n: int) -> Series:
    delta = s.diff()
    gain, loss = wilder(delta.clip(lower=0), n), wilder(-delta.clip(upper=0), n)
    out = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    # no losses → 100, flat → 50
    flat = pd.Series(np.where(gain > 0, 100.0, 50.0), index=s.index)
    return out.where(loss != 0, flat).where(gain.notna())


def stoch_of(s: Series, hi: Series, lo: Series, n: int) -> Series:
    """100 × (s − lowest lo) / (highest hi − lowest lo) over n; a flat range gives 50."""
    hh, ll = hi.rolling(n).max(), lo.rolling(n).min()
    rng = hh - ll
    return (100 * (s - ll) / rng.replace(0, np.nan)).where(rng != 0, 50.0).where(rng.notna())


def linreg(s: Series, n: int) -> tuple[Series, Series]:
    """Least-squares line through the last n values: (value at the latest bar, slope per bar)."""
    x = np.arange(n, dtype=float)
    sx, sxx = x.sum(), (x * x).sum()
    sy, sxy = s.rolling(n).sum(), wsum(s, x)
    slope = (n * sxy - sx * sy) / (n * sxx - sx * sx) if n > 1 else sy * 0
    return (sy - slope * sx) / n + slope * (n - 1), slope


def pct_rank(s: Series, n: int) -> Series:
    """% of the previous n values ≤ the current one (TradingView ta.percentrank)."""
    count: Series = sum(
        ((s.shift(k) <= s).astype(float) for k in range(1, n + 1)), pd.Series(0.0, index=s.index)
    )
    return (count / n * 100).where(s.rolling(n + 1).count() == n + 1)


def by_date(b: pd.DataFrame, col: Series) -> Series:
    """A daily (date-indexed) column mapped onto each candle's session date."""
    return b["date"].map(col).astype(float)


def prev_day(b: pd.DataFrame, daily: pd.DataFrame) -> tuple[Series, Series, Series]:
    """Previous day's high, low, close on each candle (known before the day starts)."""
    return (
        by_date(b, daily["prev_high"]),
        by_date(b, daily["prev_low"]),
        by_date(b, daily["prev_close"]),
    )


def channel_mid(b: pd.DataFrame, n: int) -> Series:
    return (b["high"].rolling(n).max() + b["low"].rolling(n).min()) / 2


def bars_since_extreme(s: Series, n: int, highest: bool) -> Series:
    """Candles since the highest (lowest) value within the last n+1 candles;
    the most recent one wins ties."""
    best, since = s.copy(), pd.Series(0.0, index=s.index)
    for k in range(1, n + 1):
        v = s.shift(k)
        better = (v > best) if highest else (v < best)
        best, since = best.where(~better, v), since.where(~better, float(k))
    return since.where(s.rolling(n + 1).count() == n + 1)
