"""/api/instruments, /api/option-chain: read-only market lookups (DB + read-only broker data)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from itertools import pairwise

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import func, or_, select

from app.api.deps import State, User
from app.broker.indstocks.errors import IndstocksError
from app.broker.indstocks.models import OptionLeg
from app.core.calendar import MarketCalendar
from app.core.clock import IST
from app.core.enums import Exchange, FeedSegment, OptionChainSegment
from app.db.models import Instrument

router = APIRouter(prefix="/api", tags=["market"])


class InstrumentOut(BaseModel):
    security_id: str
    exchange: str
    feed_segment: str
    trading_symbol: str | None
    name: str | None
    instrument_type: str | None
    expiry: date | None
    strike: Decimal | None
    option_type: str | None
    lot_size: int | None


class ExpiriesOut(BaseModel):
    underlying: str
    exchange: str
    options: list[date]
    futures: list[date]
    lot_size: int | None
    strike_step: Decimal | None


class ChainLeg(BaseModel):
    security_id: str
    symbol: str | None
    ltp: Decimal | None
    change: Decimal | None
    oi: int | None
    oi_change: int | None
    volume: int | None
    iv: Decimal | None
    delta: Decimal | None
    gamma: Decimal | None
    theta: Decimal | None
    vega: Decimal | None
    bid: Decimal | None
    ask: Decimal | None


class ChainRow(BaseModel):
    strike: Decimal
    ce: ChainLeg | None
    pe: ChainLeg | None


class OptionChainOut(BaseModel):
    underlying: str
    exchange: str
    expiry: date
    underlying_ltp: Decimal | None
    pcr: Decimal | None
    lot_size: int | None
    rows: list[ChainRow]


@router.get("/instruments/search")
async def search(
    st: State, _u: User, q: str = Query(min_length=1, max_length=64), limit: int = Query(20, le=100)
) -> list[InstrumentOut]:
    pat = f"%{q.strip().upper()}%"
    stmt = (
        select(Instrument)
        .where(
            or_(
                func.upper(Instrument.trading_symbol).like(pat),
                func.upper(Instrument.symbol_name).like(pat),
            )
        )
        .order_by(func.length(Instrument.trading_symbol), Instrument.trading_symbol)
        .limit(limit)
    )
    async with st.sessions() as s:
        rows = list(await s.scalars(stmt))
    return [
        InstrumentOut(
            security_id=r.security_id,
            exchange=r.exchange,
            feed_segment=r.feed_segment,
            trading_symbol=r.trading_symbol,
            name=r.symbol_name,
            instrument_type=r.instrument_type,
            expiry=r.expiry_date,
            strike=r.strike_price,
            option_type=r.option_type,
            lot_size=r.lot_size,
        )
        for r in rows
    ]


class UnderlyingOut(BaseModel):
    symbol: str
    exchange: str


@router.get("/instruments/underlyings")
async def underlyings(st: State, _u: User) -> list[UnderlyingOut]:
    """Every root with live derivatives in the instruments master (NIFTY, RELIANCE, GOLDM…)."""
    root = func.split_part(Instrument.trading_symbol, "-", 1)
    fno = (
        select(root.label("s"), Instrument.exchange)
        .where(Instrument.source == "fno", Instrument.expiry_date >= st.clock.now().date())
        .distinct()
    )
    mcx = (
        select(func.upper(Instrument.symbol_name).label("s"), Instrument.exchange)
        .where(Instrument.source == "mcx", Instrument.expiry_date >= st.clock.now().date())
        .distinct()
    )
    async with st.sessions() as s:
        rows = list((await s.execute(fno)).all()) + list((await s.execute(mcx)).all())
    first = (
        "NIFTY",
        "BANKNIFTY",
        "FINNIFTY",
        "MIDCPNIFTY",
        "SENSEX",
        "BANKEX",
        "GOLDM",
        "CRUDEOIL",
    )
    out = sorted(
        {(str(r[0]), str(r[1])) for r in rows if r[0]},
        key=lambda x: (x[0] not in first, first.index(x[0]) if x[0] in first else 0, x),
    )
    return [UnderlyingOut(symbol=s, exchange=e) for s, e in out]


@router.get("/instruments/expiries")
async def expiries(
    st: State, _u: User, underlying: str, exchange: Exchange = Exchange.NSE
) -> ExpiriesOut:
    today = st.clock.now().date()
    cs = [c for c in await st.instruments.contracts_for(exchange, underlying) if c.expiry >= today]
    if not cs:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no live contracts for {underlying}")
    opts = sorted({c.expiry for c in cs if c.strike is not None})
    futs = sorted({c.expiry for c in cs if c.strike is None})
    near = [c.strike for c in cs if c.strike is not None and opts and c.expiry == opts[0]]
    strikes = sorted(set(near))
    steps = [b - a for a, b in pairwise(strikes)]
    step = min(steps) if steps else None
    return ExpiriesOut(
        underlying=underlying.upper(),
        exchange=exchange.value,
        options=opts,
        futures=futs,
        lot_size=cs[0].lot_size,
        strike_step=step,
    )


def _leg(x: OptionLeg | None) -> ChainLeg | None:
    if x is None:
        return None
    g = x.greeks
    chg = (
        x.last_price - x.previous_close_price
        if x.last_price is not None and x.previous_close_price is not None
        else None
    )
    doi = x.oi - x.previous_oi if x.oi is not None and x.previous_oi is not None else None
    return ChainLeg(
        security_id=x.security_id,
        symbol=x.trading_symbol,
        ltp=x.last_price,
        change=chg,
        oi=x.oi,
        oi_change=doi,
        volume=x.volume,
        iv=x.iv,
        delta=g.delta if g else None,
        gamma=g.gamma if g else None,
        theta=g.theta if g else None,
        vega=g.vega if g else None,
        bid=x.top_bid_price,
        ask=x.top_ask_price,
    )


@router.get("/option-chain")
async def option_chain(
    st: State,
    _u: User,
    underlying: str,
    expiry: date,
    exchange: Exchange = Exchange.NSE,
    strikes: int = Query(10, ge=1, le=50),
) -> OptionChainOut:
    if st.client is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "broker client unavailable")
    root = underlying.strip().upper()
    if exchange is Exchange.MCX:
        cs = await st.instruments.contracts_for(exchange, root)
        futs = sorted(
            (c for c in cs if c.strike is None and c.expiry >= expiry), key=lambda c: c.expiry
        )
        if not futs:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"no {root} future for the chain")
        sid, seg = futs[0].security_id, OptionChainSegment.COMMODITY
    else:
        spot = await st.instruments.spot_for(exchange, root)
        if spot is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"no underlying instrument for {root}")
        sid = spot.security_id
        seg = OptionChainSegment.INDEX if spot.source == "index" else OptionChainSegment.EQUITY
    try:
        ch = await st.client.get_option_chain(exchange, seg, sid, expiry, strikes)
    except IndstocksError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"option chain: {e}") from e
    lot = next(
        (
            c.lot_size
            for c in await st.instruments.contracts_for(exchange, root)
            if c.expiry == expiry
        ),
        None,
    )
    return OptionChainOut(
        underlying=root,
        exchange=exchange.value,
        expiry=expiry,
        underlying_ltp=ch.underlying_ltp,
        pcr=ch.pcr(),
        lot_size=lot,
        rows=[ChainRow(strike=k, ce=_leg(r.ce), pe=_leg(r.pe)) for k, r in ch.sorted_strikes()],
    )


class MarketStatus(BaseModel):
    exchange: str  # NSE | MCX
    state: str  # pre_open | open | evening | closed
    label: str
    opens_at: datetime | None
    closes_at: datetime | None


@router.get("/market/status")
async def market_status(st: State, _u: User) -> list[MarketStatus]:
    """Session state per exchange from the exchange calendar (holidays, MCX DST/evening rules)."""
    cal = MarketCalendar()
    now = st.clock.now()
    today = now.astimezone(IST).date()
    out: list[MarketStatus] = []
    for ex, seg in (("NSE", FeedSegment.NFO), ("MCX", FeedSegment.MCX)):
        s = cal.session(seg, today)
        if s is None:
            out.append(
                MarketStatus(
                    exchange=ex,
                    state="closed",
                    label="Closed (holiday)",
                    opens_at=None,
                    closes_at=None,
                )
            )
            continue
        open_, close = s
        if now < open_:
            pre = ex == "NSE" and now >= open_ - timedelta(minutes=15)
            state, label = ("pre_open", "Pre-open") if pre else ("closed", "Closed")
        elif now < close:
            evening = ex == "MCX" and now.astimezone(IST).time() >= time(17, 0)
            state, label = ("evening", "Evening") if evening else ("open", "Open")
        else:
            state, label = "closed", "Closed"
        out.append(
            MarketStatus(exchange=ex, state=state, label=label, opens_at=open_, closes_at=close)
        )
    return out
