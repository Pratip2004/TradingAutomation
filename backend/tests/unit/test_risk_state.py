"""Phase 4 step 1: limits & clamping, deployment overrides, scoped kill state, day P&L ledger,
/margin parsing."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.broker.base import OrderEvent
from app.broker.indstocks.models import MarginResult
from app.core.enums import Exchange, FeedSegment, Mode, OrderStatus, OrderType, Product, Side
from app.instruments.contracts import Contract, ContractKind
from app.marketdata.quotebook import QuoteBook
from app.oms.models import ManagedOrder, OrderIntent, OrderPurpose
from app.portfolio.pnl import PnLLedger
from app.risk.kill import ACCOUNT, InMemoryKillStore, KillSource, KillState
from app.risk.limits import HardCaps, KillPolicy, RiskLimits, clamp, deployment_limits

D = Decimal
T0 = datetime(2026, 12, 21, 4, 0, tzinfo=UTC)  # 09:30 IST
DAY = date(2026, 12, 21)
CAPS = HardCaps(daily_loss=D(10000), open_positions=10, lots_per_order=10, max_ops=8)


# ---------- limits ----------


def test_defaults_are_the_users_numbers() -> None:
    lim = RiskLimits()
    assert lim.account_daily_loss == D(5000) and lim.deployment_daily_loss == D(3000)
    assert lim.deployment_capital == D(200000)
    assert lim.max_lots_per_order == 2 and lim.max_open_positions == 8
    assert lim.kill_policy is KillPolicy.SQUARE_OFF_ALL and not lim.kill_include_manual
    assert clamp(lim, CAPS) == (lim, [])


def test_clamp_to_hard_caps_and_account() -> None:
    lim = RiskLimits(account_daily_loss=D(50000), deployment_daily_loss=D(40000),
                     max_lots_per_order=50, max_open_positions=30,
                     max_open_positions_per_deployment=12)  # fmt: skip
    got, notes = clamp(lim, CAPS)
    assert got.account_daily_loss == D(10000)
    assert got.deployment_daily_loss == D(10000)  # never above the account limit
    assert got.max_lots_per_order == 10 and got.max_open_positions == 10
    assert got.max_open_positions_per_deployment == 10
    assert len(notes) == 5


def test_deployment_overrides_only_tighten() -> None:
    acct = RiskLimits()
    d = deployment_limits(acct, {"daily_loss": 9000, "max_lots_per_order": 1, "capital": 500000})
    assert d.daily_loss == D(3000)  # can't loosen
    assert d.max_lots_per_order == 1  # tightened
    assert d.capital == D(500000)  # an allocation, not a limit
    assert deployment_limits(acct, None).max_open_positions == 4
    with pytest.raises(ValueError, match="unknown"):
        deployment_limits(acct, {"max_loss": 1})
    with pytest.raises(ValueError, match="positive"):
        deployment_limits(acct, {"daily_loss": 0})


# ---------- kill state ----------


async def test_kill_scopes_and_restore() -> None:
    k = KillState()
    assert k.blocks("dep_a") is None
    assert k.trigger("loss", T0, scope="dep_a", source=KillSource.DAILY_LOSS)
    assert not k.trigger("again", T0, scope="dep_a")  # already killed
    assert k.blocks("dep_a") is not None and k.blocks("dep_b") is None and not k.active
    assert k.trigger("manual", T0 + timedelta(seconds=1))
    assert k.active and k.blocks("dep_b") is not None and k.reason == "manual"
    store = InMemoryKillStore()
    for e in k.drain():
        await store.append(e)
    assert k.drain() == []
    # restart: the log restores both kills
    r = KillState.restore(await store.events())
    assert r.active and set(r.scopes()) == {ACCOUNT, "dep_a"}
    assert r.reset(T0 + timedelta(minutes=1))
    for e in r.drain():
        await store.append(e)
    r2 = KillState.restore(await store.events())
    assert not r2.active and set(r2.scopes()) == {"dep_a"}  # deployment kill stays until reset


# ---------- P&L ledger ----------


def _contract(sid: str, kind: ContractKind, mult: str = "1") -> Contract:
    exch = Exchange.MCX if mult != "1" else Exchange.NSE
    seg = FeedSegment.MCX if mult != "1" else FeedSegment.NFO
    return Contract(sid, exch, seg, f"SYM{sid}", "X", kind, date(2026, 12, 22),
                    None if kind is ContractKind.FUT else D(24000), 65 if mult == "1" else 100,
                    D("0.05"), None, D(mult))  # fmt: skip


def _fill(
    order_id: str, dep: str, c: Contract, side: Side, qty: int, px: str, n: int = 0
) -> tuple[ManagedOrder, OrderEvent]:
    intent = OrderIntent(dep, "L", c, side, qty, OrderType.MARKET, Product.INTRADAY, Mode.PAPER,
                         OrderPurpose.ENTRY)  # fmt: skip
    o = ManagedOrder(order_id, intent, f"IA:{order_id}", OrderStatus.FILLED, qty=qty,
                     filled_qty=qty, avg_price=D(px))  # fmt: skip
    ts = T0 + timedelta(minutes=n)
    ev = OrderEvent("B" + order_id, OrderStatus.FILLED, ts, filled_qty=qty, avg_price=D(px),
                    fill_qty=qty, fill_price=D(px))  # fmt: skip
    return o, ev


async def test_ledger_realised_unrealised_charges() -> None:
    ce = _contract("1", ContractKind.CE)
    pe = _contract("2", ContractKind.PE)
    gold = _contract("3", ContractKind.FUT, "0.1")
    led = PnLLedger(DAY)
    for args in [("o1", "dep_a", ce, Side.SELL, 65, "100"), ("o2", "dep_a", pe, Side.SELL, 65, "90"),
                 ("o3", "dep_a", ce, Side.BUY, 65, "120"),  # CE stopped: −20 × 65
                 ("o4", "dep_b", gold, Side.BUY, 100, "125000")]:  # fmt: skip
        await led.on_order(*_fill(*args))
    q = QuoteBook()
    q.update(pe.ref, D(80), T0)
    q.update(gold.ref, D(124900), T0)
    snap = led.snapshot(q)
    a, b = snap.by_deployment["dep_a"], snap.by_deployment["dep_b"]
    assert a.realised == D(-1300) and a.unrealised == D(650) and a.open_positions == 1
    assert b.unrealised == D(-1000)  # 100 points × 100 g × 0.1
    assert a.charges > D(30) and b.charges > D(10)  # 3 orders' brokerage + taxes
    assert snap.account.net == a.net + b.net and snap.account.open_positions == 2
    assert led.open_positions() == 2 and led.open_positions("dep_a") == 1
    assert led.net_qty("dep_a", "2") == -65


async def test_ledger_unpriced_and_other_days() -> None:
    led = PnLLedger(DAY)
    ce = _contract("1", ContractKind.CE)
    o, ev = _fill("o1", "dep_a", ce, Side.SELL, 65, "100")
    await led.on_order(o, ev)
    await led.on_order(o, None)  # status-only update: ignored
    old = OrderEvent("x", OrderStatus.FILLED, T0 - timedelta(days=1), fill_qty=65,
                     fill_price=D(1), filled_qty=65)  # fmt: skip
    await led.on_order(o, old)  # yesterday's fill: not today's P&L
    snap = led.snapshot(QuoteBook())
    assert snap.unpriced == ("1",) and snap.account.unrealised == 0
    assert led.net_qty("dep_a", "1") == -65


# ---------- /margin ----------


def test_margin_parses_real_shape() -> None:
    """Shape captured from the live endpoint 2026-12-20 (values rounded): `ha` is a boolean."""
    data = {"total_margin": 180924.84, "span_margin": 147477.72, "ha": False, "hedge_benefit": 0,
            "exposure_margin": 33447.12, "available_balance": 0, "var_margin": 0,
            "insufficient_balance": 0, "delivery_margin": 0, "brokerage": 0,
            "charges": {"stt": 1.5, "exchange_charges": 3.4, "stamp_duty": 0,
                        "sebi_turn_over_charges": 0, "brokerage": 10, "gst": 2.4,
                        "IPFTCharges": 0.01, "total_charges": 17.3}}  # fmt: skip
    m = MarginResult.model_validate(data)
    assert m.total_margin == D("180924.84") and m.ha is False
    assert m.charges is not None and m.charges.ipft_charges == D("0.01")
    mcx = MarginResult.model_validate({**data, "charges": None})
    assert mcx.charges is None
