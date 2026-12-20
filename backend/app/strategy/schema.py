"""IndAlgo strategy spec = the engine's StrategySpec v1 + IndAlgo extensions (CLAUDE.md §7).

Engine field names and semantics are kept verbatim (engine `app/strategy/spec.py` @21b07af) so the
translator to the engine is a copy that strips extensions. IndAlgo-only parts are marked "IndAlgo".

validate_spec() returns (errors, warnings) like the engine's, plus IndAlgo checks.
runtime_support() lists what the Phase 3 paper/live runtime can't run yet (compile-time rejection).
"""

from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.indicators.catalog import CATALOG, RUNTIME_UNSUPPORTED

HHMM = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
Timeframe = Literal["1m", "3m", "5m", "10m", "15m", "30m", "60m", "1d", "1w"]
TF_MINUTES: dict[str, int] = {
    "1m": 1, "3m": 3, "5m": 5, "10m": 10, "15m": 15, "30m": 30, "60m": 60, "1d": 375, "1w": 1875,
}  # fmt: skip
DAILY_TFS = ("1d", "1w")
ENGINE_UNDERLYINGS = ("NIFTY", "SENSEX")


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------- Conditions ----------


class Operand(_M):
    """indicator(shift candles ago) × mul + add, on timeframe `tf` (default: the strategy's)."""

    ind: str
    params: dict[str, float | int | str] = Field(default_factory=dict)
    field: str | None = None
    tf: Timeframe | None = None
    shift: int = Field(0, ge=0, le=500)
    mul: float = 1.0
    add: float = 0.0

    @field_validator("ind")
    @classmethod
    def _known(cls, v: str) -> str:
        if v not in CATALOG:
            raise ValueError(f"unknown indicator {v!r}")
        return v

    @model_validator(mode="after")
    def _field(self) -> Operand:
        d = CATALOG[self.ind]
        if self.field and d.fields and self.field not in d.fields:
            raise ValueError(
                f"{self.ind} has no field {self.field!r} (use one of {', '.join(d.fields)})"
            )
        return self


class Rule(_M):
    left: Operand
    op: Literal[">", "<", ">=", "<=", "==", "!=", "crosses_above", "crosses_below"]
    right: Operand


class Group(_M):
    """all: every condition · any: at least one; with `min`, at least `min` of the `any` list."""

    all: list[Union[Group, Rule]] | None = None  # noqa: UP007 (recursive union)
    any: list[Union[Group, Rule]] | None = None  # noqa: UP007
    min: int | None = Field(None, ge=1)

    @model_validator(mode="after")
    def _one_kind(self) -> Group:
        if (self.all is None) == (self.any is None):
            raise ValueError("a condition group needs exactly one of 'all' or 'any'")
        if not (self.all or self.any):
            raise ValueError("a condition group can't be empty")
        if self.min is not None and (self.any is None or self.min > len(self.any)):
            raise ValueError("'min' goes with 'any' and can't exceed its number of conditions")
        return self


Condition = Union[Group, Rule]  # noqa: UP007


# ---------- Schedule ----------


class Entry(_M):
    type: Literal["time", "signal"] = "time"
    time: HHMM = "09:20"
    times: list[HHMM] | None = Field(None, max_length=20)
    prev_day: bool = False
    signal: Condition | None = None
    bullish: Condition | None = None
    bearish: Condition | None = None
    filter: Condition | None = None
    window_start: HHMM = "09:15"
    last_entry: HHMM = "15:00"
    next_day_time: HHMM = "09:20"


class Schedule(_M):
    weekdays: list[int] | None = None  # 0 = Mon … 4 = Fri
    dte: list[int] | None = None
    entry: Entry = Field(default_factory=Entry)
    max_trades_per_day: int = Field(1, ge=1, le=50)
    reentry_after_stop: int = Field(0, ge=0, le=10)


# ---------- Legs ----------


class StrikeSel(_M):
    by: Literal["atm_offset", "points", "pct_otm", "premium", "delta"] = "atm_offset"
    value: float = 0


class ExpirySel(_M):
    by: Literal["weekly", "monthly"] = "weekly"
    n: int = Field(0, ge=0, le=3)
    skip_expiry_day: bool = False
    min_days: int = Field(0, ge=0, le=40)


class Level(_M):
    """pct = % of premium (position: net premium; leg: its own) · rupees = ₹ on the position ·
    points = premium points (× quantity)."""

    unit: Literal["pct", "rupees", "points"] = "pct"
    value: float = Field(gt=0)


class LegExits(_M):
    target: Level | None = None
    stop: Level | None = None


class Trailing(_M):
    activate: Level
    trail: Level


class LegReentry(_M):
    """IndAlgo: after this leg's stop, re-enter it (same strike or re-resolved strike)."""

    mode: Literal["same_strike", "new_strike"] = "same_strike"
    max: int = Field(1, ge=1, le=10)


class Leg(_M):
    id: str = Field(min_length=1, max_length=20)
    action: Literal["buy", "sell"]
    instrument: Literal["CE", "PE", "FUT"]
    strike: StrikeSel = Field(default_factory=StrikeSel)
    expiry: ExpirySel = Field(default_factory=ExpirySel)
    lots: int = Field(1, ge=1, le=100)
    exits: LegExits | None = None
    trail: Trailing | None = None  # IndAlgo: per-leg trailing stop
    reentry: LegReentry | None = None  # IndAlgo


class Position(_M):
    legs: list[Leg] | None = None
    bullish: list[Leg] | None = None
    bearish: list[Leg] | None = None
    bearish_mirror: bool = False


# ---------- Exits ----------


class CombinedExits(_M):
    target: Level | None = None
    stop: Level | None = None
    trailing: Trailing | None = None


class PerLegExits(_M):
    target: Level | None = None
    stop: Level | None = None
    on_stop: Literal["keep_others", "exit_all", "others_to_cost"] = "keep_others"


class Evaluation(_M):
    mode: Literal["intrabar", "close"] = "intrabar"
    every: Timeframe = "5m"


class UnderlyingStop(_M):
    atr_mult: float | None = Field(2.0, gt=0)
    atr_period: int = Field(14, ge=2, le=100)
    tf: Timeframe = "1d"
    points: float | None = Field(None, gt=0)
    trail: bool = False
    target_mult: float | None = Field(None, gt=0)


class Exits(_M):
    evaluation: Evaluation = Field(default_factory=Evaluation)
    pnl_basis: Literal["gross", "net"] = "gross"
    combined: CombinedExits = Field(default_factory=CombinedExits)
    per_leg: PerLegExits | None = None
    dte_overrides: dict[int, CombinedExits] = Field(default_factory=dict)
    square_off: HHMM = "15:15"
    spot_move_points: float | None = Field(None, gt=0)
    exit_signal: Condition | None = None
    exit_bullish: Condition | None = None
    exit_bearish: Condition | None = None
    exit_on_opposite_signal: bool = False
    underlying_stop: UnderlyingStop | None = None


# ---------- Risk, costs, holding ----------


class Risk(_M):
    max_loss_per_day: float | None = Field(None, gt=0)


class Costs(_M):
    brokerage_per_order: float = Field(10.0, ge=0)  # INDstocks: ₹10 flat per executed order
    slippage_points: float = Field(0.5, ge=0)
    fut_slippage_points: float = Field(1.0, ge=0)
    taxes: bool = True


class Holding(_M):
    mode: Literal["intraday", "swing"] = "intraday"
    max_days: int = Field(5, ge=1, le=30)
    exit_time: HHMM = "15:20"
    exit_before_expiry: int = Field(0, ge=0, le=10)
    check: Timeframe = "15m"


# ---------- IndAlgo: execution & sizing ----------


class Chase(_M):
    ticks: int = Field(2, ge=0, le=50)
    max_modifications: int = Field(5, ge=0, le=24)  # broker cap: 25 modifications per order
    interval_s: float = Field(3.0, ge=0.5, le=60)
    then: Literal["MARKET", "CANCEL"] = "MARKET"


class Execution(_M):
    entry_order: Literal["MARKET", "LIMIT", "LIMIT_CHASE"] = "LIMIT_CHASE"
    exit_order: Literal["MARKET", "LIMIT_CHASE"] = "LIMIT_CHASE"
    chase: Chase = Field(default_factory=Chase)
    exit_execution: Literal["engine", "broker_gtt"] = "engine"
    product: Literal["INTRADAY", "MARGIN"] = "INTRADAY"
    hedge_first: bool = True  # buy legs before sell legs on entry; sell legs closed first on exit


class Sizing(_M):
    mode: Literal["fixed_lots", "risk_pct", "capital_pct"] = "fixed_lots"
    risk_pct: float | None = Field(None, gt=0, le=10)
    capital_pct: float | None = Field(None, gt=0, le=100)


# ---------- Spec ----------


class StrategySpec(_M):
    spec_version: Literal[1] = 1
    name: str = Field("Untitled strategy", min_length=1, max_length=120)
    description: str = ""
    underlying: str = Field("NIFTY", min_length=1, max_length=40)
    exchange: Literal["NSE", "BSE", "MCX"] = "NSE"  # IndAlgo
    price_source: Literal["spot", "futures"] = "spot"  # IndAlgo
    timeframe: Timeframe = "5m"
    lots: int = Field(1, ge=1, le=100)
    lot_size: int | None = Field(None, ge=1)
    schedule: Schedule = Field(default_factory=Schedule)
    position: Position
    exits: Exits = Field(default_factory=Exits)
    risk: Risk = Field(default_factory=Risk)
    costs: Costs = Field(default_factory=Costs)
    holding: Holding = Field(default_factory=Holding)
    execution: Execution = Field(default_factory=Execution)  # IndAlgo
    sizing: Sizing = Field(default_factory=Sizing)  # IndAlgo
    tags: list[str] = Field(default_factory=list, max_length=20)  # IndAlgo

    @field_validator("underlying")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.strip().upper()

    @field_validator("schedule")
    @classmethod
    def _weekdays(cls, s: Schedule) -> Schedule:
        if s.weekdays is not None and (
            not s.weekdays or any(w not in range(5) for w in s.weekdays)
        ):
            raise ValueError("weekdays must be a non-empty list of 0 (Mon) … 4 (Fri)")
        return s


Group.model_rebuild()


# ---------- helpers (engine semantics) ----------


def mirror_leg(leg: Leg) -> Leg:
    """Bullish leg → bearish leg: CE↔PE, strike offsets flipped (FUT: buy↔sell)."""
    if leg.instrument == "FUT":
        return leg.model_copy(update={"action": "sell" if leg.action == "buy" else "buy"})
    strike = leg.strike
    if strike.by in ("atm_offset", "points"):
        strike = strike.model_copy(update={"value": -strike.value})
    return leg.model_copy(
        update={"instrument": "PE" if leg.instrument == "CE" else "CE", "strike": strike}
    )


def entry_times(e: Entry) -> list[str]:
    return sorted(e.times) if e.times else [e.time]


def legs_for(spec: StrategySpec, direction: str | None) -> list[Leg]:
    p = spec.position
    if direction == "bearish":
        return [mirror_leg(x) for x in (p.bullish or [])] if p.bearish_mirror else p.bearish or []
    if direction == "bullish":
        return p.bullish or []
    return p.legs or []


def all_legs(spec: StrategySpec) -> list[Leg]:
    p = spec.position
    return (p.legs or []) + (p.bullish or []) + (p.bearish or [])


def is_directional(spec: StrategySpec) -> bool:
    e = spec.schedule.entry
    return e.bullish is not None or e.bearish is not None


def iter_conditions(spec: StrategySpec) -> list[Condition]:
    e, x = spec.schedule.entry, spec.exits
    return [
        c
        for c in (e.signal, e.bullish, e.bearish, e.filter, x.exit_signal, x.exit_bullish,
                  x.exit_bearish)
        if c is not None
    ]  # fmt: skip


def iter_operands(cond: Condition) -> list[Operand]:
    if isinstance(cond, Rule):
        return [cond.left, cond.right]
    out: list[Operand] = []
    for c in (cond.all or []) + (cond.any or []):
        out.extend(iter_operands(c))
    return out


# ---------- validation ----------


def validate_spec(spec: StrategySpec) -> tuple[list[str], list[str]]:
    """Semantic checks on a structurally valid spec → (errors, warnings). Engine rules + IndAlgo."""
    errors: list[str] = []
    warnings: list[str] = []
    e, p, x = spec.schedule.entry, spec.position, spec.exits
    directional = is_directional(spec)
    legs = all_legs(spec)

    # --- engine rules (same wording where practical) ---
    if e.type == "signal" and e.signal is None and not directional:
        errors.append("Signal entry needs a condition (or bullish / bearish conditions).")
    if e.type == "time" and e.signal:
        warnings.append(
            "The neutral signal condition is ignored for a time-based entry (use filter)."
        )
    if directional:
        if not p.bullish and e.bullish is not None:
            errors.append("Add bullish legs (they're opened when the bullish condition is true).")
        if e.bearish is not None and not (p.bearish or (p.bearish_mirror and p.bullish)):
            errors.append("Add bearish legs, or mirror the bullish ones.")
    elif not p.legs:
        errors.append("Add at least one leg.")
    for group in (p.legs or [], p.bullish or [], p.bearish or []):
        ids = [leg.id for leg in group]
        if len(ids) != len(set(ids)):
            errors.append("Leg names must be unique.")
            break
    if any(leg.instrument == "FUT" and leg.strike.by != "atm_offset" for leg in legs):
        warnings.append("Strike selection is ignored for futures legs.")
    if any(leg.strike.by == "delta" and not 0 < leg.strike.value < 1 for leg in legs):
        errors.append("Delta strike selection needs a value between 0 and 1 (e.g. 0.25).")
    if any(leg.strike.by == "premium" and leg.strike.value <= 0 for leg in legs):
        errors.append("Premium strike selection needs a premium above 0.")
    if e.filter is not None and e.type != "time":
        warnings.append("The entry filter only applies to time-based entries.")
    if e.prev_day and e.type != "time":
        errors.append("Previous-day entries are only available for time-based entries.")
    if e.times and e.prev_day:
        errors.append("Several entry times can't be combined with a previous-day entry.")
    if e.times and len(set(e.times)) != len(e.times):
        errors.append("Entry times must be different.")
    if e.times and e.type == "time" and len(e.times) > spec.schedule.max_trades_per_day:
        warnings.append(
            f"{len(e.times)} entry times but at most {spec.schedule.max_trades_per_day} trade(s) a "
            "day: raise 'max trades per day' to use them all."
        )
    swing = spec.holding.mode == "swing"
    if e.type == "time" and not e.prev_day and not swing and max(entry_times(e)) >= x.square_off:
        errors.append("The entry time must be before the square-off time.")
    if e.last_entry > x.square_off:
        warnings.append("Entries after the square-off time can't be traded; they're skipped.")
    if not any([x.combined.target, x.combined.stop, x.combined.trailing, x.per_leg, x.dte_overrides,
                x.spot_move_points, x.exit_signal, x.exit_bullish, x.exit_bearish,
                x.exit_on_opposite_signal, x.underlying_stop,
                any(leg.exits or leg.trail for leg in legs)]):  # fmt: skip
        warnings.append("No target, stop or signal exit: every trade is held until the square-off.")
    if (x.exit_bullish or x.exit_bearish) and not directional:
        warnings.append("Bullish / bearish exit conditions only apply to directional strategies.")
    if x.exit_on_opposite_signal and not directional:
        warnings.append("'Exit on opposite signal' only applies to bullish / bearish strategies.")
    has_stop = bool(
        x.combined.stop or (x.per_leg and x.per_leg.stop) or x.combined.trailing
        or any((leg.exits and leg.exits.stop) or leg.trail for leg in legs)
        or x.underlying_stop or x.spot_move_points
    )  # fmt: skip
    if any(leg.action == "sell" for leg in legs) and not has_stop:
        warnings.append("Short legs with no stop-loss: losses aren't capped.")
    if spec.timeframe in DAILY_TFS and e.type == "signal" and not swing:
        errors.append("Signals on 1d / 1w candles are known after the close: use holding 'swing'.")

    # --- IndAlgo rules ---
    if spec.exchange == "MCX":
        if spec.price_source != "futures":
            errors.append("MCX has no spot price: set price_source to 'futures'.")
        if any(leg.instrument != "FUT" for leg in legs):
            errors.append(
                "MCX strategies trade futures legs only (MCX options aren't supported yet)."
            )
        if spec.execution.product == "INTRADAY" and x.square_off < "15:30":
            warnings.append("MCX trades until the evening: check the square-off time.")
    if any(leg.instrument == "FUT" and leg.expiry.by == "weekly" for leg in legs):
        errors.append("Futures expire monthly: use expiry 'monthly' for FUT legs.")
    for leg in legs:
        if leg.reentry and not ((leg.exits and leg.exits.stop) or leg.trail or
                                (x.per_leg and x.per_leg.stop)):  # fmt: skip
            errors.append(f"Leg {leg.id}: re-entry needs a per-leg stop (or trail) to trigger it.")
        if leg.trail and leg.trail.activate.unit != leg.trail.trail.unit:
            warnings.append(f"Leg {leg.id}: trail activate and trail use different units.")
    if spec.sizing.mode == "risk_pct":
        if spec.sizing.risk_pct is None:
            errors.append("Sizing 'risk_pct' needs risk_pct.")
        errors.extend(_risk_sizing_errors(spec))
    if spec.sizing.mode == "capital_pct" and spec.sizing.capital_pct is None:
        errors.append("Sizing 'capital_pct' needs capital_pct.")
    c = spec.execution.chase
    if c.max_modifications >= 25:
        errors.append("The broker allows at most 25 modifications per order.")
    return errors, warnings


def _risk_sizing_errors(spec: StrategySpec) -> list[str]:
    """risk_pct sizes against the stop: it needs one that scales with size (pct or points)."""
    x = spec.exits
    stops = [c.stop for c in (x.combined, *x.dte_overrides.values()) if c.stop is not None]
    if stops:
        if any(s.unit == "rupees" for s in stops):
            return ["Sizing 'risk_pct' can't size against a ₹ combined stop: use pct or points."]
        return []
    out: list[str] = []
    for leg in all_legs(spec):
        ex = leg.exits or x.per_leg
        if ex is None or ex.stop is None:
            out.append(
                f"Sizing 'risk_pct' needs a stop: leg {leg.id} has none (and no combined stop)."
            )
        elif ex.stop.unit == "rupees":
            out.append(f"Sizing 'risk_pct': leg {leg.id}'s ₹ stop doesn't scale with size.")
    return out


def runtime_support(spec: StrategySpec) -> list[str]:
    """What the runtime can't run yet (Phase 3). Non-empty → can't deploy (paper or live)."""
    out: list[str] = []
    if spec.holding.mode == "swing":
        out.append("Multi-day (swing) holding isn't supported by the runtime yet (intraday only).")
    if spec.schedule.entry.prev_day:
        out.append("Previous-day entries (held overnight) aren't supported yet (intraday only).")
    if spec.execution.exit_execution == "broker_gtt":
        out.append("Broker GTT exits aren't supported yet; use exit_execution 'engine'.")
    seen: set[str] = set()
    for cond in iter_conditions(spec):
        for op in iter_operands(cond):
            if op.ind in RUNTIME_UNSUPPORTED and op.ind not in seen:
                seen.add(op.ind)
                out.append(f"Indicator '{op.ind}': {RUNTIME_UNSUPPORTED[op.ind]}.")
            if op.params.get("symbol") and "symbol" not in seen:
                seen.add("symbol")
                out.append("Operands on another symbol (params.symbol) aren't supported yet.")
            if op.tf == "1w" and "1w" not in seen:
                seen.add("1w")
                out.append("Weekly (1w) operands aren't supported yet.")
    us = spec.exits.underlying_stop
    if us and us.tf == "1w":
        out.append("Weekly ATR for the underlying stop isn't supported yet.")
    return out
