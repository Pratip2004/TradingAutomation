"""Paper fill model (CLAUDE.md §6.9).

- MARKET: the broker converts it to a LIMIT at LTP ± protection band; it fills at the best opposite
  price from depth when known, else LTP ± slippage ticks — if that's inside the band, otherwise it
  rests as a LIMIT at the band price.
- LIMIT: marketable on arrival → fills at the market fill price capped by the limit. Resting →
  fills at the limit once LTP trades through it by `trade_through_ticks` (0 = touching is enough).
- Partial fills aren't simulated.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from app.core.enums import Side


@dataclass(frozen=True, slots=True)
class Quote:
    ltp: Decimal
    ts: datetime
    bid: Decimal | None = None
    ask: Decimal | None = None


@dataclass(frozen=True, slots=True)
class FillConfig:
    slippage_ticks: int = 1
    trade_through_ticks: int = 0
    market_protection_pct: Decimal = Decimal(2)


def _to_tick(price: Decimal, tick: Decimal, up: bool) -> Decimal:
    steps = (price / tick).quantize(Decimal(1), rounding=ROUND_CEILING if up else ROUND_FLOOR)
    return max(steps * tick, tick).quantize(tick)


class FillModel:
    def __init__(self, config: FillConfig | None = None) -> None:
        self.cfg = config or FillConfig()

    def market_price(self, side: Side, q: Quote, tick: Decimal) -> Decimal:
        """Where an aggressive order trades now."""
        if side is Side.BUY:
            if q.ask is not None and q.ask > 0:
                return q.ask
            return _to_tick(q.ltp + self.cfg.slippage_ticks * tick, tick, up=True)
        if q.bid is not None and q.bid > 0:
            return q.bid
        return _to_tick(q.ltp - self.cfg.slippage_ticks * tick, tick, up=False)

    def protection_limit(self, side: Side, q: Quote, tick: Decimal) -> Decimal:
        """The LIMIT price a MARKET order is converted to."""
        band = q.ltp * self.cfg.market_protection_pct / 100
        if side is Side.BUY:
            return _to_tick(q.ltp + band, tick, up=False)
        return _to_tick(q.ltp - band, tick, up=True)

    def marketable_fill(
        self, side: Side, limit: Decimal, q: Quote, tick: Decimal
    ) -> Decimal | None:
        """Fill price for a LIMIT that can trade against the market now, else None."""
        px = self.market_price(side, q, tick)
        if side is Side.BUY:
            touch = q.ask if (q.ask is not None and q.ask > 0) else q.ltp
            return min(px, limit) if touch <= limit else None
        touch = q.bid if (q.bid is not None and q.bid > 0) else q.ltp
        return max(px, limit) if touch >= limit else None

    def resting_fill(
        self, side: Side, limit: Decimal, ltp: Decimal, tick: Decimal
    ) -> Decimal | None:
        """A resting LIMIT fills at its price once LTP trades through it."""
        through = self.cfg.trade_through_ticks * tick
        if side is Side.BUY:
            return limit if ltp <= limit - through else None
        return limit if ltp >= limit + through else None
