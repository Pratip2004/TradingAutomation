"""Brokerage + statutory charges per executed order, at the rates in force on the trade date.

⚠ VERIFY ANNUALLY (and after every Union Budget): rates change by notification. Each row is
(effective_from, STT/CTT on sells %, exchange txn %, SEBI %, stamp on buys %, GST %), all % of
turnover (options: premium × qty; futures: price × qty).

NSE rows are copied from the backtesting engine's `cost_schedule` / `fut_cost_schedule` so paper
P&L and backtests agree. BSE and MCX rows: exchange circulars as understood on 2026-12-20, not
backtested; verify before relying on them for live P&L.

Formula (same as the engine): brokerage + STT (sells) + exchange + SEBI + stamp (buys)
+ GST × (brokerage + exchange + SEBI).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from app.core.enums import Exchange, Side

PAISE = Decimal("0.01")


class ChargeClass(StrEnum):
    NSE_OPT = "NSE_OPT"
    NSE_FUT = "NSE_FUT"
    BSE_OPT = "BSE_OPT"
    BSE_FUT = "BSE_FUT"
    MCX_OPT = "MCX_OPT"
    MCX_FUT = "MCX_FUT"


@dataclass(frozen=True, slots=True)
class Rates:
    effective_from: date
    stt_sell_pct: Decimal
    exchange_pct: Decimal
    sebi_pct: Decimal
    stamp_buy_pct: Decimal
    gst_pct: Decimal


def _r(d: date, stt: str, exch: str, sebi: str, stamp: str, gst: str = "18") -> Rates:
    return Rates(d, Decimal(stt), Decimal(exch), Decimal(sebi), Decimal(stamp), Decimal(gst))


# Newest first. Verified-on dates are in the module docstring.
RATE_TABLE: dict[ChargeClass, tuple[Rates, ...]] = {
    ChargeClass.NSE_OPT: (  # engine cost_schedule
        _r(date(2026, 4, 1), "0.15", "0.03503", "0.0001", "0.003"),
        _r(date(2024, 10, 1), "0.1", "0.03503", "0.0001", "0.003"),
        _r(date(2023, 4, 1), "0.0625", "0.0495", "0.0001", "0.003"),
        _r(date(2000, 1, 1), "0.05", "0.0495", "0.0001", "0.003"),
    ),
    ChargeClass.NSE_FUT: (  # engine fut_cost_schedule
        _r(date(2026, 4, 1), "0.05", "0.00173", "0.0001", "0.002"),
        _r(date(2024, 10, 1), "0.02", "0.00173", "0.0001", "0.002"),
        _r(date(2023, 4, 1), "0.0125", "0.0019", "0.0001", "0.002"),
        _r(date(2000, 1, 1), "0.01", "0.0019", "0.0001", "0.002"),
    ),
    ChargeClass.BSE_OPT: (
        _r(date(2026, 4, 1), "0.15", "0.0325", "0.0001", "0.003"),
        _r(date(2024, 10, 1), "0.1", "0.0325", "0.0001", "0.003"),
    ),
    ChargeClass.BSE_FUT: (
        _r(date(2026, 4, 1), "0.05", "0", "0.0001", "0.002"),
        _r(date(2024, 10, 1), "0.02", "0", "0.0001", "0.002"),
    ),
    ChargeClass.MCX_OPT: (_r(date(2024, 10, 1), "0.05", "0.0418", "0.0001", "0.003"),),
    ChargeClass.MCX_FUT: (_r(date(2024, 10, 1), "0.01", "0.0021", "0.0001", "0.002"),),
}


def charge_class(exchange: Exchange, is_option: bool) -> ChargeClass:
    return ChargeClass(f"{exchange.value}_{'OPT' if is_option else 'FUT'}")


def rates_on(cls: ChargeClass, d: date) -> Rates:
    for r in RATE_TABLE[cls]:
        if d >= r.effective_from:
            return r
    raise LookupError(f"no {cls} rates for {d}")


@dataclass(frozen=True, slots=True)
class ChargeBreakdown:
    brokerage: Decimal
    stt: Decimal
    exchange: Decimal
    sebi: Decimal
    stamp: Decimal
    gst: Decimal

    @property
    def total(self) -> Decimal:
        t = self.brokerage + self.stt + self.exchange + self.sebi + self.stamp + self.gst
        return t.quantize(PAISE, rounding=ROUND_HALF_UP)


def order_charges(
    *,
    exchange: Exchange,
    is_option: bool,
    side: Side,
    price: Decimal,
    qty: int,
    on: date,
    brokerage: Decimal = Decimal(10),
    multiplier: Decimal = Decimal(1),
) -> ChargeBreakdown:
    """Charges for one executed order (all its fills at their average price). `multiplier`: the
    contract's ₹ per price point per unit (MCX GENERAL_FACTOR)."""
    r = rates_on(charge_class(exchange, is_option), on)
    turnover = price * qty * multiplier
    pct = Decimal(100)
    exch = r.exchange_pct / pct * turnover
    sebi = r.sebi_pct / pct * turnover
    is_buy = side is Side.BUY
    return ChargeBreakdown(
        brokerage=brokerage,
        stt=Decimal(0) if is_buy else r.stt_sell_pct / pct * turnover,
        exchange=exch,
        sebi=sebi,
        stamp=r.stamp_buy_pct / pct * turnover if is_buy else Decimal(0),
        gst=r.gst_pct / pct * (brokerage + exch + sebi),
    )
