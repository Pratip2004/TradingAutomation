"""Contract value multiplier (MCX GENERAL_FACTOR): P&L, premium, levels, charges, paper book."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.broker.paper.adapter import _Pos
from app.broker.paper.charges import order_charges
from app.core.enums import Exchange, Side
from app.db.models import Instrument
from app.instruments.contracts import contract_from_row
from app.strategy.levels import leg_offset, level_rupees
from app.strategy.schema import Level
from app.strategy.state import LegState

D = Decimal


def _row(source: str, factor: str | None, **kw: object) -> Instrument:
    base: dict[str, object] = {
        "source": source,
        "exchange": "MCX" if source == "mcx" else "NSE",
        "security_id": "578779",
        "feed_segment": "MCX" if source == "mcx" else "NFO",
        "trading_symbol": "GOLDM 05 Jan Fut" if source == "mcx" else "NIFTY-Dec2026-FUT",
        "symbol_name": "GOLDM",
        "expiry_date": date(2027, 1, 5),
        "lot_size": 100,
        "tick_size": D(1),
        "general_factor": None if factor is None else D(factor),
        "refreshed_on": date(2026, 12, 20),
    }
    base.update(kw)
    return Instrument(**base)


@pytest.mark.parametrize(
    ("source", "factor", "expected"),
    [("mcx", "0.1", D("0.1")), ("mcx", "100", D(100)), ("fno", "0", D(1)), ("fno", None, D(1))],
)
def test_contract_multiplier_from_master(source: str, factor: str | None, expected: D) -> None:
    c = contract_from_row(_row(source, factor))
    assert c is not None and c.multiplier == expected


def _goldm_leg(**kw: object) -> LegState:
    data: dict[str, object] = {
        "leg_id": "FUT", "action": "sell", "instrument": "FUT", "security_id": "578779",
        "feed_segment": "MCX", "exchange": "MCX", "trading_symbol": "GOLDM 05 Jan Fut",
        "expiry": date(2027, 1, 5), "lot_size": 100, "tick_size": D(1),
        "multiplier": D("0.1"), "qty": 100, "side": -1, "entry_price": D(125117),
    }  # fmt: skip
    data.update(kw)
    return LegState.model_validate(data)


def test_goldm_pnl_is_ten_rupees_per_point_per_lot() -> None:
    leg = _goldm_leg()
    assert leg.pnl(D(124818)) == D(2990)  # 299 points × 100 g × 0.1


def test_levels_use_rupees_per_point() -> None:
    leg = _goldm_leg()
    assert leg_offset(Level(unit="rupees", value=1000), leg) == D(100)  # ₹1000 = 100 points
    unit = 100 * D("0.1")  # one lot, ₹ per point
    assert level_rupees(Level(unit="points", value=200), D(0), unit) == D(2000)


def test_charges_on_contract_value() -> None:
    plain = order_charges(exchange=Exchange.MCX, is_option=False, side=Side.SELL,
                          price=D(125000), qty=100, on=date(2026, 12, 18))  # fmt: skip
    scaled = order_charges(exchange=Exchange.MCX, is_option=False, side=Side.SELL,
                           price=D(125000), qty=100, on=date(2026, 12, 18),
                           multiplier=D("0.1"))  # fmt: skip
    assert scaled.stt == plain.stt / 10 and scaled.brokerage == plain.brokerage


def test_paper_realised_uses_multiplier() -> None:
    p = _Pos()
    p.apply(Side.SELL, 100, D(125117), D("0.1"))
    p.apply(Side.BUY, 100, D(124818), D("0.1"))
    assert p.net_qty == 0 and p.realised == D("2990.0")
