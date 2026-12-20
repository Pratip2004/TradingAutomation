"""Derivative contracts of one underlying, from the instruments master (no hard-coded market facts).

Contract families ("roots") as the master encodes them (verified 2026-12-20):
- NSE/BSE F&O: the trading-symbol prefix, `NIFTY-Dec2026-20000-PE` → NIFTY,
  `RELIANCE-Dec2026-FUT` → RELIANCE (`underlying_symbol` holds the company name for stocks).
- MCX: `symbol_name` (GOLDM; `underlying_symbol` is the commodity, GOLD).
Futures rows have no option type / strike. Weekly vs monthly isn't flagged: monthly expiries are
derived from the futures' expiries (every F&O underlying has monthly futures).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from itertools import pairwise

from app.core.enums import Exchange, FeedSegment
from app.db.models import Instrument
from app.instruments.ids import ScripRef

# Index F&O root → the spot index's trading symbol in the `index` master (names, not market facts).
INDEX_SPOT_NAMES: dict[str, tuple[Exchange, str]] = {
    "NIFTY": (Exchange.NSE, "NIFTY 50"),
    "BANKNIFTY": (Exchange.NSE, "BANK NIFTY"),
    "FINNIFTY": (Exchange.NSE, "Nifty Financial"),
    "MIDCPNIFTY": (Exchange.NSE, "Nifty Midcap Sel"),
    "NIFTYNXT50": (Exchange.NSE, "Nifty Next 50"),
    "SENSEX": (Exchange.BSE, "SENSEX"),
    "BANKEX": (Exchange.BSE, "BANKEX"),
    "FOCIT": (Exchange.BSE, "BSE Focused IT"),
}


class ContractKind(StrEnum):
    CE = "CE"
    PE = "PE"
    FUT = "FUT"


@dataclass(frozen=True, slots=True)
class Contract:
    security_id: str
    exchange: Exchange
    feed_segment: FeedSegment
    trading_symbol: str
    root: str
    kind: ContractKind
    expiry: date
    strike: Decimal | None
    lot_size: int
    tick_size: Decimal
    freeze_qty: int | None
    # ₹ value of 1 price point per unit of qty: MCX GENERAL_FACTOR (GOLDM 0.1: quoted per 10 g,
    # qty in grams; GOLD 100); 1 for NSE/BSE F&O (the master has 0 there)
    multiplier: Decimal = Decimal(1)

    @property
    def ref(self) -> ScripRef:
        return ScripRef(self.feed_segment, self.security_id)


def contract_root(source: str, trading_symbol: str | None, symbol_name: str | None) -> str | None:
    if source == "mcx":
        return (symbol_name or "").upper() or None
    if source == "fno" and trading_symbol and "-" in trading_symbol:
        return trading_symbol.split("-", 1)[0].upper()
    return None


def contract_from_row(row: Instrument) -> Contract | None:
    """Domain contract from a master row; None for rows that aren't a usable contract."""
    root = contract_root(row.source, row.trading_symbol, row.symbol_name)
    if root is None or row.expiry_date is None or not row.lot_size or row.tick_size is None:
        return None
    if row.option_type in ("CE", "PE"):
        if row.strike_price is None:
            return None
        kind, strike = ContractKind(row.option_type), row.strike_price
    elif row.option_type is None:
        kind, strike = ContractKind.FUT, None
    else:
        return None
    return Contract(
        security_id=row.security_id,
        exchange=Exchange(row.exchange),
        feed_segment=FeedSegment(row.feed_segment),
        trading_symbol=row.trading_symbol or row.security_id,
        root=root,
        kind=kind,
        expiry=row.expiry_date,
        strike=strike,
        lot_size=row.lot_size,
        tick_size=row.tick_size,
        freeze_qty=row.freeze_qty,
        multiplier=row.general_factor
        if row.general_factor is not None and row.general_factor > 0
        else Decimal(1),
    )


class ContractUniverse:
    """All live contracts of one root on one exchange."""

    def __init__(self, root: str, exchange: Exchange, contracts: Iterable[Contract]) -> None:
        self.root = root.upper()
        self.exchange = exchange
        self._opt: dict[tuple[date, ContractKind, Decimal], Contract] = {}
        self._fut: dict[date, Contract] = {}
        for c in contracts:
            if c.root != self.root or c.exchange is not exchange:
                continue
            if c.kind is ContractKind.FUT:
                self._fut[c.expiry] = c
            elif c.strike is not None:
                self._opt[(c.expiry, c.kind, c.strike)] = c

    def __bool__(self) -> bool:
        return bool(self._opt or self._fut)

    @property
    def option_expiries(self) -> list[date]:
        return sorted({k[0] for k in self._opt})

    @property
    def future_expiries(self) -> list[date]:
        return sorted(self._fut)

    @property
    def monthly_expiries(self) -> list[date]:
        """Monthly expiries = the futures' expiries (options' when there are no futures)."""
        return self.future_expiries or self.option_expiries

    def strikes(self, expiry: date, kind: ContractKind | None = None) -> list[Decimal]:
        return sorted({s for (e, k, s) in self._opt if e == expiry and (kind is None or k is kind)})

    def option(self, expiry: date, kind: ContractKind, strike: Decimal) -> Contract | None:
        return self._opt.get((expiry, kind, strike))

    def future(self, expiry: date) -> Contract | None:
        return self._fut.get(expiry)

    def near_future(self, on: date) -> Contract | None:
        exp = next((e for e in self.future_expiries if e >= on), None)
        return self._fut[exp] if exp else None

    def strike_step(self, expiry: date) -> Decimal:
        """Most common gap between listed strikes (ties → the smaller gap)."""
        return strike_step(self.strikes(expiry))


def strike_step(strikes: Sequence[Decimal]) -> Decimal:
    gaps = Counter(b - a for a, b in pairwise(strikes) if b > a)
    if not gaps:
        raise ValueError("need at least two strikes to derive the strike step")
    top = max(gaps.values())
    return min(g for g, n in gaps.items() if n == top)
