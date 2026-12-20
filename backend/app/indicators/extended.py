"""The engine's extended indicator library (TradingView-style), same maths.

Each function takes (bars, params, field, daily); params already hold the catalogue defaults merged
under the operand's own params (as the engine's register() does).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.indicators.core import (
    Params,
    Series,
    bars_since_extreme,
    channel_mid,
    ema,
    linreg,
    pct_rank,
    pick,
    prev_day,
    roc,
    rsi,
    source,
    stoch_of,
    true_range,
    wilder,
    wma,
    wsum,
)

Fn = Callable[[pd.DataFrame, Params, str | None, pd.DataFrame], Series]


@dataclass(frozen=True, slots=True)
class Extended:
    fn: Fn
    lookback: Callable[[Params], int]


EXTENDED_FNS: dict[str, Extended] = {}


def _reg(name: str, lookback: Callable[[Params], int]) -> Callable[[Fn], Fn]:
    def deco(fn: Fn) -> Fn:
        EXTENDED_FNS[name] = Extended(fn, lookback)
        return fn

    return deco


def _n(p: Params, key: str = "period") -> int:
    return int(p[key])


@_reg("atr_pct", lambda p: 5 * _n(p))
def atr_pct(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return wilder(true_range(b), _n(p)) / b["close"] * 100


# ---------- moving averages ----------


@_reg("wma", lambda p: _n(p))
def ind_wma(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return wma(source(b, p), _n(p))


@_reg("hma", lambda p: _n(p) + int(math.sqrt(_n(p))))
def ind_hma(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    n, src = _n(p), source(b, p)
    return wma(2 * wma(src, max(n // 2, 1)) - wma(src, n), max(int(math.sqrt(n)), 1))


@_reg("dema", lambda p: 5 * _n(p))
def ind_dema(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    e1 = ema(source(b, p), _n(p))
    return 2 * e1 - ema(e1, _n(p))


@_reg("tema", lambda p: 5 * _n(p))
def ind_tema(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    e1 = ema(source(b, p), _n(p))
    e2 = ema(e1, _n(p))
    return 3 * e1 - 3 * e2 + ema(e2, _n(p))


@_reg("kama", lambda p: _n(p) + 5 * _n(p, "slow"))
def ind_kama(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    n, src = _n(p), source(b, p)
    fast, slow = 2 / (_n(p, "fast") + 1), 2 / (_n(p, "slow") + 1)
    path = src.diff().abs().rolling(n).sum()
    er = (src - src.shift(n)).abs() / path
    sc = ((er.fillna(0) * (fast - slow) + slow) ** 2).where(er.notna() | (path == 0))
    x, c = src.to_numpy(dtype=float), sc.to_numpy(dtype=float)
    out = np.full(len(x), np.nan)
    for i in range(len(x)):
        if np.isnan(c[i]):
            continue
        prev = out[i - 1] if i and not np.isnan(out[i - 1]) else x[i]
        out[i] = prev + c[i] * (x[i] - prev)
    return pd.Series(out, index=b.index)


@_reg("zlema", lambda p: 5 * _n(p))
def ind_zlema(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    n, src = _n(p), source(b, p)
    return ema(src + (src - src.shift((n - 1) // 2)), n)


@_reg("alma", lambda p: _n(p))
def ind_alma(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    n = _n(p)
    m, s = float(p["offset"]) * (n - 1), n / float(p["sigma"])
    w = np.exp(-((np.arange(n) - m) ** 2) / (2 * s * s))
    return wsum(source(b, p), w / w.sum())


# ---------- oscillators ----------


@_reg("stoch", lambda p: _n(p) + _n(p, "smooth_k") + _n(p, "smooth_d"))
def ind_stoch(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    k = stoch_of(b["close"], b["high"], b["low"], _n(p)).rolling(_n(p, "smooth_k")).mean()
    return pick({"k": k, "d": k.rolling(_n(p, "smooth_d")).mean()}, f, "k")


@_reg(
    "stoch_rsi", lambda p: 5 * _n(p, "rsi_period") + _n(p) + _n(p, "smooth_k") + _n(p, "smooth_d")
)
def ind_stoch_rsi(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    r = rsi(source(b, p), _n(p, "rsi_period"))
    k = stoch_of(r, r, r, _n(p)).rolling(_n(p, "smooth_k")).mean()
    return pick({"k": k, "d": k.rolling(_n(p, "smooth_d")).mean()}, f, "k")


@_reg("cci", lambda p: _n(p) + 1)
def ind_cci(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    n, src = _n(p), source(b, p, "hlc3")
    ma = src.rolling(n).mean()
    md: Series = (
        sum(((src.shift(k) - ma).abs() for k in range(n)), pd.Series(0.0, index=src.index)) / n
    )
    return (src - ma) / (0.015 * md.replace(0, np.nan))


@_reg("williams_r", lambda p: _n(p))
def ind_williams_r(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return stoch_of(b["close"], b["high"], b["low"], _n(p)) - 100


@_reg("roc", lambda p: _n(p) + 1)
def ind_roc(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return roc(source(b, p), _n(p))


@_reg("cmo", lambda p: _n(p) + 1)
def ind_cmo(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    d = source(b, p).diff()
    up, down = d.clip(lower=0).rolling(_n(p)).sum(), (-d.clip(upper=0)).rolling(_n(p)).sum()
    tot = up + down
    return (100 * (up - down) / tot.replace(0, np.nan)).where(tot != 0, 0.0).where(up.notna())


@_reg("tsi", lambda p: 5 * (_n(p, "long") + _n(p, "short") + _n(p, "signal")))
def ind_tsi(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    pc = source(b, p).diff()
    num = ema(ema(pc, _n(p, "long")), _n(p, "short"))
    den = ema(ema(pc.abs(), _n(p, "long")), _n(p, "short"))
    line = 100 * num / den.replace(0, np.nan)
    return pick({"tsi": line, "signal": ema(line, _n(p, "signal"))}, f, "tsi")


@_reg("ultimate", lambda p: _n(p, "slow") + 1)
def ind_ultimate(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    pc = b["close"].shift(1)
    lo = pd.concat([b["low"], pc], axis=1).min(axis=1)
    hi = pd.concat([b["high"], pc], axis=1).max(axis=1)
    bp, tr = b["close"] - lo, hi - lo

    def avg(n: int) -> Series:
        return bp.rolling(n).sum() / tr.rolling(n).sum().replace(0, np.nan)

    return 100 * (4 * avg(_n(p, "fast")) + 2 * avg(_n(p, "mid")) + avg(_n(p, "slow"))) / 7


@_reg("awesome", lambda p: _n(p, "slow"))
def ind_awesome(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    hl2 = (b["high"] + b["low"]) / 2
    return hl2.rolling(_n(p, "fast")).mean() - hl2.rolling(_n(p, "slow")).mean()


@_reg("ppo", lambda p: 5 * _n(p, "slow") + _n(p, "signal"))
def ind_ppo(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    src = source(b, p)
    slow = ema(src, _n(p, "slow"))
    line = (ema(src, _n(p, "fast")) - slow) / slow * 100
    sig = ema(line, _n(p, "signal"))
    return pick({"line": line, "signal": sig, "hist": line - sig}, f, "line")


@_reg("dpo", lambda p: _n(p) + 1)
def ind_dpo(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    n = _n(p)
    return b["close"].shift(n // 2 + 1) - b["close"].rolling(n).mean()


@_reg("trix", lambda p: 15 * _n(p))
def ind_trix(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    n = _n(p)
    logc: Series = np.log(b["close"])
    return 10000 * ema(ema(ema(logc, n), n), n).diff()


@_reg("coppock", lambda p: max(_n(p, "long"), _n(p, "short")) + _n(p) + 1)
def ind_coppock(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    src = source(b, p)
    return wma(roc(src, _n(p, "long")) + roc(src, _n(p, "short")), _n(p))


# ---------- trend ----------


@_reg("donchian", lambda p: _n(p))
def ind_donchian(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    hi, lo = b["high"].rolling(_n(p)).max(), b["low"].rolling(_n(p)).min()
    return pick({"upper": hi, "mid": (hi + lo) / 2, "lower": lo}, f, "mid")


@_reg("keltner", lambda p: 5 * max(_n(p), _n(p, "atr_period")))
def ind_keltner(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    mid = ema(source(b, p), _n(p))
    band = float(p["multiplier"]) * wilder(true_range(b), _n(p, "atr_period"))
    return pick({"upper": mid + band, "mid": mid, "lower": mid - band}, f, "mid")


@_reg("ichimoku", lambda p: _n(p, "span_b") + _n(p, "displacement"))
def ind_ichimoku(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    tenkan, kijun = channel_mid(b, _n(p, "tenkan")), channel_mid(b, _n(p, "kijun"))
    lag = max(
        _n(p, "displacement") - 1, 0
    )  # TradingView plots the leads displacement − 1 candles ahead
    return pick(
        {
            "tenkan": tenkan,
            "kijun": kijun,
            "span_a": ((tenkan + kijun) / 2).shift(lag),
            "span_b": channel_mid(b, _n(p, "span_b")).shift(lag),
        },
        f,
        "tenkan",
    )


@_reg("psar", lambda p: 50)
def ind_psar(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    start, inc, cap = float(p["start"]), float(p["increment"]), float(p["max"])
    h, lo, c = (b[k].to_numpy(dtype=float) for k in ("high", "low", "close"))
    sar, dirn = np.full(len(b), np.nan), np.full(len(b), np.nan)
    below, ext, acc, res = True, 0.0, start, 0.0
    for i in range(1, len(b)):  # TradingView ta.sar
        first = False
        if i == 1:
            below = bool(c[1] > c[0])
            ext, res, acc, first = (
                (h[1], lo[0], start, True) if below else (lo[1], h[0], start, True)
            )
        res = res + acc * (ext - res)
        if below and res > lo[i]:
            first, below, res, ext, acc = True, False, max(h[i], ext), lo[i], start
        elif not below and res < h[i]:
            first, below, res, ext, acc = True, True, min(lo[i], ext), h[i], start
        if not first:
            if below and h[i] > ext:
                ext, acc = h[i], min(acc + inc, cap)
            elif not below and lo[i] < ext:
                ext, acc = lo[i], min(acc + inc, cap)
        if below:
            res = min(res, lo[i - 1], lo[i - 2]) if i > 1 else min(res, lo[i - 1])
        else:
            res = max(res, h[i - 1], h[i - 2]) if i > 1 else max(res, h[i - 1])
        sar[i], dirn[i] = res, 1.0 if below else -1.0
    return pick(
        {"value": pd.Series(sar, index=b.index), "direction": pd.Series(dirn, index=b.index)},
        f,
        "value",
    )


@_reg("aroon", lambda p: _n(p) + 1)
def ind_aroon(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    n = _n(p)
    up = 100 * (n - bars_since_extreme(b["high"], n, True)) / n
    down = 100 * (n - bars_since_extreme(b["low"], n, False)) / n
    return pick({"up": up, "down": down, "osc": up - down}, f, "osc")


@_reg("vortex", lambda p: _n(p) + 1)
def ind_vortex(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    n = _n(p)
    tr = true_range(b).where(b["close"].shift(1).notna()).rolling(n).sum()
    vp = (b["high"] - b["low"].shift(1)).abs().rolling(n).sum()
    vm = (b["low"] - b["high"].shift(1)).abs().rolling(n).sum()
    return pick({"plus": vp / tr, "minus": vm / tr}, f, "plus")


@_reg("linreg", lambda p: _n(p))
def ind_linreg(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    value, slope = linreg(source(b, p), _n(p))
    return pick({"value": value, "slope": slope}, f, "value")


@_reg("heikin_ashi", lambda p: 20)
def ind_heikin_ashi(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    close = (b["open"] + b["high"] + b["low"] + b["close"]) / 4
    seed = close.shift(1)
    seed.iloc[:1] = (b["open"].iloc[:1] + b["close"].iloc[:1]) / 2
    opn = seed.ewm(alpha=0.5, adjust=False).mean()  # (previous HA open + previous HA close) / 2
    high = pd.concat([b["high"], opn, close], axis=1).max(axis=1)
    low = pd.concat([b["low"], opn, close], axis=1).min(axis=1)
    return pick({"open": opn, "high": high, "low": low, "close": close}, f, "close")


@_reg("highest", lambda p: _n(p))
def ind_highest(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return source(b, p, "high").rolling(_n(p)).max()


@_reg("lowest", lambda p: _n(p))
def ind_lowest(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return source(b, p, "low").rolling(_n(p)).min()


@_reg("ema_slope", lambda p: 5 * _n(p) + _n(p, "bars"))
def ind_ema_slope(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    e = ema(source(b, p), _n(p))
    return (e / e.shift(_n(p, "bars")) - 1) * 100


@_reg("ma_distance", lambda p: 5 * _n(p))
def ind_ma_distance(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    c = b["close"]
    kind = str(p["kind"]).lower()
    if kind not in ("ema", "sma"):
        raise ValueError(f"ma_distance kind must be ema or sma, not {kind!r}")
    ma = ema(c, _n(p)) if kind == "ema" else c.rolling(_n(p)).mean()
    return (c - ma) / ma * 100


# ---------- regime ----------


@_reg("choppiness", lambda p: _n(p) + 1)
def ind_choppiness(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    n = _n(p)
    rng = b["high"].rolling(n).max() - b["low"].rolling(n).min()
    ratio: Series = np.log10(true_range(b).rolling(n).sum() / rng.replace(0, np.nan))
    return 100 * ratio / math.log10(n)


@_reg("efficiency_ratio", lambda p: _n(p) + 1)
def ind_efficiency_ratio(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    src, n = source(b, p), _n(p)
    path = src.diff().abs().rolling(n).sum()
    return (
        ((src - src.shift(n)).abs() / path.replace(0, np.nan))
        .where(path != 0, 0.0)
        .where(path.notna())
    )


@_reg("pct_b", lambda p: _n(p))
def ind_pct_b(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    src, n = source(b, p), _n(p)
    mid, sd = src.rolling(n).mean(), src.rolling(n).std(ddof=0)
    lower, width = mid - float(p["std"]) * sd, 2 * float(p["std"]) * sd
    return (src - lower) / width.replace(0, np.nan)


@_reg("squeeze", lambda p: 2 * _n(p))
def ind_squeeze(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    n, c = _n(p), b["close"]
    mid, sd = c.rolling(n).mean(), c.rolling(n).std(ddof=0)
    kc = float(p["kc_mult"]) * true_range(b).rolling(n).mean()
    bb = float(p["bb_mult"]) * sd
    on = (bb < kc).astype(float).where(kc.notna() & sd.notna())
    mom, _ = linreg(c - (channel_mid(b, n) + mid) / 2, n)
    return pick({"on": on, "momentum": mom}, f, "on")


@_reg("hv_percentile", lambda p: _n(p) + _n(p, "lookback") + 2)
def ind_hv_percentile(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    logc: Series = np.log(b["close"])
    return pct_rank(logc.diff().rolling(_n(p)).std(), _n(p, "lookback"))


@_reg("percent_rank", lambda p: _n(p) + 1)
def ind_percent_rank(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return pct_rank(source(b, p), _n(p))


@_reg("zscore", lambda p: _n(p))
def ind_zscore(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    src, n = source(b, p), _n(p)
    return (src - src.rolling(n).mean()) / src.rolling(n).std(ddof=0).replace(0, np.nan)


@_reg("range_pct", lambda p: _n(p))
def ind_range_pct(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    return ((b["high"] - b["low"]) / b["close"] * 100).rolling(_n(p)).mean()


# ---------- levels (previous day's high / low / close) ----------


@_reg("pivots", lambda p: 2)
def ind_pivots(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    h, lo, c = prev_day(b, daily)
    pp = (h + lo + c) / 3
    return pick(
        {
            "p": pp,
            "r1": 2 * pp - lo,
            "r2": pp + (h - lo),
            "r3": h + 2 * (pp - lo),
            "s1": 2 * pp - h,
            "s2": pp - (h - lo),
            "s3": lo - 2 * (h - pp),
        },
        f,
        "p",
    )


@_reg("camarilla", lambda p: 2)
def ind_camarilla(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    h, lo, c = prev_day(b, daily)
    rng = (h - lo) * 1.1
    out: dict[str, Series] = {}
    for k, div in ((1, 12), (2, 6), (3, 4), (4, 2)):
        out[f"r{k}"], out[f"s{k}"] = c + rng / div, c - rng / div
    return pick(out, f, "r3")


@_reg("cpr", lambda p: 2)
def ind_cpr(b: pd.DataFrame, p: Params, f: str | None, daily: pd.DataFrame) -> Series:
    h, lo, c = prev_day(b, daily)
    pivot, mid = (h + lo + c) / 3, (h + lo) / 2
    other = 2 * pivot - mid
    tc = pd.concat([mid, other], axis=1).max(axis=1, skipna=False)
    bc = pd.concat([mid, other], axis=1).min(axis=1, skipna=False)
    return pick(
        {"pivot": pivot, "bc": bc, "tc": tc, "width_pct": (tc - bc) / pivot * 100}, f, "pivot"
    )
