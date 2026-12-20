from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

import pytest

from app.broker.indstocks.models import OptionChain
from app.core.calendar import MarketCalendar
from app.core.clock import IST
from app.core.enums import Exchange, FeedSegment
from app.instruments.contracts import (
    Contract,
    ContractKind,
    ContractUniverse,
    contract_root,
    strike_step,
)
from app.instruments.greeks import bs_delta, bs_price, implied_vol
from app.instruments.resolver import (
    ChainView,
    ExpiryResolver,
    ResolveError,
    StrikeResolver,
    atm_strike,
    resolve_legs,
    trading_days_to,
)
from app.strategy.schema import ExpirySel, Leg, StrikeSel

D = Decimal
MON = date(2026, 12, 21)
WEEKLIES = [date(2026, 12, 22), date(2026, 12, 29), date(2027, 1, 5), date(2027, 1, 12)]
MONTHLIES = [date(2026, 12, 29), date(2027, 1, 26)]


def _c(kind: ContractKind, expiry: date, strike: Decimal | None, sid: int) -> Contract:
    return Contract(
        security_id=str(sid),
        exchange=Exchange.NSE,
        feed_segment=FeedSegment.NFO,
        trading_symbol=f"NIFTY-{expiry}-{strike}-{kind}",
        root="NIFTY",
        kind=kind,
        expiry=expiry,
        strike=strike,
        lot_size=65,
        tick_size=D("0.05"),
        freeze_qty=1800,
    )


def _universe() -> ContractUniverse:
    out: list[Contract] = []
    sid = 1000
    for e in sorted(set(WEEKLIES + MONTHLIES)):
        for s in range(23000, 25001, 50):
            for k in (ContractKind.CE, ContractKind.PE):
                sid += 1
                out.append(_c(k, e, D(s), sid))
    for e in MONTHLIES:
        sid += 1
        out.append(_c(ContractKind.FUT, e, None, sid))
    return ContractUniverse("NIFTY", Exchange.NSE, out)


U = _universe()
CAL = MarketCalendar(holidays={"NSE": {date(2026, 12, 25)}})
SEG = FeedSegment.NFO


# ---------- contracts ----------


def test_roots_from_master_conventions() -> None:
    assert contract_root("fno", "NIFTY-Dec2026-20000-PE", None) == "NIFTY"
    assert contract_root("fno", "RELIANCE-Dec2026-FUT", None) == "RELIANCE"
    assert contract_root("mcx", "GOLDM 05 Jan Fut", "GOLDM") == "GOLDM"
    assert contract_root("equity", "RELIANCE", None) is None


def test_strike_step_is_the_most_common_gap() -> None:
    assert strike_step([D(100), D(150), D(200), D(300), D(400), D(450), D(500)]) == D(50)
    assert strike_step([D(100), D(200), D(250), D(350)]) == D(100)
    with pytest.raises(ValueError, match="two strikes"):
        strike_step([D(1)])


def test_universe_views() -> None:
    assert U.option_expiries == sorted(set(WEEKLIES + MONTHLIES))
    assert U.monthly_expiries == MONTHLIES
    assert U.near_future(date(2026, 12, 30)) == U.future(date(2027, 1, 26))
    other = ContractUniverse("BANKNIFTY", Exchange.NSE, [_c(ContractKind.FUT, MON, None, 1)])
    assert not other


# ---------- expiry ----------


@pytest.mark.parametrize(
    ("sel", "kind", "day", "want"),
    [
        ({}, "CE", MON, date(2026, 12, 22)),
        ({"n": 1}, "CE", MON, date(2026, 12, 29)),
        ({}, "CE", date(2026, 12, 22), date(2026, 12, 22)),
        ({"skip_expiry_day": True}, "CE", date(2026, 12, 22), date(2026, 12, 29)),
        # 22 → 29 Dec has 4 trading days (25th is a holiday)
        ({"min_days": 5}, "CE", date(2026, 12, 22), date(2027, 1, 5)),
        ({"min_days": 4}, "CE", date(2026, 12, 22), date(2026, 12, 29)),
        ({"by": "monthly"}, "PE", MON, date(2026, 12, 29)),
        ({"by": "monthly", "n": 1}, "PE", MON, date(2027, 1, 26)),
        ({}, "FUT", date(2026, 12, 30), date(2027, 1, 26)),
        ({"n": 3}, "FUT", MON, None),
    ],
)
def test_expiry_selection(sel: dict[str, Any], kind: str, day: date, want: date | None) -> None:
    got = ExpiryResolver(CAL).select(U, ExpirySel.model_validate(sel), ContractKind(kind), day, SEG)
    assert got == want


def test_trading_days_and_dte() -> None:
    assert trading_days_to(CAL, SEG, date(2026, 12, 22), date(2026, 12, 29)) == 4
    assert trading_days_to(CAL, SEG, MON, MON) == 0
    er = ExpiryResolver(CAL)
    assert er.dte(U, MON, SEG) == 1
    assert er.dte(U, date(2026, 12, 23), SEG) == 3  # 24, 28, 29
    assert er.dte(U, date(2027, 2, 1), SEG) == 99


# ---------- strikes ----------


def test_atm_rounding_half_even_like_engine() -> None:
    assert atm_strike(D("24024.9"), D(50)) == D(24000)
    assert atm_strike(D("24025"), D(50)) == D(24000)  # 480.5 → 480
    assert atm_strike(D("24075"), D(50)) == D(24100)  # 481.5 → 482
    assert atm_strike(D("24074.95"), D(50)) == D(24050)


@pytest.mark.parametrize(
    ("by", "value", "kind", "want"),
    [
        ("atm_offset", 0, "CE", 24000),
        ("atm_offset", 2, "CE", 24100),
        ("atm_offset", -2, "PE", 23900),
        ("atm_offset", 2, "PE", 24100),  # positive = higher strike for puts too (engine)
        ("points", 120, "CE", 24100),  # round(2.4) = 2 steps
        ("points", -175, "PE", 23800),  # round(-3.5) = -4 (half-even)
        ("pct_otm", 1, "CE", 24250),  # 24240 → 24250
        ("pct_otm", 1, "PE", 23750),  # 23760 → 23750
    ],
)
def test_strike_rules(by: str, value: float, kind: str, want: int) -> None:
    sel = StrikeSel.model_validate({"by": by, "value": value})
    got = StrikeResolver().select(sel, ContractKind(kind), D("24010"), D(50))
    assert got == D(want)


def _chain(ce: dict[int, dict[str, Any]], pe: dict[int, dict[str, Any]] | None = None) -> ChainView:
    strikes: dict[str, Any] = {}
    for s, q in ce.items():
        strikes.setdefault(str(s), {})["ce"] = {"security_id": f"c{s}", **q}
    for s, q in (pe or {}).items():
        strikes.setdefault(str(s), {})["pe"] = {"security_id": f"p{s}", **q}
    return ChainView.from_chain(OptionChain.model_validate({"strikes": strikes}))


def test_premium_scans_otm_side_for_closest() -> None:
    ce = {24000 + 50 * k: {"last_price": 200 - 30 * k} for k in range(7)}  # 200,170,…,20
    ce[24400] = {"last_price": 49}  # beyond the early-break point; never reached
    sel = StrikeSel(by="premium", value=55)
    got = StrikeResolver().select(sel, ContractKind.CE, D("24010"), D(50), chain=_chain(ce))
    assert got == D(24250)  # LTP 50 (err 5) beats 80 (err 25)
    pe = {24000 - 50 * k: {"last_price": 190 - 30 * k} for k in range(6)}
    got_pe = StrikeResolver().select(
        StrikeSel(by="premium", value=100), ContractKind.PE, D("24010"), D(50), chain=_chain({}, pe)
    )
    assert got_pe == D(23850)  # LTP 100


def test_premium_skips_missing_quotes_and_needs_chain() -> None:
    ce = {24000: {"last_price": None}, 24050: {"last_price": 120}, 24100: {"last_price": 90}}
    got = StrikeResolver().select(
        StrikeSel(by="premium", value=200), ContractKind.CE, D(24000), D(50), chain=_chain(ce)
    )
    assert got == D(24050)
    with pytest.raises(ValueError, match="needs the option chain"):
        StrikeResolver().select(StrikeSel(by="premium", value=1), ContractKind.CE, D(1), D(50))


def test_delta_prefers_chain_greeks_then_iv_then_ltp() -> None:
    ce = {
        24000: {"last_price": 150, "greeks": {"delta": "0.52"}},
        24050: {"last_price": 120, "greeks": {"delta": "0.45"}},
        24100: {"last_price": 95, "greeks": {"delta": "0.31"}},
        24150: {"last_price": 70, "greeks": {"delta": "0.22"}},
        24200: {"last_price": 50, "greeks": {"delta": "0.15"}},
    }
    sel = StrikeSel(by="delta", value=0.3)
    got = StrikeResolver().select(
        sel, ContractKind.CE, D(24000), D(50), chain=_chain(ce), t_years=0.01
    )
    assert got == D(24100)
    # IV-only and LTP-only quotes fall back to Black-Scholes
    t, spot = 5 / 365, 24000.0
    pe_strikes = range(24000, 23000, -50)
    pe = {
        s: {"last_price": round(bs_price(spot, s, t, 0.065, 0.14, False), 2), "iv": "14"}
        for s in pe_strikes
    }
    want = min(
        pe_strikes, key=lambda s: abs(abs(bs_delta(spot, s, t, 0.065, 0.14, False) or 0) - 0.2)
    )
    got_pe = StrikeResolver().select(
        StrikeSel(by="delta", value=0.2),
        ContractKind.PE,
        D(24000),
        D(50),
        chain=_chain({}, pe),
        t_years=t,
    )
    assert got_pe == D(want)
    pe_ltp = {s: {"last_price": q["last_price"]} for s, q in pe.items()}
    got_ltp = StrikeResolver().select(
        StrikeSel(by="delta", value=0.2),
        ContractKind.PE,
        D(24000),
        D(50),
        chain=_chain({}, pe_ltp),
        t_years=t,
    )
    assert got_ltp == D(want)


def test_implied_vol_roundtrip() -> None:
    p = bs_price(24000, 24200, 7 / 365, 0.065, 0.13, True)
    iv = implied_vol(p, 24000, 24200, 7 / 365, 0.065, True)
    assert iv is not None and abs(iv - 0.13) < 1e-5
    assert implied_vol(0.0, 24000, 24200, 0.02, 0.065, True) is None


# ---------- legs ----------


NOW = datetime.combine(MON, time(9, 20), tzinfo=IST)


async def test_resolve_straddle_and_futures() -> None:
    legs = [
        Leg(id="CE", action="sell", instrument="CE"),
        Leg(id="PE", action="sell", instrument="PE", lots=2),
        Leg(id="F", action="buy", instrument="FUT", expiry=ExpirySel(by="monthly")),
    ]
    out = await resolve_legs(
        legs, strategy_lots=3, universe=U, ref_price=D("24010"), now=NOW, calendar=CAL,
        session_close=time(15, 30),
    )  # fmt: skip
    ce, pe, fut = out
    assert (ce.contract.strike, ce.contract.expiry, ce.qty) == (D(24000), date(2026, 12, 22), 195)
    assert (pe.contract.kind, pe.lots, pe.qty) == (ContractKind.PE, 6, 390)
    assert (fut.contract.kind, fut.contract.expiry) == (ContractKind.FUT, date(2026, 12, 29))
    assert fut.is_hedge and not ce.is_hedge


async def test_resolve_premium_fetches_chain_once_per_expiry() -> None:
    calls: list[date] = []
    view = _chain({24000 + 50 * k: {"last_price": 200 - 30 * k} for k in range(7)})

    async def chain_for(expiry: date) -> ChainView:
        calls.append(expiry)
        return view

    legs = [
        Leg(id="A", action="sell", instrument="CE", strike=StrikeSel(by="premium", value=50)),
        Leg(id="B", action="buy", instrument="CE", strike=StrikeSel(by="premium", value=20)),
    ]
    out = await resolve_legs(
        legs, strategy_lots=1, universe=U, ref_price=D(24010), now=NOW, calendar=CAL,
        session_close=time(15, 30), chain_for=chain_for,
    )  # fmt: skip
    assert [r.contract.strike for r in out] == [D(24250), D(24300)]
    assert calls == [date(2026, 12, 22)]


@pytest.mark.parametrize(
    ("leg", "msg"),
    [
        (Leg(id="X", action="buy", instrument="CE", strike=StrikeSel(value=40)), "isn't listed"),
        (
            Leg(id="X", action="buy", instrument="CE", expiry=ExpirySel(n=3, by="monthly")),
            "no monthly",
        ),
        (
            Leg(id="X", action="buy", instrument="CE", strike=StrikeSel(by="delta", value=0.3)),
            "chain",
        ),
    ],
)
async def test_resolve_errors(leg: Leg, msg: str) -> None:
    with pytest.raises(ResolveError, match=msg):
        await resolve_legs(
            [leg], strategy_lots=1, universe=U, ref_price=D(24010), now=NOW, calendar=CAL,
            session_close=time(15, 30),
        )  # fmt: skip
