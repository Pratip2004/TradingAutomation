"""Condition evaluation — semantics identical to the engine's signals.Evaluator.

Every operand is computed on candles of its own timeframe and indexed by candle **close** time; an
operand on another timeframe is aligned to the base timeframe with an as-of join (its latest
*closed* candle), so there is no look-ahead. The live runtime keeps a bounded rolling window of
bars per timeframe and re-evaluates on each base candle close, reading the last value (`latest`),
which is the same computation the backtest does over full history (warm-up per
`compute.lookback_bars`).

Bars are provided by the caller (`frames`): intraday timeframes from the CandleBuilder/backfill,
`1d` from REST daily candles shaped like compute.resample() output (close_time = that day's session
close).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import cast

import numpy as np
import pandas as pd

from app.indicators.compute import DAILY_TFS, compute, daily_from_bars
from app.indicators.core import Series
from app.strategy.schema import Condition, Group, Operand, Rule

BoolSeries = pd.Series  # boolean series on base close times (pandas-stubs has no clean bool alias)


def daily_from_daily_bars(b: pd.DataFrame) -> pd.DataFrame:
    """The `daily` frame indicators expect, from 1d candles (prev_* = previous candle)."""
    d = b.set_index("date")[["open", "high", "low", "close"]].copy()
    d["prev_high"], d["prev_low"], d["prev_close"] = (
        d["high"].shift(1),
        d["low"].shift(1),
        d["close"].shift(1),
    )
    return d


class ConditionEvaluator:
    """Evaluates conditions on the base timeframe's candles, indexed by close time."""

    def __init__(
        self,
        base_tf: str,
        frames: Mapping[str, pd.DataFrame],
        *,
        daily: pd.DataFrame | None = None,
        dte: Mapping[date, int] | None = None,
    ) -> None:
        if base_tf not in frames:
            raise ValueError(f"no bars for the base timeframe {base_tf}")
        self.base_tf = base_tf
        self.frames = frames
        self.base = frames[base_tf]
        self.base_close = pd.DatetimeIndex(self.base["close_time"].to_numpy())
        # `daily` for prev_day/hv/…: by default from the intraday bars (the engine uses its
        # 1-minute data); pass the REST daily frame for history beyond the intraday window.
        self.daily = daily if daily is not None else daily_from_bars(self.base)
        self.dte = dte or {}
        self._cache: dict[str, Series] = {}

    # ---------- operands ----------

    def _raw(self, op: Operand, b: pd.DataFrame, tf: str) -> Series:
        if op.ind == "weekday":
            return pd.Series([float(d.weekday()) for d in b["date"]], index=b.index)
        if op.ind == "dte":
            return pd.Series([float(self.dte.get(d, np.nan)) for d in b["date"]], index=b.index)
        daily = daily_from_daily_bars(b) if tf in DAILY_TFS else self.daily
        return compute(op.ind, b, dict(op.params), op.field, daily)

    def operand(self, op: Operand) -> Series:
        """Operand on base close times, from its own timeframe's latest closed candle."""
        key = op.model_dump_json()
        if key in self._cache:
            return self._cache[key]
        tf = op.tf or self.base_tf
        if tf not in self.frames:
            raise ValueError(f"no bars for timeframe {tf} (operand {op.ind})")
        b = self.frames[tf]
        raw = self._raw(op, b, tf)
        if op.shift:
            raw = raw.shift(op.shift)
        raw = raw * op.mul + op.add
        values = pd.Series(
            raw.to_numpy(dtype=float), index=pd.DatetimeIndex(b["close_time"].to_numpy())
        )
        if tf != self.base_tf:
            values = values.sort_index()
            aligned = pd.merge_asof(
                pd.DataFrame({"t": self.base_close}),
                pd.DataFrame({"t": values.index, "v": values.to_numpy()}),
                on="t",
                direction="backward",
            )["v"].to_numpy()
            values = pd.Series(aligned, index=self.base_close)
        self._cache[key] = values
        return values

    # ---------- conditions ----------

    def evaluate(self, cond: Condition) -> BoolSeries:
        """Boolean series on base close times."""
        if isinstance(cond, Group):
            items = cond.all if cond.all is not None else (cond.any or [])
            parts = [self.evaluate(c) for c in items]
            if cond.any and cond.min:  # vote: at least `min` of the conditions
                votes = sum((p.astype(int) for p in parts), pd.Series(0, index=self.base_close))
                return votes >= cond.min
            out = parts[0]
            for p in parts[1:]:
                out = (out & p) if cond.all else (out | p)
            return out
        return self._rule(cond)

    def _rule(self, r: Rule) -> BoolSeries:
        left, right = self.operand(r.left), self.operand(r.right)
        valid = left.notna() & right.notna()
        if r.op in ("crosses_above", "crosses_below"):
            above = (left > right) & valid
            first = bool(above.iloc[0]) if len(above) else False
            prev = above.shift(1, fill_value=first)
            prev_valid = valid.shift(1, fill_value=False)
            if r.op == "crosses_above":
                return above & ~prev & prev_valid
            return cast(BoolSeries, ~above & prev & valid)
        diff = (left - right).abs()
        cmp = {
            ">": left > right,
            "<": left < right,
            ">=": left >= right,
            "<=": left <= right,
            "==": diff < 1e-9,
            "!=": diff >= 1e-9,
        }[r.op]
        return cast(BoolSeries, cmp & valid)

    def latest(self, cond: Condition) -> bool:
        """The condition's value at the most recent base candle close."""
        s = self.evaluate(cond)
        return bool(s.iloc[-1]) if len(s) else False

    def hits(self, cond: Condition) -> list[pd.Timestamp]:
        """Close times at which the condition is true."""
        s = self.evaluate(cond)
        return [pd.Timestamp(t) for t in s.index[s.to_numpy(dtype=bool)]]

    def operand_latest(self, op: Operand) -> float | None:
        v = self.operand(op)
        x = float(v.iloc[-1]) if len(v) else float("nan")
        return None if np.isnan(x) else x
