from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest

from app.broker.base import (
    BrokerAmbiguous,
    BrokerOrder,
    BrokerPosition,
    EventSink,
    OrderAck,
    OrderRequest,
)
from app.broker.indstocks.ratelimit import TokenBucket
from app.broker.paper.adapter import PaperBroker, _Pos
from app.broker.paper.charges import ChargeClass, order_charges, rates_on
from app.broker.paper.fill_model import FillConfig, FillModel, Quote
from app.core.calendar import MarketCalendar
from app.core.clock import IST, FixedClock
from app.core.enums import (
    Exchange,
    FeedSegment,
    Mode,
    OrderStatus,
    OrderType,
    Product,
    Segment,
    Side,
)
from app.instruments.contracts import Contract, ContractKind
from app.instruments.ids import ScripRef
from app.oms.manager import OmsError, OrderManager, client_tag
from app.oms.models import OrderIntent, OrderPurpose
from app.oms.reconciler import IssueKind, Reconciler
from app.oms.store import InMemoryOrderStore
from app.risk.manager import KillState, RiskManager

D = Decimal
T0 = datetime(2026, 12, 21, 9, 20, tzinfo=IST)
CE = Contract("58666", Exchange.NSE, FeedSegment.NFO, "NIFTY-Dec2026-25750-CE", "NIFTY",
              ContractKind.CE, date(2026, 12, 22), D(25750), 65, D("0.05"), 1755)  # fmt: skip
GOLDM = Contract("578779", Exchange.MCX, FeedSegment.MCX, "GOLDM 05 Jan Fut", "GOLDM",
                 ContractKind.FUT, date(2027, 1, 5), None, 100, D(1), 10000)  # fmt: skip
CONTRACTS = {(c.feed_segment, c.security_id): c for c in (CE, GOLDM)}


# ---------- charges ----------


def test_nse_option_charges_match_engine_formula() -> None:
    ch = order_charges(exchange=Exchange.NSE, is_option=True, side=Side.SELL, price=D(100),
                       qty=65, on=date(2026, 12, 21))  # fmt: skip
    turnover = 6500.0
    exch, sebi = 0.03503 / 100 * turnover, 0.0001 / 100 * turnover
    engine = 10 + 0.15 / 100 * turnover + exch + sebi + 0.18 * (10 + exch + sebi)
    assert ch.total == D(str(round(engine, 2)))
    buy = order_charges(exchange=Exchange.NSE, is_option=True, side=Side.BUY, price=D(100),
                        qty=65, on=date(2026, 12, 21))  # fmt: skip
    assert buy.stt == 0 and buy.stamp == D("0.195")


def test_rates_are_dated() -> None:
    assert rates_on(ChargeClass.NSE_OPT, date(2026, 3, 31)).stt_sell_pct == D("0.1")
    assert rates_on(ChargeClass.NSE_OPT, date(2026, 4, 1)).stt_sell_pct == D("0.15")
    assert rates_on(ChargeClass.NSE_FUT, date(2025, 1, 1)).stt_sell_pct == D("0.02")
    mcx = order_charges(exchange=Exchange.MCX, is_option=False, side=Side.SELL, price=D(125000),
                        qty=100, on=date(2026, 12, 21))  # fmt: skip
    assert mcx.stt == D(1250)  # CTT 0.01% of ₹1.25 cr


# ---------- fill model ----------


def test_fill_model() -> None:
    fm = FillModel(FillConfig(slippage_ticks=2, market_protection_pct=D(2)))
    q = Quote(D("100.00"), T0)
    tick = D("0.05")
    assert fm.market_price(Side.BUY, q, tick) == D("100.10")
    assert fm.market_price(Side.SELL, q, tick) == D("99.90")
    assert fm.market_price(Side.BUY, replace(q, ask=D("100.35")), tick) == D("100.35")
    assert fm.protection_limit(Side.BUY, q, tick) == D("102.00")
    assert fm.protection_limit(Side.SELL, q, tick) == D("98.00")
    assert fm.marketable_fill(Side.BUY, D(101), q, tick) == D("100.10")
    assert fm.marketable_fill(Side.BUY, D("100.05"), q, tick) == D("100.05")  # capped by limit
    assert fm.marketable_fill(Side.BUY, D(99), q, tick) is None
    assert fm.resting_fill(Side.BUY, D(99), D("99.00"), tick) == D(99)
    assert (
        FillModel(FillConfig(trade_through_ticks=1)).resting_fill(Side.BUY, D(99), D(99), tick)
        is None
    )
    assert fm.resting_fill(Side.SELL, D(101), D("101.05"), tick) == D(101)


def test_position_accounting() -> None:
    p = _Pos()
    p.apply(Side.SELL, 130, D(100))
    p.apply(Side.BUY, 65, D(80))
    assert (p.net_qty, p.avg_price, p.realised) == (-65, D(100), D(1300))
    p.apply(Side.BUY, 130, D(90))  # closes 65 (+650), opens 65 long at 90
    assert (p.net_qty, p.avg_price, p.realised) == (65, D(90), D(1950))


# ---------- paper broker through the OMS ----------


class Quotes:
    def __init__(self) -> None:
        self.q: dict[ScripRef, Quote] = {}

    def quote(self, ref: ScripRef) -> Quote | None:
        return self.q.get(ref)


def _bucket() -> TokenBucket:
    async def no_sleep(_s: float) -> None:
        return None

    return TokenBucket(8, monotonic=lambda: 0.0, sleep=no_sleep)


def _setup(kill: KillState | None = None) -> tuple[OrderManager, PaperBroker, Quotes, FixedClock]:
    clock = FixedClock(T0)
    cal = MarketCalendar()
    quotes = Quotes()
    broker = PaperBroker(quotes, lambda s, i: CONTRACTS.get((s, i)), clock, cal)
    risk = RiskManager(
        clock=clock, calendar=cal, kill=kill or KillState(), hard_max_lots_per_order=10
    )
    oms = OrderManager(broker, InMemoryOrderStore(), risk, clock=clock, ops_bucket=_bucket())
    return oms, broker, quotes, clock


def _intent(**kw: object) -> OrderIntent:
    base: dict[str, object] = {
        "deployment_id": "dep_01HXYZABCDEFG", "leg_id": "CE", "contract": CE, "side": Side.SELL,
        "qty": 65, "order_type": OrderType.MARKET, "product": Product.INTRADAY, "mode": Mode.PAPER,
        "purpose": OrderPurpose.ENTRY,
    }  # fmt: skip
    base.update(kw)
    return OrderIntent(**base)  # type: ignore[arg-type]


async def test_market_order_fills_with_slippage_and_events() -> None:
    oms, broker, quotes, _ = _setup()
    quotes.q[CE.ref] = Quote(D("120.00"), T0)
    seen: list[OrderStatus] = []

    async def listen(o: object, ev: object) -> None:
        seen.append(o.status)  # type: ignore[attr-defined]

    oms.subscribe(listen)
    o = await oms.submit(_intent())
    assert o.status is OrderStatus.FILLED
    assert o.avg_price == D("119.95") and o.broker_order_id == "PAPER-DRV-000001"
    assert o.remarks == client_tag(o.internal_id, "dep_01HXYZABCDEFG") and o.remarks.startswith(
        "IA:"
    )
    assert seen[-1] is OrderStatus.FILLED and OrderStatus.SUBMITTED in seen
    (fill,) = await oms.store.fills()
    assert (fill.qty, fill.price, fill.side) == (65, D("119.95"), Side.SELL)
    (pos,) = await broker.positions()
    assert (pos.net_qty, pos.avg_price) == (-65, D("119.95"))
    (b,) = await broker.order_book()
    assert b.order_type is OrderType.LIMIT  # MARKET reads back as LIMIT


async def test_limit_rests_then_fills_on_quote_and_cancel() -> None:
    oms, broker, quotes, _ = _setup()
    quotes.q[CE.ref] = Quote(D("120.00"), T0)
    o = await oms.submit(_intent(order_type=OrderType.LIMIT, limit_price=D("125.00")))
    assert o.status is OrderStatus.OPEN
    await broker.on_quote(CE.ref, Quote(D("124.95"), T0))
    assert o.status is OrderStatus.OPEN
    await broker.on_quote(CE.ref, Quote(D("125.00"), T0))
    assert o.status is OrderStatus.FILLED and o.avg_price == D(125)
    o2 = await oms.submit(_intent(side=Side.BUY, order_type=OrderType.LIMIT, limit_price=D(100),
                                  purpose=OrderPurpose.EXIT))  # fmt: skip
    await oms.modify(o2.internal_id, limit_price=D("101.00"))
    assert o2.modifications == 1 and o2.status is OrderStatus.OPEN
    await oms.cancel(o2.internal_id)
    assert o2.status is OrderStatus.CANCELLED
    with pytest.raises(OmsError, match="isn't working"):
        await oms.cancel(o2.internal_id)


async def test_modify_into_market_fills() -> None:
    oms, _, quotes, _ = _setup()
    quotes.q[CE.ref] = Quote(D("120.00"), T0)
    o = await oms.submit(_intent(side=Side.BUY, order_type=OrderType.LIMIT, limit_price=D(110)))
    await oms.modify(o.internal_id, limit_price=D("120.50"))
    assert o.status is OrderStatus.FILLED and o.avg_price == D("120.05")


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"qty": 100}, "whole number of lots"),
        ({"qty": 65 * 11}, "hard cap"),
        ({"order_type": OrderType.LIMIT, "limit_price": D("120.03")}, "tick"),
    ],
)
async def test_rejections(kw: dict[str, object], reason: str) -> None:
    oms, _, quotes, _ = _setup()
    quotes.q[CE.ref] = Quote(D("120.00"), T0)
    o = await oms.submit(_intent(**kw))
    assert o.status is OrderStatus.REJECTED and reason in (o.reason or "")


async def test_market_closed_and_no_quote() -> None:
    oms, _, quotes, clock = _setup()
    o = await oms.submit(_intent())
    assert o.status is OrderStatus.REJECTED and "no market data" in (o.reason or "")
    clock.set(datetime(2026, 12, 21, 15, 31, tzinfo=IST))
    quotes.q[CE.ref] = Quote(D("120.00"), T0)
    o = await oms.submit(_intent())
    assert "market is closed" in (o.reason or "")
    # MCX is still open in the evening
    quotes.q[GOLDM.ref] = Quote(D(124905), T0)
    g = await oms.submit(_intent(contract=GOLDM, qty=100, side=Side.BUY, leg_id="FUT"))
    assert g.status is OrderStatus.FILLED and g.broker_order_id and "-COM-" in g.broker_order_id


async def test_kill_switch_blocks_entries_not_exits() -> None:
    kill = KillState()
    oms, _, quotes, _ = _setup(kill)
    quotes.q[CE.ref] = Quote(D("120.00"), T0)
    kill.trigger("manual", T0)
    entry = await oms.submit(_intent())
    assert entry.status is OrderStatus.REJECTED and "kill switch" in (entry.reason or "")
    exit_ = await oms.submit(_intent(side=Side.BUY, purpose=OrderPurpose.KILL))
    assert exit_.status is OrderStatus.FILLED


async def test_mode_mismatch_refused() -> None:
    oms, *_ = _setup()
    with pytest.raises(OmsError, match="LIVE intent"):
        await oms.submit(_intent(mode=Mode.LIVE))


class AmbiguousBroker:
    mode = Mode.PAPER

    def __init__(self) -> None:
        self.calls = 0

    def set_event_sink(self, sink: EventSink) -> None:
        self.sink = sink

    async def place_order(self, req: OrderRequest) -> OrderAck:
        self.calls += 1
        raise BrokerAmbiguous("512 InternalServerException", broker_order_id="DRV-123")

    async def modify_order(self, *a: object) -> None: ...

    async def cancel_order(self, *a: object) -> None: ...

    async def order_book(self) -> list[BrokerOrder]:
        return [BrokerOrder("DRV-123", CE.security_id, Segment.DERIVATIVE, Side.SELL, 65, 65,
                            OrderStatus.FILLED, OrderType.LIMIT, D(120), D("119.5"), None)]  # fmt: skip

    async def positions(self) -> list[BrokerPosition]:
        return [BrokerPosition(CE.security_id, Segment.DERIVATIVE, Product.INTRADAY, -65)]


async def test_ambiguous_placement_is_never_retried_and_reconciles() -> None:
    clock = FixedClock(T0)
    broker = AmbiguousBroker()
    risk = RiskManager(
        clock=clock, calendar=MarketCalendar(), kill=KillState(), hard_max_lots_per_order=10
    )
    oms = OrderManager(broker, InMemoryOrderStore(), risk, clock=clock, ops_bucket=_bucket())
    o = await oms.submit(_intent())
    assert broker.calls == 1
    assert o.status is OrderStatus.UNKNOWN and o.needs_reconcile and o.broker_order_id == "DRV-123"
    report = await Reconciler(oms, clock=clock).run()
    assert report.updated == [o.internal_id] and report.clean
    assert o.status is OrderStatus.FILLED and not o.needs_reconcile
    assert [f.price for f in await oms.store.fills()] == [D("119.5")]


async def test_reconciler_flags_mismatch_missing_and_foreign() -> None:
    oms, broker, quotes, clock = _setup()
    quotes.q[CE.ref] = Quote(D("120.00"), T0)
    await oms.submit(_intent())
    assert (await Reconciler(oms, clock=clock).run()).clean
    broker._positions[(CE.security_id, Product.INTRADAY)].net_qty = -130  # someone else traded
    rep = await Reconciler(oms, clock=clock).run()
    assert [i.kind for i in rep.issues] == [IssueKind.POSITION_MISMATCH]
    assert rep.issues[0].deployment_ids == ("dep_01HXYZABCDEFG",)
    # a working order the broker forgot about
    o = await oms.submit(_intent(order_type=OrderType.LIMIT, limit_price=D(150)))
    broker._orders.pop(o.broker_order_id or "")
    clock.advance(timedelta(minutes=1))
    rep = await Reconciler(oms, clock=clock).run()
    assert IssueKind.MISSING_AT_BROKER in [i.kind for i in rep.issues]
    assert o.status is OrderStatus.UNKNOWN


async def test_expire_day_orders() -> None:
    oms, broker, quotes, clock = _setup()
    quotes.q[CE.ref] = Quote(D("120.00"), T0)
    o = await oms.submit(_intent(order_type=OrderType.LIMIT, limit_price=D(150)))
    clock.set(datetime.combine(T0.date(), time(15, 31), tzinfo=IST))
    assert await broker.expire_day_orders() == 1
    assert o.status is OrderStatus.EXPIRED
