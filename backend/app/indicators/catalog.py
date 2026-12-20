"""Indicator catalogue: names, fields and default params.

Mirrors the backtesting engine (`app/strategy/spec.py` BUILTIN_INDICATORS + `indicators.catalogue()`,
engine @21b07af, dumped 2026-12-20 by running the engine in its own venv). The maths lives in
`app.indicators.compute`; this module is the vocabulary used by validation and the UI.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class IndicatorDef:
    name: str
    category: str
    fields: tuple[str, ...] = ()
    params: dict[str, float | int | str] = field(default_factory=dict)
    description: str = ""
    backtestable: bool = True  # False for IndAlgo-only indicators (added in later phases)


BUILTIN: tuple[IndicatorDef, ...] = (
    IndicatorDef("price", "Price", ("open", "high", "low", "close"), {}, "Candle price field"),
    IndicatorDef("value", "Constant", (), {"value": 0}, "A constant number"),
    IndicatorDef("ema", "Moving averages", (), {"period": 20, "source": "close"}, "Exponential MA"),
    IndicatorDef("sma", "Moving averages", (), {"period": 20, "source": "close"}, "Simple MA"),
    IndicatorDef("rsi", "Oscillators", (), {"period": 14, "source": "close"}, "RSI (Wilder)"),
    IndicatorDef("vwap", "Levels", (), {}, "Session VWAP (TWAP when the instrument has no volume)"),
    IndicatorDef(
        "macd",
        "Oscillators",
        ("line", "signal", "hist"),
        {"fast": 12, "slow": 26, "signal": 9},
        "MACD",
    ),
    IndicatorDef(
        "supertrend",
        "Trend",
        ("value", "direction"),
        {"period": 10, "multiplier": 3},
        "Supertrend (direction 1 = up, -1 = down)",
    ),
    IndicatorDef(
        "bbands",
        "Volatility",
        ("upper", "mid", "lower"),
        {"period": 20, "std": 2, "source": "close"},
        "Bollinger Bands",
    ),
    IndicatorDef("atr", "Volatility", (), {"period": 14}, "Average true range (Wilder)"),
    IndicatorDef(
        "orb",
        "Levels",
        ("high", "low"),
        {"start": "09:15", "end": "09:30"},
        "Opening range high/low, known once the range ends",
    ),
    IndicatorDef(
        "prev_day", "Levels", ("high", "low", "close"), {}, "Previous day's high/low/close"
    ),
    IndicatorDef("day_open", "Levels", (), {}, "Today's open"),
    IndicatorDef("gap_pct", "Levels", (), {}, "Today's open vs previous close, %"),
    IndicatorDef(
        "chg_pct",
        "Levels",
        ("prev_close", "open"),
        {},
        "% change from previous close / today's open",
    ),
    IndicatorDef("adx", "Trend", ("adx", "plus", "minus"), {"period": 14}, "ADX / +DI / -DI"),
    IndicatorDef(
        "bb_width",
        "Volatility",
        (),
        {"period": 20, "std": 2, "source": "close"},
        "Bollinger width, %",
    ),
    IndicatorDef(
        "rv", "Volatility", (), {"period": 20}, "Realised vol of this timeframe, per day, %"
    ),
    IndicatorDef("hv", "Volatility", (), {"period": 20}, "Annualised vol of daily closes, %"),
    IndicatorDef("prev_range_pct", "Volatility", (), {}, "Previous day's range as % of its close"),
    IndicatorDef("weekday", "Calendar", (), {}, "0 = Monday … 4 = Friday"),
    IndicatorDef("dte", "Calendar", (), {}, "Trading days to the nearest weekly expiry"),
    IndicatorDef("regime", "Regime", (), {"model": "trend_vol"}, "Engine regime label (daily)"),
)

EXTENDED: tuple[IndicatorDef, ...] = (
    IndicatorDef(
        "camarilla",
        "Levels",
        ("r1", "r2", "r3", "r4", "s1", "s2", "s3", "s4"),
        {},
        "Camarilla levels from the previous day",
    ),
    IndicatorDef(
        "cpr",
        "Levels",
        ("pivot", "bc", "tc", "width_pct"),
        {},
        "Central pivot range from the previous day (tc ≥ bc) and its width as % of pivot",
    ),
    IndicatorDef(
        "pivots",
        "Levels",
        ("p", "r1", "r2", "r3", "s1", "s2", "s3"),
        {},
        "Classic floor pivots from the previous day",
    ),
    IndicatorDef(
        "alma",
        "Moving averages",
        (),
        {"period": 9, "offset": 0.85, "sigma": 6, "source": "close"},
        "Arnaud Legoux MA: Gaussian weights centred at offset",
    ),
    IndicatorDef(
        "dema",
        "Moving averages",
        (),
        {"period": 9, "source": "close"},
        "Double EMA: 2·EMA − EMA(EMA)",
    ),
    IndicatorDef(
        "hma",
        "Moving averages",
        (),
        {"period": 9, "source": "close"},
        "Hull moving average: WMA(2·WMA(n/2) − WMA(n), √n)",
    ),
    IndicatorDef(
        "kama",
        "Moving averages",
        (),
        {"period": 10, "fast": 2, "slow": 30, "source": "close"},
        "Kaufman adaptive MA: speed follows the efficiency ratio",
    ),
    IndicatorDef(
        "tema",
        "Moving averages",
        (),
        {"period": 9, "source": "close"},
        "Triple EMA: 3·EMA − 3·EMA² + EMA³",
    ),
    IndicatorDef(
        "wma",
        "Moving averages",
        (),
        {"period": 9, "source": "close"},
        "Weighted moving average (linear weights, newest heaviest)",
    ),
    IndicatorDef(
        "zlema",
        "Moving averages",
        (),
        {"period": 9, "source": "close"},
        "Zero-lag EMA: EMA of src + (src − src[(n−1)/2])",
    ),
    IndicatorDef(
        "awesome",
        "Oscillators",
        (),
        {"fast": 5, "slow": 34},
        "Awesome oscillator: SMA(hl2, 5) − SMA(hl2, 34)",
    ),
    IndicatorDef(
        "cci",
        "Oscillators",
        (),
        {"period": 20, "source": "hlc3"},
        "Commodity channel index: (src − SMA) / (0.015 × mean deviation)",
    ),
    IndicatorDef(
        "cmo",
        "Oscillators",
        (),
        {"period": 9, "source": "close"},
        "Chande momentum oscillator (−100 to 100)",
    ),
    IndicatorDef(
        "coppock",
        "Oscillators",
        (),
        {"period": 10, "long": 14, "short": 11, "source": "close"},
        "Coppock curve: WMA of ROC(long) + ROC(short)",
    ),
    IndicatorDef(
        "dpo",
        "Oscillators",
        (),
        {"period": 21},
        "Detrended price oscillator, causal: close n/2+1 candles ago − SMA ending now",
    ),
    IndicatorDef(
        "ppo",
        "Oscillators",
        ("line", "signal", "hist"),
        {"fast": 12, "slow": 26, "signal": 9, "source": "close"},
        "Percentage price oscillator: (EMA fast − EMA slow) / EMA slow, %",
    ),
    IndicatorDef(
        "roc",
        "Oscillators",
        (),
        {"period": 9, "source": "close"},
        "Rate of change over n candles, %",
    ),
    IndicatorDef(
        "stoch",
        "Oscillators",
        ("k", "d"),
        {"period": 14, "smooth_k": 1, "smooth_d": 3},
        "Stochastic %K / %D (0–100)",
    ),
    IndicatorDef(
        "stoch_rsi",
        "Oscillators",
        ("k", "d"),
        {"rsi_period": 14, "period": 14, "smooth_k": 3, "smooth_d": 3, "source": "close"},
        "Stochastic of RSI, %K / %D (0–100)",
    ),
    IndicatorDef(
        "trix",
        "Oscillators",
        (),
        {"period": 18},
        "TRIX: 10000 × 1-candle change of the triple EMA of log(close)",
    ),
    IndicatorDef(
        "tsi",
        "Oscillators",
        ("tsi", "signal"),
        {"long": 25, "short": 13, "signal": 13, "source": "close"},
        "True strength index (double-smoothed momentum, ×100) and its EMA signal",
    ),
    IndicatorDef(
        "ultimate",
        "Oscillators",
        (),
        {"fast": 7, "mid": 14, "slow": 28},
        "Ultimate oscillator: weighted buying pressure over 3 windows (0–100)",
    ),
    IndicatorDef("williams_r", "Oscillators", (), {"period": 14}, "Williams %R (−100 to 0)"),
    IndicatorDef(
        "choppiness",
        "Regime",
        (),
        {"period": 14},
        "Choppiness index: 100 = sideways, low = trending (0–100)",
    ),
    IndicatorDef(
        "efficiency_ratio",
        "Regime",
        (),
        {"period": 10, "source": "close"},
        "Kaufman efficiency ratio: net move / path length (0–1)",
    ),
    IndicatorDef(
        "hv_percentile",
        "Regime",
        (),
        {"period": 20, "lookback": 252},
        "Percentile of close-to-close volatility (n) vs its own previous `lookback` candles (0–100)",
    ),
    IndicatorDef(
        "pct_b",
        "Regime",
        (),
        {"period": 20, "std": 2, "source": "close"},
        "Bollinger %B: position within the bands (0 = lower, 1 = upper)",
    ),
    IndicatorDef(
        "percent_rank",
        "Regime",
        (),
        {"period": 100, "source": "close"},
        "% of the previous n candles at or below this one (0–100)",
    ),
    IndicatorDef(
        "range_pct",
        "Regime",
        (),
        {"period": 14},
        "Average candle range (high − low) as % of close over n candles",
    ),
    IndicatorDef(
        "squeeze",
        "Regime",
        ("on", "momentum"),
        {"period": 20, "bb_mult": 2, "kc_mult": 1.5},
        "TTM squeeze: on = Bollinger inside Keltner (1/0); momentum = linreg of close vs channel mid",
    ),
    IndicatorDef(
        "zscore",
        "Regime",
        (),
        {"period": 20, "source": "close"},
        "Z-score of source vs its n-candle mean and std",
    ),
    IndicatorDef(
        "aroon",
        "Trend",
        ("up", "down", "osc"),
        {"period": 14},
        "Aroon up / down (0–100) and oscillator (up − down)",
    ),
    IndicatorDef(
        "donchian",
        "Trend",
        ("upper", "mid", "lower"),
        {"period": 20},
        "Donchian channel: highest high / lowest low over n",
    ),
    IndicatorDef(
        "ema_slope",
        "Trend",
        (),
        {"period": 20, "bars": 5, "source": "close"},
        "% change of the EMA over the last `bars` candles",
    ),
    IndicatorDef(
        "heikin_ashi", "Trend", ("open", "high", "low", "close"), {}, "Heikin-Ashi candle"
    ),
    IndicatorDef(
        "highest",
        "Trend",
        (),
        {"period": 20, "source": "high"},
        "Highest value of source over n candles",
    ),
    IndicatorDef(
        "ichimoku",
        "Trend",
        ("tenkan", "kijun", "span_a", "span_b"),
        {"tenkan": 9, "kijun": 26, "span_b": 52, "displacement": 26},
        "Ichimoku (no Chikou): conversion, base, and the cloud as plotted at this candle",
    ),
    IndicatorDef(
        "keltner",
        "Trend",
        ("upper", "mid", "lower"),
        {"period": 20, "atr_period": 10, "multiplier": 2, "source": "close"},
        "Keltner channel: EMA ± multiplier × ATR",
    ),
    IndicatorDef(
        "linreg",
        "Trend",
        ("value", "slope"),
        {"period": 100, "source": "close"},
        "Linear regression over n candles: value at this candle and slope per candle",
    ),
    IndicatorDef(
        "lowest",
        "Trend",
        (),
        {"period": 20, "source": "low"},
        "Lowest value of source over n candles",
    ),
    IndicatorDef(
        "ma_distance",
        "Trend",
        (),
        {"period": 20, "kind": "ema"},
        "% distance of close from its EMA or SMA (kind)",
    ),
    IndicatorDef(
        "psar",
        "Trend",
        ("value", "direction"),
        {"start": 0.02, "increment": 0.02, "max": 0.2},
        "Parabolic SAR (value) and trend direction (1 up / −1 down)",
    ),
    IndicatorDef(
        "vortex", "Trend", ("plus", "minus"), {"period": 14}, "Vortex indicator VI+ / VI−"
    ),
    IndicatorDef("atr_pct", "Volatility", (), {"period": 14}, "Average true range as % of close"),
)

CATALOG: dict[str, IndicatorDef] = {d.name: d for d in (*BUILTIN, *EXTENDED)}

# Indicators the live runtime can't compute yet (need data/models not available in IndAlgo).
RUNTIME_UNSUPPORTED: dict[str, str] = {
    "regime": "the engine's regime models aren't ported yet",
}
