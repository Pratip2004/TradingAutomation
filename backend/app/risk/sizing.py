"""Position sizing (§6.6 rule 3): how many strategy lots an entry takes.

A *strategy lot* is the spec's leg set at `lots = 1` (each leg its own `lots` × lot size). Modes:
- fixed_lots: the spec's `lots`.
- risk_pct: capital × min(risk_pct, the account's per-trade ceiling) ÷ the ₹ lost at the stop
  per strategy lot. Needs a stop that scales with size (pct or points; a ₹ stop is a fixed ₹
  amount whatever the size, so it can't size a position — rejected at compile time).
- capital_pct: capital × capital_pct ÷ the margin one strategy lot blocks (hedge-aware basket).
The result is capped so no leg's order exceeds the lots-per-order limit; 0 lots → no entry.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from app.strategy.schema import StrategySpec

HUNDRED = Decimal(100)


@dataclass(frozen=True)
class SizingInputs:
    capital: Decimal  # the deployment's capital allocation
    risk_per_lot: Decimal | None  # ₹ lost at the stop per strategy lot (None: no sizing stop)
    margin_per_lot: Decimal | None  # ₹ margin per strategy lot (None: not available)
    max_leg_lots: int  # the largest leg's `lots` in the spec (per strategy lot)
    max_lots_per_order: int
    risk_pct_ceiling: Decimal


@dataclass(frozen=True)
class SizingResult:
    lots: int
    reason: str | None = None  # why 0 lots (or why it was capped)

    @property
    def ok(self) -> bool:
        return self.lots > 0


def size_lots(spec: StrategySpec, x: SizingInputs) -> SizingResult:
    s = spec.sizing
    if s.mode == "fixed_lots":
        return SizingResult(spec.lots)
    if s.mode == "risk_pct":
        assert s.risk_pct is not None
        pct = min(Decimal(str(s.risk_pct)), x.risk_pct_ceiling)
        budget = x.capital * pct / HUNDRED
        per = x.risk_per_lot
        what = f"risk {pct}% of ₹{x.capital:,.0f} = ₹{budget:,.2f}"
        if per is None or per <= 0:
            return SizingResult(0, "risk_pct sizing: no stop distance to size against")
    else:
        assert s.capital_pct is not None
        budget = x.capital * Decimal(str(s.capital_pct)) / HUNDRED
        per = x.margin_per_lot
        what = f"{s.capital_pct}% of ₹{x.capital:,.0f} = ₹{budget:,.2f}"
        if per is None or per <= 0:
            return SizingResult(0, "capital_pct sizing: margin per lot unavailable")
    n = int((budget / per).to_integral_value(rounding=ROUND_FLOOR))
    if n <= 0:
        return SizingResult(0, f"sizing gives 0 lots: {what} < ₹{per:,.2f} per lot")
    cap = max(x.max_lots_per_order // max(x.max_leg_lots, 1), 0)
    if n > cap:
        if cap <= 0:
            return SizingResult(0, "a single strategy lot exceeds the lots-per-order limit")
        return SizingResult(cap, f"capped from {n} to {cap} by the lots-per-order limit")
    return SizingResult(n)
