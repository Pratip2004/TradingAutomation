"""Strategy spec → executable plan, validated at save time (not at runtime).

compile_spec() rejects anything validate_spec() or runtime_support() rejects, and works out what
the runtime needs before it can arm: the conditions by role, which timeframes to build bars for,
how many bars of each to warm up, and how many daily candles to fetch for daily-based operands.
Instrument resolvability (underlying in the instruments master) is checked by the caller that has
the instruments service (`check_resolvable`), so this module stays pure.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import time

from app.core.calendar import (
    MCX_INTRADAY_CUTOFF,
    MCX_INTRADAY_CUTOFF_US_DST,
    MCX_OPEN,
    NSE_INTRADAY_CUTOFF,
    NSE_OPEN,
)
from app.indicators.compute import DAILY_TFS, lookback_bars, lookback_days
from app.strategy.schema import (
    Condition,
    Operand,
    StrategySpec,
    entry_times,
    iter_operands,
    runtime_support,
    validate_spec,
)

# Extra bars on top of each indicator's settle estimate (cheap insurance for EMA tails).
WARMUP_PAD = 10
MIN_INTRADAY_BARS = 2

ConditionRole = (
    str  # signal | bullish | bearish | filter | exit_signal | exit_bullish | exit_bearish
)


class CompileError(ValueError):
    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass(frozen=True, slots=True)
class CompiledStrategy:
    spec: StrategySpec
    base_tf: str
    conditions: dict[ConditionRole, Condition]
    warmup_bars: dict[str, int]  # intraday timeframe → bars needed before arming
    daily_bars: int  # 1d candles needed (daily operands, prev_day/hv/pivots, underlying ATR stop)
    session_open: time  # intraday bucket anchor (NSE 09:15, MCX 09:00)
    entry_times: tuple[time, ...]
    window_start: time
    last_entry: time
    square_off: time
    eval_every: str
    warnings: list[str] = field(default_factory=list)

    @property
    def timeframes(self) -> list[str]:
        return sorted(self.warmup_bars, key=_tf_minutes)

    @property
    def is_signal_entry(self) -> bool:
        return self.spec.schedule.entry.type == "signal"


def _tf_minutes(tf: str) -> int:
    return int(tf[:-1]) if tf.endswith("m") else 10**6


def _hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def _conditions(spec: StrategySpec) -> dict[ConditionRole, Condition]:
    e, x = spec.schedule.entry, spec.exits
    roles: dict[ConditionRole, Condition | None] = {
        "signal": e.signal,
        "bullish": e.bullish,
        "bearish": e.bearish,
        "filter": e.filter,
        "exit_signal": x.exit_signal,
        "exit_bullish": x.exit_bullish,
        "exit_bearish": x.exit_bearish,
    }
    return {k: v for k, v in roles.items() if v is not None}


def _warmups(
    spec: StrategySpec, conds: dict[ConditionRole, Condition]
) -> tuple[dict[str, int], int]:
    base = spec.timeframe
    intraday: dict[str, int] = {}
    daily = 0

    def need(tf: str, bars: int) -> None:
        nonlocal daily
        if tf in DAILY_TFS:
            daily = max(daily, bars)
        else:
            intraday[tf] = max(intraday.get(tf, MIN_INTRADAY_BARS), bars)

    if base not in DAILY_TFS:
        need(base, MIN_INTRADAY_BARS)
    for cond in conds.values():
        for op in iter_operands(cond):
            _operand_warmup(op, base, need)
            daily = max(daily, lookback_days(op.ind, dict(op.params)))
    us = spec.exits.underlying_stop
    if us is not None and us.atr_mult is not None:
        need(us.tf, 5 * us.atr_period + 1)
    if spec.exits.underlying_stop is not None and base in DAILY_TFS:
        need(base, MIN_INTRADAY_BARS)
    padded = {tf: n + WARMUP_PAD for tf, n in intraday.items()}
    return padded, (daily + WARMUP_PAD if daily else 0)


def _operand_warmup(op: Operand, base: str, need: Callable[[str, int], None]) -> None:
    tf = op.tf or base
    if op.ind in ("weekday", "dte", "value"):
        need(tf, MIN_INTRADAY_BARS)
        return
    if op.ind == "hv":  # day-based: covered by lookback_days
        need(tf, MIN_INTRADAY_BARS)
        return
    need(tf, lookback_bars(op.ind, dict(op.params), op.shift))


def _square_off_checks(spec: StrategySpec, sq: time) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if spec.exchange == "MCX":
        if sq >= MCX_INTRADAY_CUTOFF:
            errors.append(f"MCX square-off {sq:%H:%M} must be before the broker cutoff 23:45.")
        elif sq > MCX_INTRADAY_CUTOFF_US_DST:
            warnings.append(
                f"During US DST the MCX cutoff is 23:20; square-off {sq:%H:%M} will be pulled in "
                "to 23:10 on those days (16:40 on days without an evening session)."
            )
    else:
        if sq >= NSE_INTRADAY_CUTOFF:
            errors.append(f"Square-off {sq:%H:%M} must be before the broker cutoff 15:20.")
    return errors, warnings


def compile_spec(spec: StrategySpec) -> CompiledStrategy:
    errors, warnings = validate_spec(spec)
    errors = errors + runtime_support(spec)
    sq = _hhmm(spec.exits.square_off)
    sq_err, sq_warn = _square_off_checks(spec, sq)
    errors += sq_err
    warnings = warnings + sq_warn
    if spec.timeframe in DAILY_TFS and spec.schedule.entry.type == "signal":
        errors.append("Intraday strategies need an intraday timeframe for signal entries.")
    if errors:
        raise CompileError(errors)

    conds = _conditions(spec)
    warmup, daily = _warmups(spec, conds)
    e = spec.schedule.entry
    session_open = MCX_OPEN if spec.exchange == "MCX" else NSE_OPEN
    return CompiledStrategy(
        spec=spec,
        base_tf=spec.timeframe,
        conditions=conds,
        warmup_bars=warmup,
        daily_bars=daily,
        session_open=session_open,
        entry_times=tuple(_hhmm(t) for t in entry_times(e)) if e.type == "time" else (),
        window_start=_hhmm(e.window_start),
        last_entry=_hhmm(e.last_entry),
        square_off=sq,
        eval_every=spec.exits.evaluation.every,
        warnings=warnings,
    )


def check_resolvable(
    spec: StrategySpec, is_known_underlying: Callable[[str, str], bool]
) -> list[str]:
    """Errors if the underlying can't be found in the instruments master for its exchange."""
    if is_known_underlying(spec.underlying, spec.exchange):
        return []
    return [f"Underlying {spec.underlying!r} isn't in the {spec.exchange} instruments master."]
