from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest
import respx

from app.broker.indstocks.client import IndstocksClient
from app.broker.indstocks.errors import RateLimitError, TokenError, ValidationError
from app.broker.indstocks.ratelimit import RateLimiter
from app.core.enums import (
    CandleInterval,
    Exchange,
    InstrumentSource,
    OptionChainSegment,
    Product,
    Segment,
    Side,
)
from app.instruments.ids import ScripRef
from tests.conftest import BASE, TOKEN, fixture_text


@respx.mock
async def test_auth_header_has_no_bearer(client: IndstocksClient) -> None:
    route = respx.get(f"{BASE}/user/profile").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"user_id": "u1"}})
    )
    p = await client.get_profile()
    assert p.user_id == "u1"
    assert route.calls[0].request.headers["authorization"] == TOKEN


@respx.mock
async def test_funds_decimal(client: IndstocksClient) -> None:
    respx.get(f"{BASE}/funds").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "sod_balance": 100000.55,
                    "detailed_avl_balance": {"option_buy": 50000, "future": "1,00,000.5"},
                },
            },
        )
    )
    f = await client.get_funds()
    assert f.sod_balance == Decimal("100000.55")
    assert f.detailed_avl_balance is not None
    assert f.detailed_avl_balance.future == Decimal("100000.5")


@respx.mock
async def test_quotes_params_and_partial_errors(client: IndstocksClient) -> None:
    route = respx.get(f"{BASE}/market/quotes/full").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "success",
                "data": {"NSE_2885": {"live_price": 1500.5, "52week_high": 1600, "volume": 1000}},
                "errors": {"NFO_54751": {"error_code": "QUOTE_NOT_AVAILABLE", "message": "n/a"}},
            },
        )
    )
    refs = [ScripRef.parse("NSE_2885"), ScripRef.parse("NFO_54751")]
    res = await client.get_quotes(refs)
    assert route.calls[0].request.url.params["scrip-codes"] == "NSE_2885,NFO_54751"
    assert res.data["NSE_2885"].live_price == Decimal("1500.5")
    assert res.data["NSE_2885"].week52_high == Decimal(1600)
    assert res.errors["NFO_54751"].error_code == "QUOTE_NOT_AVAILABLE"


@respx.mock
async def test_depth_strings_with_commas(client: IndstocksClient) -> None:
    respx.get(f"{BASE}/market/quotes/mkt").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "NSE_2885": {
                        "market_depth": {
                            "NSE_2885": {
                                "aggregate": {"total_buy": "1,20,000", "total_sell": "90,000"},
                                "depth": [
                                    {
                                        "buy": {"quantity": "1,500", "price": "1,500.50"},
                                        "sell": {"quantity": "200", "price": "1,500.60"},
                                    }
                                ],
                            }
                        }
                    }
                },
            },
        )
    )
    res = await client.get_quotes([ScripRef.parse("NSE_2885")], "mkt")
    md = res.data["NSE_2885"].market_depth
    assert isinstance(md, dict)
    lvl = md["NSE_2885"].depth[0]
    assert lvl.buy is not None and lvl.buy.price == Decimal("1500.50")


async def test_quotes_limit(client: IndstocksClient) -> None:
    refs = [ScripRef.parse(f"NSE_{i}") for i in range(1001)]
    with pytest.raises(ValueError):
        await client.get_quotes(refs)


@respx.mock
async def test_historical_ms_in_seconds_out(client: IndstocksClient) -> None:
    route = respx.get(f"{BASE}/market/historical/5minute").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "NIDX_40000001": {
                        "candles": [
                            {
                                "ts": 1797738300,
                                "o": 26000.1,
                                "h": 26010,
                                "l": 25990,
                                "c": 26005,
                                "v": 0,
                            }
                        ]
                    }
                },
                "errors": {},
            },
        )
    )
    start = datetime(2026, 12, 18, 3, 45, tzinfo=UTC)
    end = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
    res = await client.get_historical(
        [ScripRef.parse("NIDX_40000001")], CandleInterval.M5, start, end
    )
    params = route.calls[0].request.url.params
    assert params["start_time"] == str(int(start.timestamp() * 1000))
    assert params["end_time"] == str(int(end.timestamp() * 1000))
    c = res.data["NIDX_40000001"].candles
    assert c is not None and c[0].o == Decimal("26000.1")
    assert c[0].open_time == datetime.fromtimestamp(1797738300, tz=UTC)


@respx.mock
async def test_historical_null_candles(client: IndstocksClient) -> None:
    respx.get(f"{BASE}/market/historical/1day").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {"NSE_1": {"candles": None}},
                "errors": {"NSE_2": {"error_code": "DATA_NOT_AVAILABLE"}},
            },
        )
    )
    res = await client.get_historical(
        [ScripRef.parse("NSE_1"), ScripRef.parse("NSE_2")],
        CandleInterval.D1,
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 2, 1, tzinfo=UTC),
    )
    assert res.data["NSE_1"].candles is None
    assert res.errors["NSE_2"].error_code == "DATA_NOT_AVAILABLE"


@respx.mock
async def test_instruments_csv(client: IndstocksClient) -> None:
    route = respx.get(f"{BASE}/market/instruments").mock(
        return_value=httpx.Response(200, text=fixture_text("instruments_index.csv"))
    )
    text = await client.get_instruments_csv(InstrumentSource.INDEX)
    assert text.startswith("EXCH,SEGMENT,SECURITY_ID")
    assert route.calls[0].request.url.params["source"] == "index"


@respx.mock
async def test_option_chain(client: IndstocksClient) -> None:
    route = respx.get(f"{BASE}/market/option-chain").mock(
        return_value=httpx.Response(200, text=fixture_text("option_chain.json"))
    )
    ch = await client.get_option_chain(
        Exchange.NSE, OptionChainSegment.INDEX, "40000001", date(2026, 12, 24), 3
    )
    p = route.calls[0].request.url.params
    assert p["underlying-scrip"] == "40000001"
    assert p["expiry"] == "2026-12-24"
    assert p["strike_count"] == "3"
    strikes = [k for k, _ in ch.sorted_strikes()]
    assert strikes == [Decimal(25950), Decimal(26000), Decimal(26050)]
    row = dict(ch.sorted_strikes())[Decimal(26050)]
    assert row.ce is not None and row.ce.security_id == "51021"
    assert row.ce.oi_change == 200
    assert row.ce.greeks is not None and row.ce.greeks.delta == Decimal("0.42")
    assert dict(ch.sorted_strikes())[Decimal(25950)].pe is None
    assert ch.pcr() == Decimal("1.2857")  # (1500+3000)/(1000+2000+500)


@respx.mock
async def test_option_chain_error_shape(client: IndstocksClient) -> None:
    respx.get(f"{BASE}/market/option-chain").mock(
        return_value=httpx.Response(
            400,
            json={
                "message": "Bad Request",
                "debug_info": "Invalid exchange, segment, underlying-scrip or expiry passed",
            },
        )
    )
    with pytest.raises(ValidationError, match="Invalid exchange"):
        await client.get_option_chain(
            Exchange.NSE, OptionChainSegment.INDEX, "1", date(2026, 12, 24)
        )


@respx.mock
async def test_contracts_and_expiries(client: IndstocksClient) -> None:
    respx.get(f"{BASE}/market/instruments/expiries").mock(
        return_value=httpx.Response(
            200, json={"status": "success", "data": ["2026-12-30", "2026-12-24"]}
        )
    )
    route = respx.get(f"{BASE}/market/instruments/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "count": 1,
                    "page": 1,
                    "page_size": 100,
                    "instruments": [
                        {
                            "security_id": 51011,
                            "trading_symbol": "NIFTY24DEC26C26000",
                            "expiry": "2026-12-24",
                            "lot_size": 75,
                            "strike_price": 26000,
                            "option_type": "CE",
                        }
                    ],
                },
            },
        )
    )
    assert await client.get_expiries("NIFTY", Segment.DERIVATIVE) == [
        date(2026, 12, 24),
        date(2026, 12, 30),
    ]
    page = await client.search_contracts(
        "NIFTY",
        Segment.DERIVATIVE,
        instrument_type="OPTIDX",
        expiry=date(2026, 12, 24),
        option_type="CE",
        page_size=500,
    )
    assert route.calls[0].request.url.params["page_size"] == "100"
    assert page.instruments[0].security_id == "51011"
    assert page.instruments[0].lot_size == 75
    with pytest.raises(ValueError):
        await client.get_expiries("RELIANCE", Segment.EQUITY)


@respx.mock
async def test_positions_params(client: IndstocksClient) -> None:
    route = respx.get(f"{BASE}/portfolio/positions").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "success",
                "data": [
                    {
                        "security_id": 51011,
                        "net_qty": -75,
                        "avg_price": 110.5,
                        "product": "INTRADAY",
                        "day_buy_qty": None,
                    }
                ],
            },
        )
    )
    rows = await client.get_positions(Segment.DERIVATIVE, Product.INTRADAY)
    p = route.calls[0].request.url.params
    assert (p["segment"], p["product"]) == ("derivative", "intraday")
    assert rows[0].net_qty == -75 and rows[0].security_id == "51011"
    with pytest.raises(ValueError):
        await client.get_positions(product=Product.INTRADAY)


@respx.mock
async def test_order_book_and_trade_book(client: IndstocksClient) -> None:
    respx.get(f"{BASE}/order-book").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "success",
                "data": [
                    {
                        "id": "DRV-1",
                        "status": "SUCCESS",
                        "requested_price": "110.50",
                        "traded_qty": 75,
                        "created_at": "2026-12-18T09:20:01+05:30",
                        "remarks": "IA:abc:dep",
                    }
                ],
            },
        )
    )
    tb = respx.get(f"{BASE}/trade-book").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "success",
                "data": [{"fill_id": 9, "exch_order_id": 1, "quantity": 75, "price": 110.5}],
            },
        )
    )
    (o,) = await client.get_order_book()
    assert o.requested_price == Decimal("110.50")
    assert o.created_at is not None and o.created_at.utcoffset() is not None
    (t,) = await client.get_trade_book(Segment.DERIVATIVE)
    assert tb.calls[0].request.url.params["segment"] == "DERIVATIVE"
    assert t.fill_id == "9"


@respx.mock
async def test_margin_is_get_with_camelcase_json_body(client: IndstocksClient) -> None:
    route = respx.get(f"{BASE}/margin").mock(
        return_value=httpx.Response(
            200, json={"status": "success", "data": {"total_margin": 150000.5, "charges": None}}
        )
    )
    m = await client.get_margin(
        segment=Segment.COMMODITY,
        exchange=Exchange.MCX,
        security_id="495214",
        side=Side.BUY,
        quantity=1,
        price=None,
        product=Product.MARGIN,
    )
    req = route.calls[0].request
    assert req.method == "GET"
    assert json.loads(req.content) == {
        "segment": "COMMODITY",
        "exchange": "MCX",
        "securityID": "495214",
        "txnType": "BUY",
        "quantity": "1",
        "price": "0",
        "product": "MARGIN",
    }
    assert m.total_margin == Decimal("150000.5")
    assert m.charges is None


@respx.mock
async def test_429_backoff_then_success(client: IndstocksClient) -> None:
    route = respx.get(f"{BASE}/funds").mock(
        side_effect=[
            httpx.Response(429, json={"error": "Rate limit exceeded", "success": False}),
            httpx.Response(200, json={"status": "success", "data": {}}),
        ]
    )
    await client.get_funds()
    assert route.call_count == 2


@respx.mock
async def test_429_gives_up(client: IndstocksClient) -> None:
    route = respx.get(f"{BASE}/funds").mock(
        return_value=httpx.Response(429, json={"error": "Rate limit exceeded", "success": False})
    )
    with pytest.raises(RateLimitError):
        await client.get_funds()
    assert route.call_count == 4


@respx.mock
async def test_token_rejection_refresh_once(fast_limiter: RateLimiter) -> None:
    tokens = iter(["old", "new"])
    current = {"t": next(tokens)}
    calls = {"n": 0}

    async def provider() -> str:
        return current["t"]

    async def rejected() -> bool:
        calls["n"] += 1
        current["t"] = next(tokens)
        return True

    route = respx.get(f"{BASE}/funds").mock(
        side_effect=[
            httpx.Response(
                403, json={"status": "error", "message": "expired", "error_type": "TokenException"}
            ),
            httpx.Response(200, json={"status": "success", "data": {}}),
        ]
    )
    async with httpx.AsyncClient() as http:
        c = IndstocksClient(
            base_url=BASE,
            token_provider=provider,
            limiter=fast_limiter,
            http=http,
            on_token_rejected=rejected,
        )
        await c.get_funds()
    assert calls["n"] == 1
    assert [r.request.headers["authorization"] for r in route.calls] == ["old", "new"]


@respx.mock
async def test_token_rejection_does_not_loop(fast_limiter: RateLimiter) -> None:
    async def provider() -> str:
        return "t"

    async def rejected() -> bool:
        return True

    route = respx.get(f"{BASE}/funds").mock(
        return_value=httpx.Response(
            403, json={"status": "error", "message": "expired", "error_type": "TokenException"}
        )
    )
    async with httpx.AsyncClient() as http:
        c = IndstocksClient(
            base_url=BASE,
            token_provider=provider,
            limiter=fast_limiter,
            http=http,
            on_token_rejected=rejected,
        )
        with pytest.raises(TokenError):
            await c.get_funds()
    assert route.call_count == 2


@respx.mock
async def test_error_envelope_with_200(client: IndstocksClient) -> None:
    respx.get(f"{BASE}/funds").mock(
        return_value=httpx.Response(
            200,
            json={"status": "error", "message": "bad", "error_type": "RequestValidationException"},
        )
    )
    with pytest.raises(ValidationError):
        await client.get_funds()


async def test_order_writes_are_forbidden(client: IndstocksClient) -> None:
    from app.broker.indstocks.ratelimit import RateCategory

    for path in ("/order", "/order/modify", "/order/cancel", "/smart/order"):
        with pytest.raises(RuntimeError, match="not allowed"):
            await client._send("POST", path, RateCategory.ORDERS)


def test_client_has_no_order_write_methods() -> None:
    names = {n for n in dir(IndstocksClient) if not n.startswith("_")}
    assert not {n for n in names if any(w in n for w in ("place", "modify", "cancel"))}
