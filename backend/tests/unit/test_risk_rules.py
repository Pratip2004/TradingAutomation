"""Phase 4 step 2: every §6.6 pre-trade rule, the basket margin gate and paper funds."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

import tests.unit.test_runtime as rt_base
from app.broker.base import OrderEvent
from app.core.calendar import MarketCalendar
from app.core.clock import FixedClock
from app.core.enums import Exchange, FeedSegment, Mode, OrderStatus, OrderType, Product, Side
from app.instruments.contracts import Contract, ContractKind
from app.marketdata.quotebook import QuoteBook
from app.oms.models import ManagedOrder, OrderIntent, OrderPurpose
from app.oms.store import InMemoryOrderStore
from app.portfolio.pnl import PnLLedger
from app.risk.kill import KillState
from app.risk.limits import RiskLimits
from app.risk.manager import RiskManager
from app.risk.margin import PaperFunds, basket_margin
from app.strategy.state import Phase

D = Decimal
T0 = datetime(2026, 12, 21, 4, 0, tzinfo=UTC)  # Mon 09:30 IST
DAY = date(2026, 12, 21)
EXP = date(2026, 12, 22)


def opt(sid: str, kind: ContractKind, strike: int) -> Contract:
    return Contract(sid, Exchange.NSE, FeedSegment.NFO, f"NIFTY-{strike}-{kind}", "NIFTY", kind,
                    EXP, D(strike), 65, D("0.05"), 1755)  # fmt: skip


SC, LC = opt("1", ContractKind.CE, 24200), opt("2", ContractKind.CE, 24400)
SP, LP = opt("3", ContractKind.PE, 23800), opt("4", ContractKind.PE, 23600)
GOLD = Contract("9", Exchange.MCX, FeedSegment.MCX, "GOLD FUT", "GOLD", ContractKind.FUT, EXP,
                None, 1, D(1), 10, D(100))  # fmt: skip


class FakeMargin:
    def __init__(self, by_sid: dict[str, Decimal]) -> None:
        self.by_sid = by_sid
        self.calls = 0

    async def required(self, intent: OrderIntent) -> Decimal:
        self.calls += 1
        return self.by_sid[intent.contract.security_id] * (intent.qty // intent.contract.lot_size)


def intent(
    c: Contract,
    side: Side = Side.SELL,
    lots: int = 1,
    *,
    dep: str = "dep_a",
    purpose: OrderPurpose = OrderPurpose.ENTRY,
    price: str | None = None,
    leg: str = "L",
    basket: str | None = None,
) -> OrderIntent:
    return OrderIntent(dep, leg, c, side, lots * c.lot_size,
                       OrderType.LIMIT if price else OrderType.MARKET, Product.INTRADAY,
                       Mode.PAPER, purpose, D(price) if price else None, basket)  # fmt: skip


class World:
    def __init__(self, **limits: object) -> None:
        self.clock = FixedClock(T0)
        self.quotes = QuoteBook()
        for c, px in ((SC, "100"), (LC, "40"), (SP, "90"), (LP, "35"), (GOLD, "125000")):
            self.quotes.update(c.ref, D(px), T0)
        self.kill = KillState()
        self.ledger = PnLLedger(DAY)
        self.store = InMemoryOrderStore()
        self.margin = FakeMargin({"1": D(180000), "2": D(2600), "3": D(170000), "4": D(2300),
                                  "9": D(1300000)})  # fmt: skip
        self.funds = PaperFunds(D(500000), self.ledger)
        self.overrides: dict[str, dict[str, object]] = {}
        self.risk = RiskManager(
            clock=self.clock,
            calendar=MarketCalendar(),
            kill=self.kill,
            hard_max_lots_per_order=10,
            limits=RiskLimits.model_validate(limits),
            overrides_for=self.overrides.get,
            ledger=self.ledger,
            quotes=self.quotes,
            open_orders=self.store.non_terminal,
            margin=self.margin,
            funds=self.funds,
        )

    async def fill(self, c: Contract, side: Side, lots: int, px: str, dep: str = "dep_a") -> None:
        i = intent(c, side, lots, dep=dep)
        o = ManagedOrder(f"io_{len(self.ledger.positions())}_{c.security_id}_{side}", i, "IA:x",
                         OrderStatus.FILLED, qty=i.qty, filled_qty=i.qty)  # fmt: skip
        await self.ledger.on_order(o, OrderEvent("b", OrderStatus.FILLED, T0, filled_qty=i.qty,
                                                 fill_qty=i.qty, fill_price=D(px)))  # fmt: skip

    async def working(self, c: Contract, n: int, dep: str = "dep_a") -> None:
        for k in range(n):
            await self.store.add(ManagedOrder(f"io_w{k}_{c.security_id}_{dep}", intent(c, dep=dep),
                                              f"IA:w{k}{dep}", OrderStatus.OPEN, qty=65))  # fmt: skip


async def reason(w: World, i: OrderIntent) -> str | None:
    return (await w.risk.check(i)).reason


# ---------- 2. daily loss ----------


async def test_account_daily_loss_blocks_entries_not_exits() -> None:
    w = World(margin_buffer_pct=0)
    await w.fill(SC, Side.SELL, 1, "100")
    w.quotes.update(SC.ref, D("180"), T0)  # −80 × 65 = −5,200 (+ charges) ≥ ₹5,000
    assert "account daily loss" in (await reason(w, intent(SP)) or "")
    assert await reason(w, intent(SC, Side.BUY, purpose=OrderPurpose.EXIT)) is None
    assert w.risk.daily_loss_breach() is not None


async def test_deployment_daily_loss_only_blocks_that_deployment() -> None:
    w = World()
    await w.fill(SC, Side.SELL, 1, "100")
    w.quotes.update(SC.ref, D("150"), T0)  # −3,250: over dep_a's ₹3,000, under the account ₹5,000
    assert "deployment daily loss" in (await reason(w, intent(SP)) or "")
    assert await reason(w, intent(SP, dep="dep_b")) is None


# ---------- 3. quantity ----------


async def test_lot_caps() -> None:
    w = World()
    assert "lots-per-order limit of 2" in (await reason(w, intent(SC, lots=3)) or "")
    assert await reason(w, intent(SC, lots=2)) is None
    w.overrides["dep_a"] = {"max_lots_per_order": 1}
    assert "limit of 1" in (await reason(w, intent(SC, lots=2)) or "")
    # exits aren't capped by the strategy limits (only by freeze qty)
    assert await reason(w, intent(SC, Side.BUY, 5, purpose=OrderPurpose.EXIT)) is None
    assert "freeze" in (await reason(w, intent(SC, Side.BUY, 30, purpose=OrderPurpose.KILL)) or "")


# ---------- 4. positions / orders ----------


async def test_open_order_caps() -> None:
    w = World(max_open_orders=3, max_open_orders_per_deployment=2, margin_buffer_pct=0)
    await w.working(SC, 2)
    assert "for the deployment" in (await reason(w, intent(SP)) or "")
    assert await reason(w, intent(SP, dep="dep_b")) is None
    await w.working(SC, 1, dep="dep_c")
    assert "3" in (await reason(w, intent(SP, dep="dep_b")) or "")  # account cap
    assert await reason(w, intent(SC, Side.BUY, purpose=OrderPurpose.EXIT)) is None


async def test_open_position_caps() -> None:
    w = World(max_open_positions=3, max_open_positions_per_deployment=2)
    w.funds.balance = D(10_000_000)
    await w.fill(SC, Side.SELL, 1, "100")
    await w.fill(LC, Side.BUY, 1, "40")
    assert "for the deployment" in (await reason(w, intent(SP)) or "")
    assert await reason(w, intent(SC)) is None  # adding to a position already held
    assert await reason(w, intent(SP, dep="dep_b")) is None
    await w.fill(SP, Side.SELL, 1, "90", dep="dep_b")
    assert "4 open positions" in (await reason(w, intent(LP, dep="dep_c")) or "")


# ---------- 6. value, 7. price ----------


async def test_order_value_cap() -> None:
    w = World()
    w.funds.balance = D(100_000_000)
    # GOLD: 125,000 × 1 × 100 = ₹1.25 cr per lot; 2 lots = ₹2.5 cr < ₹3.5 cr (MCX)
    assert await reason(w, intent(GOLD, Side.BUY, 2)) is None
    big = Contract("8", Exchange.NSE, FeedSegment.NFO, "BIG", "X", ContractKind.FUT, EXP, None,
                   100, D("0.05"), None)  # fmt: skip
    w.quotes.update(big.ref, D(60000), T0)
    w.margin.by_sid["8"] = D(1)
    r = await reason(w, intent(big, Side.BUY, 2))  # 60,000 × 200 = ₹1.2 cr > ₹1 cr
    assert r is not None and "per-order cap" in r
    assert await reason(w, intent(big, Side.BUY, 1)) is None


async def test_price_band_and_tick() -> None:
    w = World()
    assert await reason(w, intent(SC, price="104.95")) is None
    assert "% from LTP" in (await reason(w, intent(SC, price="120")) or "")
    assert "tick" in (await reason(w, intent(SC, price="100.03")) or "")
    # exits too: a limit far from the market is a bug, not a way out
    assert "% from LTP" in (
        await reason(w, intent(SC, Side.BUY, price="200", purpose=OrderPurpose.EXIT)) or ""
    )


# ---------- 5. margin ----------


async def test_single_order_margin_and_paper_blocks() -> None:
    w = World()  # ₹5L virtual, 10% buffer
    assert await reason(w, intent(SC)) is None  # 180k × 1.1 = 198k ≤ 500k
    assert w.funds.blocked == D(180000)
    assert await reason(w, intent(SP)) is None  # 170k × 1.1 ≤ 320k
    assert "insufficient margin" in (await reason(w, intent(SC, dep="dep_b")) or "")
    # an order that never opened a position releases its block when it ends
    o = ManagedOrder("io_r", intent(SP), "IA:r", OrderStatus.REJECTED)
    await w.funds.on_order(o, None)
    assert w.funds.blocked == D(180000)


async def test_basket_caps_covered_shorts_at_spread_width() -> None:
    m = FakeMargin({"1": D(180000), "2": D(2600), "3": D(170000), "4": D(2300)})
    condor = [intent(LC, Side.BUY, leg="LC"), intent(LP, Side.BUY, leg="LP"),
              intent(SC, leg="SC"), intent(SP, leg="SP")]  # fmt: skip
    bm = await basket_margin(condor, m)
    assert bm.capped_legs == ("SC", "SP")
    assert bm.per_leg == (D(2600), D(2300), D(13000), D(13000))  # 200 points × 65
    naked = await basket_margin([intent(SC, leg="SC"), intent(SP, leg="SP")], m)
    assert naked.required == D(350000) and naked.capped_legs == ()


async def test_basket_approval_then_per_order() -> None:
    w = World()
    w.funds.balance = D(40000)
    condor = [intent(LC, Side.BUY, leg="LC"), intent(LP, Side.BUY, leg="LP"),
              intent(SC, leg="SC"), intent(SP, leg="SP")]  # fmt: skip
    ok = await w.risk.approve_basket(condor)
    assert ok.ok and ok.basket_id and ok.margin is not None
    assert ok.margin.required == D(30900) and w.funds.blocked == D(30900)
    calls = w.margin.calls
    for i in condor:
        d = await w.risk.check(intent(i.contract, i.side, leg=i.leg_id, basket=ok.basket_id))
        assert d.ok, d.reason
    assert w.margin.calls == calls  # covered by the approval: no per-order /margin
    # a naked straddle doesn't fit ₹40k
    refused = await w.risk.approve_basket([intent(SC, leg="SC"), intent(SP, leg="SP")])
    assert not refused.ok and "insufficient margin" in (refused.reason or "")
    # an approval never covers more than it approved
    again = await w.risk.check(intent(SC, leg="SC", basket=ok.basket_id))
    assert "insufficient margin" in (again.reason or "")


async def test_release_basket_unblocks_unfilled_legs() -> None:
    w = World()
    ok = await w.risk.approve_basket([intent(LC, Side.BUY, leg="LC"), intent(SC, leg="SC")])
    await w.fill(LC, Side.BUY, 1, "40")  # only the hedge filled, then the entry failed
    w.risk.release_basket(ok.basket_id)
    assert w.funds.blocked == D(2600)


async def test_margin_lookup_failure_blocks() -> None:
    w = World()

    class Broken:
        async def required(self, intent: OrderIntent) -> Decimal:
            raise ValueError("/margin 512")

    w.risk.margin = Broken()
    assert "margin check failed" in (await reason(w, intent(SC)) or "")


# ---------- runtime: a refused basket ----------


async def test_runtime_entry_refused_by_margin() -> None:
    spec = rt_base._spec("nifty_920_short_straddle", exits__per_leg=None,
                         exits__combined__target=None)  # fmt: skip
    env = rt_base.Env(spec, rt_base.spot_path(rt_base.flat))
    env.risk.margin = FakeMargin({c.security_id: D(150000) for c in rt_base.CONTRACTS})
    env.risk.funds = PaperFunds(D(200000))  # a ₹2L account can't carry a naked straddle
    await env.run()
    assert env.trades == [] and env.store.orders == {}
    assert env.rt.state.phase is Phase.DONE  # the 09:20 entry was refused; nothing to unwind


@pytest.mark.parametrize("funds", [D(400000)])
async def test_runtime_entry_within_margin(funds: Decimal) -> None:
    spec = rt_base._spec("nifty_920_short_straddle", exits__per_leg=None,
                         exits__combined__target=None)  # fmt: skip
    env = rt_base.Env(spec, rt_base.spot_path(rt_base.flat))
    env.risk.margin = FakeMargin({c.security_id: D(150000) for c in rt_base.CONTRACTS})
    env.risk.funds = PaperFunds(funds)
    await env.run()
    (t,) = env.trades
    assert t.exit_reason == "time" and all(o.intent.basket_id for o in env.store.orders.values()
                                           if o.intent.purpose is OrderPurpose.ENTRY)  # fmt: skip
