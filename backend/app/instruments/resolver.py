"""Expiry and strike selection for strategy legs — the backtesting engine's rules on live data.

Expiry (engine `_expiry`): pool = monthly expiries for `by: monthly` or futures, else every option
expiry; drop today's expiry if `skip_expiry_day`; keep those ≥ `min_days` trading days away; pick
the n-th. Expiries come from the instruments master; trading days from the exchange calendar.

Strike (engine `_strike`), with ATM = round(ref / step) × step and step = the chain's strike gap:
- atm_offset: ATM + round(value) × step (positive = higher strike, for CE and PE alike)
- points:     ATM + round(value / step) × step
- pct_otm:    ATM of ref × (1 ± value%) (OTM side: + for CE, − for PE)
- premium / delta: scan outward from ATM on the OTM side (≤ 40 strikes) for the closest LTP / |Δ|,
  stopping once the error grows past 1.5× the best. Δ from the option chain's greeks, else from its
  IV, else implied from LTP (Black-Scholes, r = 6.5%).
"""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from app.broker.indstocks.models import OptionChain, OptionLeg
from app.core.calendar import MarketCalendar
from app.core.clock import ist_combine, require_aware
from app.core.enums import FeedSegment
from app.core.money import to_decimal
from app.instruments.contracts import Contract, ContractKind, ContractUniverse
from app.instruments.greeks import RISK_FREE, bs_delta, implied_vol
from app.strategy.schema import ExpirySel, Leg, StrikeSel

MAX_STRIKE_SEARCH = 40
NO_EXPIRY_DTE = 99  # engine's value when no weekly expiry is ahead


class ResolveError(Exception):
    """A leg can't be resolved today; the message says why (shown to the user, logged)."""


# ---------- expiry ----------


def trading_days_to(cal: MarketCalendar, seg: FeedSegment, d: date, expiry: date) -> int:
    """Trading days from d to expiry (0 = expiry day)."""
    n, t = 0, d
    while t < expiry:
        t += timedelta(days=1)
        n += cal.is_trading_day(seg, t)
    return n


class ExpiryResolver:
    def __init__(self, calendar: MarketCalendar) -> None:
        self.cal = calendar

    def select(
        self, u: ContractUniverse, sel: ExpirySel, kind: ContractKind, day: date, seg: FeedSegment
    ) -> date | None:
        if kind is ContractKind.FUT:
            pool = u.future_expiries
        else:
            pool = u.monthly_expiries if sel.by == "monthly" else u.option_expiries
        cands = [e for e in pool if (e > day if sel.skip_expiry_day else e >= day)]
        if sel.min_days:
            cands = [e for e in cands if trading_days_to(self.cal, seg, day, e) >= sel.min_days]
        return cands[sel.n] if len(cands) > sel.n else None

    def dte(self, u: ContractUniverse, day: date, seg: FeedSegment) -> int:
        """Trading days to the nearest option expiry on/after `day` (schedule.dte, `dte`)."""
        nearest = next((e for e in u.option_expiries if e >= day), None)
        return trading_days_to(self.cal, seg, day, nearest) if nearest else NO_EXPIRY_DTE


# ---------- strike ----------


def atm_strike(ref: Decimal, step: Decimal) -> Decimal:
    return (ref / step).quantize(Decimal(1), rounding=ROUND_HALF_EVEN) * step


def _round_half_even(x: float) -> int:
    return round(x)


@dataclass(frozen=True, slots=True)
class ChainView:
    """Option-chain quotes by (strike, CE|PE)."""

    legs: dict[tuple[Decimal, ContractKind], OptionLeg]

    @classmethod
    def from_chain(cls, chain: OptionChain) -> ChainView:
        out: dict[tuple[Decimal, ContractKind], OptionLeg] = {}
        for strike, row in chain.sorted_strikes():
            s = strike
            if row.ce is not None:
                out[(s, ContractKind.CE)] = row.ce
            if row.pe is not None:
                out[(s, ContractKind.PE)] = row.pe
        return cls(out)

    def get(self, strike: Decimal, kind: ContractKind) -> OptionLeg | None:
        return self.legs.get((strike, kind))


def leg_delta(
    q: OptionLeg, spot: float, strike: float, t_years: float, is_call: bool
) -> float | None:
    if q.greeks is not None and q.greeks.delta is not None:
        return abs(float(q.greeks.delta))
    if q.iv is not None and q.iv > 0:
        d = bs_delta(spot, strike, t_years, RISK_FREE, float(q.iv) / 100, is_call)
        return abs(d) if d is not None else None
    if q.last_price is None:
        return None
    iv = implied_vol(float(q.last_price), spot, strike, t_years, RISK_FREE, is_call)
    if iv is None:
        return None
    d = bs_delta(spot, strike, t_years, RISK_FREE, iv, is_call)
    return abs(d) if d is not None else None


class StrikeResolver:
    def select(
        self,
        sel: StrikeSel,
        kind: ContractKind,
        ref: Decimal,
        step: Decimal,
        *,
        chain: ChainView | None = None,
        t_years: float | None = None,
    ) -> Decimal | None:
        if kind is ContractKind.FUT:
            raise ValueError("futures have no strike")
        atm = atm_strike(ref, step)
        if sel.by == "atm_offset":
            return atm + _round_half_even(sel.value) * step
        if sel.by == "points":
            return atm + _round_half_even(sel.value / float(step)) * step
        otm = 1 if kind is ContractKind.CE else -1
        if sel.by == "pct_otm":
            return atm_strike(ref * (1 + otm * to_decimal(sel.value) / 100), step)
        if chain is None:
            raise ValueError(f"strike by {sel.by} needs the option chain")
        if sel.by == "delta" and t_years is None:
            raise ValueError("strike by delta needs time to expiry")
        best: Decimal | None = None
        best_err = math.inf
        for k in range(MAX_STRIKE_SEARCH + 1):
            strike = atm + otm * k * step
            q = chain.get(strike, kind)
            if q is None or q.last_price is None or q.last_price <= 0:
                continue
            if sel.by == "premium":
                err = abs(float(q.last_price) - sel.value)
            else:
                d = leg_delta(q, float(ref), float(strike), t_years or 0.0, kind is ContractKind.CE)
                if d is None:
                    continue
                err = abs(d - sel.value)
            if err < best_err:
                best, best_err = strike, err
            elif best is not None and err > best_err * 1.5:
                break  # moving away from the target
        return best


# ---------- legs ----------


@dataclass(frozen=True, slots=True)
class ResolvedLeg:
    leg_id: str
    action: str  # buy | sell
    contract: Contract
    lots: int  # leg lots × strategy lots
    qty: int  # units = lots × lot size

    @property
    def is_hedge(self) -> bool:
        return self.action == "buy"


ChainFetcher = Callable[[date], Awaitable[ChainView]]


def years_to_expiry(expiry: date, now: datetime, close: time) -> float:
    """Engine: max(seconds to expiry-day close, 60) / (365 × 86400)."""
    secs = (ist_combine(expiry, close) - require_aware(now)).total_seconds()
    return max(secs, 60) / (365 * 86400)


async def resolve_legs(
    legs: Sequence[Leg],
    *,
    strategy_lots: int,
    universe: ContractUniverse,
    ref_price: Decimal,
    now: datetime,
    calendar: MarketCalendar,
    session_close: time,
    chain_for: ChainFetcher | None = None,
) -> list[ResolvedLeg]:
    """Today's contracts and quantities for `legs`. Raises ResolveError (with the reason) if any leg
    can't be resolved — a strategy never enters with a partial set of legs."""
    if not universe:
        raise ResolveError(f"no live contracts for {universe.root} on {universe.exchange}")
    day = require_aware(now).date()
    expiries = ExpiryResolver(calendar)
    strikes = StrikeResolver()
    chains: dict[date, ChainView] = {}
    out: list[ResolvedLeg] = []
    for leg in legs:
        kind = ContractKind(leg.instrument)
        seg = _segment_of(universe)
        expiry = expiries.select(universe, leg.expiry, kind, day, seg)
        if expiry is None:
            raise ResolveError(f"leg {leg.id}: no {leg.expiry.by} expiry #{leg.expiry.n} available")
        contract: Contract | None
        if kind is ContractKind.FUT:
            contract = universe.future(expiry)
        else:
            chain: ChainView | None = None
            if leg.strike.by in ("premium", "delta"):
                if chain_for is None:
                    raise ResolveError(
                        f"leg {leg.id}: strike by {leg.strike.by} needs the option chain"
                    )
                if expiry not in chains:
                    chains[expiry] = await chain_for(expiry)
                chain = chains[expiry]
            listed = universe.strikes(expiry, kind)
            if len(listed) < 2:
                raise ResolveError(f"leg {leg.id}: no strikes listed for {expiry}")
            strike = strikes.select(
                leg.strike,
                kind,
                ref_price,
                universe.strike_step(expiry),
                chain=chain,
                t_years=years_to_expiry(expiry, now, session_close),
            )
            if strike is None:
                raise ResolveError(
                    f"leg {leg.id}: no strike matched {leg.strike.by} {leg.strike.value}"
                )
            contract = universe.option(expiry, kind, strike)
            if contract is None:
                raise ResolveError(f"leg {leg.id}: {kind} {strike} {expiry} isn't listed")
        if contract is None:
            raise ResolveError(f"leg {leg.id}: no {kind} contract for {expiry}")
        lots = leg.lots * strategy_lots
        out.append(ResolvedLeg(leg.id, leg.action, contract, lots, lots * contract.lot_size))
    return out


def _segment_of(u: ContractUniverse) -> FeedSegment:
    for e in u.future_expiries[:1]:
        fut = u.future(e)
        if fut is not None:
            return fut.feed_segment
    for e in u.option_expiries[:1]:
        for k in (ContractKind.CE, ContractKind.PE):
            s = u.strikes(e, k)
            if s:
                c = u.option(e, k, s[0])
                if c is not None:
                    return c.feed_segment
    raise ResolveError(f"no contracts for {u.root}")
