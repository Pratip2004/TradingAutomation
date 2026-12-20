"""Exit levels — the engine's `_level` / `_levels` arithmetic, in Decimal.

Combined levels are ₹ of position P&L: pct = % of |net premium| (capital), rupees = ₹,
points = points × one strategy unit's ₹ per point (lot size × strategy lots × contract multiplier).
Per-leg levels become leg *prices*: pct = % of the leg's entry, rupees = ₹ / (leg qty × multiplier),
points.
Long legs: target above / stop below entry; short legs the reverse.
"""

from __future__ import annotations

from decimal import Decimal

from app.strategy.schema import CombinedExits, Level, StrategySpec, all_legs
from app.strategy.state import LegState, TradeState

HUNDRED = Decimal(100)


def level_rupees(lv: Level | None, capital: Decimal, unit_qty: Decimal | int) -> Decimal | None:
    if lv is None:
        return None
    v = Decimal(str(lv.value))
    if lv.unit == "pct":
        return v / HUNDRED * capital
    if lv.unit == "rupees":
        return v
    return v * unit_qty


def leg_offset(lv: Level, leg: LegState) -> Decimal:
    """A per-leg level as price points per unit."""
    assert leg.entry_price is not None
    v = Decimal(str(lv.value))
    if lv.unit == "pct":
        return v / HUNDRED * leg.entry_price
    if lv.unit == "rupees":
        return v / (leg.qty * leg.multiplier)
    return v


def set_trade_levels(spec: StrategySpec, trade: TradeState, unit_qty: Decimal | int) -> None:
    x = spec.exits
    combined: CombinedExits = x.dte_overrides.get(trade.dte, x.combined)
    cap = trade.capital
    trade.target = level_rupees(combined.target, cap, unit_qty)
    trade.stop = level_rupees(combined.stop, cap, unit_qty)
    if combined.trailing:
        trade.trail_activate = level_rupees(combined.trailing.activate, cap, unit_qty)
        trade.trail_by = level_rupees(combined.trailing.trail, cap, unit_qty)
    for leg in trade.legs:
        set_leg_levels(spec, leg)


def set_leg_levels(spec: StrategySpec, leg: LegState) -> None:
    spec_leg = next((lg for lg in all_legs(spec) if lg.id == leg.leg_id), None)
    ex = (spec_leg.exits if spec_leg else None) or spec.exits.per_leg
    if ex is None or leg.entry_price is None:
        return
    if ex.target is not None:
        leg.target_px = leg.entry_price + leg.side * leg_offset(ex.target, leg)
    if ex.stop is not None:
        leg.stop_px = leg.entry_price - leg.side * leg_offset(ex.stop, leg)
