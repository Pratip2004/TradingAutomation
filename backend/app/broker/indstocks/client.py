"""Thin async REST client for INDstocks. One method per endpoint.

Phase 1 is READ-ONLY: no order write endpoint exists in this class. Order writes are
added in Phase 8 and must only ever be reachable through the OMS (rule 4).
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, TypeVar

import httpx
from pydantic import BaseModel, TypeAdapter

from app.broker.indstocks.errors import (
    IndstocksError,
    RateLimitError,
    TokenError,
    TransportError,
    parse_error,
)
from app.broker.indstocks.models import (
    ContractSearchPage,
    Funds,
    HistoricalResult,
    Holding,
    MarginResult,
    OptionChain,
    OrderBookEntry,
    Position,
    Profile,
    QuotesResult,
    TradeBookEntry,
)
from app.broker.indstocks.ratelimit import RateCategory, RateLimiter
from app.core.clock import to_epoch_ms
from app.core.enums import (
    CandleInterval,
    Exchange,
    InstrumentSource,
    OptionChainSegment,
    Product,
    Segment,
    Side,
)
from app.core.logging import get_logger
from app.core.secrets import mask_mapping
from app.instruments.ids import ScripRef, join_rest
from app.instruments.parsing import parse_expiry

log = get_logger(__name__)

TokenProvider = Callable[[], Awaitable[str]]
TokenRejectedHook = Callable[[], Awaitable[bool]]
M = TypeVar("M", bound=BaseModel)

MAX_QUOTE_CODES = 1000
MAX_HISTORICAL_CODES = 5
MAX_STRIKE_COUNT = 50
MAX_CONTRACT_PAGE_SIZE = 100

# Paths that must never be called through this client in Phase 1 (rule 1).
_FORBIDDEN_WRITE_PREFIXES = ("/order", "/smart/order")

QuoteMode = Literal["ltp", "full", "mkt"]


class IndstocksClient:
    def __init__(
        self,
        *,
        base_url: str,
        token_provider: TokenProvider,
        limiter: RateLimiter,
        http: httpx.AsyncClient | None = None,
        timeout_s: float = 10.0,
        on_token_rejected: TokenRejectedHook | None = None,
        max_429_retries: int = 3,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._token_provider = token_provider
        self._limiter = limiter
        self._own_http = http is None
        self._http = http or httpx.AsyncClient(timeout=timeout_s, http2=False)
        self._on_token_rejected = on_token_rejected
        self._max_429 = max_429_retries
        self._sleep = sleep

    async def aclose(self) -> None:
        if self._own_http:
            await self._http.aclose()

    async def __aenter__(self) -> IndstocksClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ core

    async def _send(
        self,
        method: str,
        path: str,
        category: RateCategory,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        if method != "GET" and path.startswith(_FORBIDDEN_WRITE_PREFIXES):
            raise RuntimeError(f"order write {method} {path} is not allowed in this client")
        url = f"{self._base}{path}"
        token_retry_used = False
        attempt = 0
        while True:
            await self._limiter.acquire(category)
            token = await self._token_provider()
            headers = {"Authorization": token, "Accept": "application/json"}
            log.debug(
                "indstocks_request",
                method=method,
                path=path,
                params=mask_mapping(params or {}),
                body=mask_mapping(json_body or {}),
            )
            try:
                # GET-with-JSON-body (/margin, /order, /order/trades) needs request().
                resp = await self._http.request(
                    method, url, params=params, json=json_body, headers=headers
                )
            except httpx.TimeoutException as e:
                raise TransportError(f"timeout calling {path}") from e
            except httpx.HTTPError as e:
                raise TransportError(f"transport error calling {path}: {e}") from e

            log.debug("indstocks_response", path=path, status=resp.status_code)
            if 200 <= resp.status_code < 300:
                return resp
            err = parse_error(resp.status_code, resp.content)
            if isinstance(err, RateLimitError) and attempt < self._max_429:
                delay = min(8.0, 0.5 * 2**attempt) + random.uniform(0, 0.25)  # noqa: S311
                attempt += 1
                log.warning("indstocks_429_backoff", path=path, attempt=attempt, delay=delay)
                await self._sleep(delay)
                continue
            if isinstance(err, TokenError) and not token_retry_used and self._on_token_rejected:
                token_retry_used = True
                log.warning("indstocks_token_rejected", path=path)
                if await self._on_token_rejected():
                    continue
            raise err

    async def _get_json(
        self,
        path: str,
        category: RateCategory,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        resp = await self._send("GET", path, category, params=params, json_body=json_body)
        try:
            payload = resp.json()
        except ValueError as e:
            raise IndstocksError(
                f"non-JSON response from {path}", http_status=resp.status_code
            ) from e
        if not isinstance(payload, dict):
            raise IndstocksError(f"unexpected payload type from {path}")
        if payload.get("status") == "error" or payload.get("success") is False:
            raise parse_error(resp.status_code if resp.status_code >= 400 else 400, resp.content)
        return payload

    @staticmethod
    def _data(payload: dict[str, Any]) -> Any:
        return payload.get("data", payload)

    @staticmethod
    def _as(model: type[M], data: Any) -> M:
        return model.model_validate(data)

    # ------------------------------------------------------------------ user

    async def get_profile(self) -> Profile:
        p = await self._get_json("/user/profile", RateCategory.NON_TRADING)
        return self._as(Profile, self._data(p))

    async def get_funds(self) -> Funds:
        p = await self._get_json("/funds", RateCategory.NON_TRADING)
        return self._as(Funds, self._data(p))

    # ------------------------------------------------------------------ quotes

    async def get_quotes(self, refs: Sequence[ScripRef], mode: QuoteMode = "full") -> QuotesResult:
        if not refs:
            return QuotesResult()
        if len(refs) > MAX_QUOTE_CODES:
            raise ValueError(f"max {MAX_QUOTE_CODES} scrip codes per call")
        p = await self._get_json(
            f"/market/quotes/{mode}",
            RateCategory.QUOTES,
            params={"scrip-codes": join_rest(list(refs))},
        )
        return QuotesResult.model_validate(
            {"data": p.get("data") or {}, "errors": p.get("errors") or {}}
        )

    # ------------------------------------------------------------------ historical

    async def get_historical(
        self,
        refs: Sequence[ScripRef],
        interval: CandleInterval,
        start: datetime,
        end: datetime,
    ) -> HistoricalResult:
        """`start` inclusive, `end` exclusive. Caller must chunk to the max window."""
        if not refs or len(refs) > MAX_HISTORICAL_CODES:
            raise ValueError(f"1..{MAX_HISTORICAL_CODES} scrip codes per call")
        if end <= start:
            raise ValueError("end must be after start")
        p = await self._get_json(
            f"/market/historical/{interval.value}",
            RateCategory.DATA,
            params={
                "scrip-codes": join_rest(list(refs)),
                "start_time": to_epoch_ms(start),
                "end_time": to_epoch_ms(end),
            },
        )
        return HistoricalResult.model_validate(
            {"data": p.get("data") or {}, "errors": p.get("errors") or {}}
        )

    # ------------------------------------------------------------------ instruments

    async def get_instruments_csv(self, source: InstrumentSource) -> str:
        resp = await self._send(
            "GET", "/market/instruments", RateCategory.DATA, params={"source": source.value}
        )
        return resp.text

    async def search_contracts(
        self,
        underlying: str,
        segment: Segment,
        *,
        instrument_type: str | None = None,
        expiry: date | None = None,
        strike_from: Decimal | None = None,
        strike_to: Decimal | None = None,
        option_type: Literal["CE", "PE"] | None = None,
        page: int = 1,
        page_size: int = MAX_CONTRACT_PAGE_SIZE,
    ) -> ContractSearchPage:
        if segment is Segment.EQUITY:
            raise ValueError("contracts endpoints support DERIVATIVE/COMMODITY only")
        params: dict[str, Any] = {
            "underlying": underlying,
            "segment": segment.value,
            "page": page,
            "page_size": min(page_size, MAX_CONTRACT_PAGE_SIZE),
        }
        if instrument_type:
            params["instrument_type"] = instrument_type
        if expiry:
            params["expiry"] = expiry.isoformat()
        if strike_from is not None:
            params["strike_from"] = str(strike_from)
        if strike_to is not None:
            params["strike_to"] = str(strike_to)
        if option_type:
            params["option_type"] = option_type
        p = await self._get_json("/market/instruments/search", RateCategory.DATA, params=params)
        return ContractSearchPage.model_validate(self._data(p))

    async def get_expiries(self, underlying: str, segment: Segment) -> list[date]:
        if segment is Segment.EQUITY:
            raise ValueError("contracts endpoints support DERIVATIVE/COMMODITY only")
        p = await self._get_json(
            "/market/instruments/expiries",
            RateCategory.DATA,
            params={"underlying": underlying, "segment": segment.value},
        )
        raw = self._data(p)
        if not isinstance(raw, list):
            raise IndstocksError("expiries: expected a list")
        out: list[date] = []
        for item in raw:
            d = parse_expiry(str(item))
            if d is None:
                raise IndstocksError(f"expiries: unparseable date {item!r}")
            out.append(d)
        return sorted(out)

    # ------------------------------------------------------------------ option chain

    async def get_option_chain(
        self,
        exchange: Exchange,
        segment: OptionChainSegment,
        underlying_security_id: str,
        expiry: date,
        strike_count: int = 10,
    ) -> OptionChain:
        if not 1 <= strike_count <= MAX_STRIKE_COUNT:
            raise ValueError(f"strike_count must be 1..{MAX_STRIKE_COUNT}")
        p = await self._get_json(
            "/market/option-chain",
            RateCategory.DATA,
            params={
                "exchange": exchange.value,
                "segment": segment.value,
                "underlying-scrip": underlying_security_id,
                "expiry": expiry.isoformat(),
                "strike_count": strike_count,
            },
        )
        return OptionChain.model_validate(self._data(p))

    # ------------------------------------------------------------------ portfolio

    async def get_positions(
        self, segment: Segment | None = None, product: Product | None = None
    ) -> list[Position]:
        if product is not None and segment is None:
            raise ValueError("product requires segment (API returns 400 otherwise)")
        params: dict[str, Any] = {}
        if segment:
            params["segment"] = segment.value.lower()
        if product:
            params["product"] = product.value.lower()
        p = await self._get_json("/portfolio/positions", RateCategory.NON_TRADING, params=params)
        return TypeAdapter(list[Position]).validate_python(self._data(p) or [])

    async def get_holdings(self) -> list[Holding]:
        p = await self._get_json("/portfolio/holdings", RateCategory.NON_TRADING)
        return TypeAdapter(list[Holding]).validate_python(self._data(p) or [])

    async def get_order_book(self) -> list[OrderBookEntry]:
        p = await self._get_json("/order-book", RateCategory.NON_TRADING)
        return TypeAdapter(list[OrderBookEntry]).validate_python(self._data(p) or [])

    async def get_trade_book(self, segment: Segment) -> list[TradeBookEntry]:
        p = await self._get_json(
            "/trade-book", RateCategory.NON_TRADING, params={"segment": segment.value}
        )
        return TypeAdapter(list[TradeBookEntry]).validate_python(self._data(p) or [])

    # ------------------------------------------------------------------ margin

    async def get_margin(
        self,
        *,
        segment: Segment,
        exchange: Exchange,
        security_id: str,
        side: Side,
        quantity: int,
        price: Decimal | None,
        product: Product,
    ) -> MarginResult:
        """GET with a JSON body (camelCase keys). price None/0 → live price."""
        body = {
            "segment": segment.value,
            "exchange": exchange.value,
            "securityID": security_id,
            "txnType": side.value,
            "quantity": str(quantity),
            "price": "0" if price is None else str(price),
            "product": product.value,
        }
        p = await self._get_json("/margin", RateCategory.NON_TRADING, json_body=body)
        return MarginResult.model_validate(self._data(p))
