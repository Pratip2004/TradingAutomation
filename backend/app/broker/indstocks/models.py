"""Typed response models for INDstocks REST (read-only endpoints, Phase 1).

Field names follow the docs (verified 2026-12-20). `extra="allow"` because the API is
young and adds fields; unknown fields are kept, never relied upon.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from app.core.money import to_decimal


def _opt_decimal(v: Any) -> Decimal | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    return to_decimal(v)


Money = Annotated[Decimal, BeforeValidator(to_decimal)]
OptMoney = Annotated[Decimal | None, BeforeValidator(_opt_decimal)]


def _opt_int(v: Any) -> int | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    return int(to_decimal(v))


OptInt = Annotated[int | None, BeforeValidator(_opt_int)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True, frozen=True)


# ---------- token ----------


class TokenResponse(_Model):
    token: str
    expires_in: int  # absolute unix seconds per docs

    def expires_at(self, now: datetime) -> datetime:
        # Defensive: if a relative value ever comes back, treat as seconds-from-now.
        if self.expires_in < 1_000_000_000:
            return datetime.fromtimestamp(now.timestamp() + self.expires_in, tz=UTC)
        return datetime.fromtimestamp(self.expires_in, tz=UTC)


# ---------- user ----------


class Profile(_Model):
    user_id: str
    email: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    demat_id: str | None = None
    ucc: str | None = None
    is_nse_onboarded: bool | None = None
    is_bse_onboarded: bool | None = None
    is_nse_fno_onboarded: bool | None = None
    is_bse_fno_onboarded: bool | None = None
    is_ddpi_active: bool | None = None


class DetailedAvailableBalance(_Model):
    option_sell: OptMoney = None
    future: OptMoney = None
    option_buy: OptMoney = None
    comm_option_buy: OptMoney = None
    eq_mis: OptMoney = None
    eq_cnc: OptMoney = None
    eq_mtf: OptMoney = None


class Funds(_Model):
    sod_balance: OptMoney = None
    pledge_received: OptMoney = None
    pledge_remained: OptMoney = None
    detailed_avl_balance: DetailedAvailableBalance | None = None
    withdrawal_balance: OptMoney = None
    funds_added: OptMoney = None
    funds_withdrawn: OptMoney = None
    realized_pnl: OptMoney = None
    unrealized_pnl: OptMoney = None
    brokerage: OptMoney = None
    eq_charges: OptMoney = None
    fno_charges: OptMoney = None


# ---------- quotes ----------


class DepthSide(_Model):
    quantity: OptMoney = None
    price: OptMoney = None


class DepthLevel(_Model):
    buy: DepthSide | None = None
    sell: DepthSide | None = None


class DepthAggregate(_Model):
    total_buy: OptMoney = None
    total_sell: OptMoney = None
    buy_percentage: OptMoney = None
    sell_percentage: OptMoney = None


class MarketDepth(_Model):
    aggregate: DepthAggregate | None = None
    depth: list[DepthLevel] = Field(default_factory=list)


class Quote(_Model):
    """Union of ltp / full / mkt shapes; fields absent for a mode are None."""

    live_price: OptMoney = None
    day_change: OptMoney = None
    day_change_percentage: OptMoney = None
    day_low: OptMoney = None
    day_high: OptMoney = None
    day_open: OptMoney = None
    prev_close: OptMoney = None
    week52_high: OptMoney = Field(default=None, alias="52week_high")
    week52_low: OptMoney = Field(default=None, alias="52week_low")
    upper_circuit: OptMoney = None
    lower_circuit: OptMoney = None
    volume: OptInt = None
    market_depth: dict[str, MarketDepth] | MarketDepth | None = None


class ItemError(_Model):
    error_code: str | None = None
    message: str | None = None


class QuotesResult(_Model):
    data: dict[str, Quote] = Field(default_factory=dict)
    errors: dict[str, ItemError] = Field(default_factory=dict)


# ---------- historical ----------


class Candle(_Model):
    ts: int  # open time, epoch SECONDS
    o: Money
    h: Money
    l: Money  # noqa: E741
    c: Money
    v: int = 0

    @field_validator("v", mode="before")
    @classmethod
    def _vol(cls, v: Any) -> int:
        return 0 if v is None else int(to_decimal(v))

    @property
    def open_time(self) -> datetime:
        return datetime.fromtimestamp(self.ts, tz=UTC)


class CandleSeries(_Model):
    candles: list[Candle] | None = None


class HistoricalResult(_Model):
    data: dict[str, CandleSeries] = Field(default_factory=dict)
    errors: dict[str, ItemError] = Field(default_factory=dict)


# ---------- contracts ----------


def _parse_date(v: Any) -> Any:
    if isinstance(v, str):
        from app.instruments.parsing import parse_expiry

        d = parse_expiry(v)
        if d is None:
            raise ValueError(f"unparseable date {v!r}")
        return d
    return v


ApiDate = Annotated[date, BeforeValidator(_parse_date)]


class Contract(_Model):
    security_id: str
    trading_symbol: str
    expiry: ApiDate | None = None
    lot_size: OptInt = None
    strike_price: OptMoney = None
    option_type: str | None = None

    @field_validator("security_id", mode="before")
    @classmethod
    def _sid(cls, v: Any) -> str:
        return str(v)


class ContractSearchPage(_Model):
    count: int = 0
    page: int = 1
    page_size: int = 50
    instruments: list[Contract] = Field(default_factory=list)


# ---------- option chain ----------


class Greeks(_Model):
    delta: OptMoney = None
    gamma: OptMoney = None
    theta: OptMoney = None
    vega: OptMoney = None


class OptionLeg(_Model):
    security_id: str
    trading_symbol: str | None = None
    last_price: OptMoney = None
    previous_close_price: OptMoney = None
    oi: OptInt = None
    previous_oi: OptInt = None
    volume: OptInt = None
    top_bid_price: OptMoney = None
    top_bid_quantity: OptInt = None
    top_ask_price: OptMoney = None
    top_ask_quantity: OptInt = None
    iv: OptMoney = None  # percent: 10.5 == 10.5%
    greeks: Greeks | None = None

    @field_validator("security_id", mode="before")
    @classmethod
    def _sid(cls, v: Any) -> str:
        return str(v)

    @property
    def oi_change(self) -> int | None:
        if self.oi is None or self.previous_oi is None:
            return None
        return self.oi - self.previous_oi


class StrikeRow(_Model):
    ce: OptionLeg | None = None
    pe: OptionLeg | None = None


class OptionChain(_Model):
    underlying_ltp: OptMoney = None
    expiry: ApiDate | None = None
    strikes: dict[str, StrikeRow] = Field(default_factory=dict)

    def sorted_strikes(self) -> list[tuple[Decimal, StrikeRow]]:
        return sorted(((to_decimal(k), v) for k, v in self.strikes.items()), key=lambda x: x[0])

    def pcr(self) -> Decimal | None:
        ce = sum((r.ce.oi or 0) for r in self.strikes.values() if r.ce)
        pe = sum((r.pe.oi or 0) for r in self.strikes.values() if r.pe)
        return (Decimal(pe) / Decimal(ce)).quantize(Decimal("0.0001")) if ce else None


# ---------- portfolio ----------


class Holding(_Model):
    security_id: str
    symbol: str | None = None
    isin: str | None = None
    total_qty: OptInt = None
    used_qty: OptInt = None
    collateral_qty: OptInt = None
    avg_price: OptMoney = None
    t1_qty: OptInt = None
    t1_avg_price: OptMoney = None
    dp_qty: OptInt = None
    dp_avg_price: OptMoney = None

    @field_validator("security_id", mode="before")
    @classmethod
    def _sid(cls, v: Any) -> str:
        return str(v)


class Position(_Model):
    position_id: str | None = None
    security_id: str
    symbol: str | None = None
    segment: str | None = None
    product: str | None = None
    exchange: str | None = None
    isin: str | None = None
    drv_instrument: str | None = None
    drv_expiry_date: str | None = None
    drv_option_type: str | None = None
    drv_strike_price: OptMoney = None
    net_qty: int = 0
    avg_price: OptMoney = None
    buy_qty: OptInt = None
    buy_avg: OptMoney = None
    sell_qty: OptInt = None
    sell_avg: OptMoney = None
    realized_profit: OptMoney = None
    day_buy_qty: OptInt = None
    day_buy_val: OptMoney = None
    day_sell_qty: OptInt = None
    day_sell_val: OptMoney = None
    cf_buy_qty: OptInt = None
    cf_buy_val: OptMoney = None
    cf_sell_qty: OptInt = None
    cf_sell_val: OptMoney = None

    @field_validator("security_id", "position_id", mode="before")
    @classmethod
    def _str(cls, v: Any) -> Any:
        return None if v is None else str(v)

    @field_validator("net_qty", mode="before")
    @classmethod
    def _nq(cls, v: Any) -> int:
        return 0 if v is None else int(to_decimal(v))


class OrderBookEntry(_Model):
    id: str
    status: str
    created_at: datetime | None = None
    updated_at: datetime | None = None
    security_id: str | None = None
    isin: str | None = None
    name: str | None = None
    exch_order_id: str | None = None
    txn_type: str | None = None
    exchange: str | None = None
    segment: str | None = None
    product: str | None = None
    order_type: str | None = None
    validity: str | None = None
    traded_qty: OptInt = None
    requested_qty: OptInt = None
    requested_price: OptMoney = None
    traded_price: OptMoney = None
    sl_trigger_price: OptMoney = None
    sl_limit_price: OptMoney = None
    tgt_trigger_price: OptMoney = None
    tgt_limit_price: OptMoney = None
    remarks: str | None = None
    child_order_id: str | None = None
    parent_order_id: str | None = None

    @field_validator("id", "security_id", "exch_order_id", mode="before")
    @classmethod
    def _str(cls, v: Any) -> Any:
        return None if v is None else str(v)


class TradeBookEntry(_Model):
    fill_id: str | None = None
    exch_order_id: str | None = None
    quantity: OptInt = None
    price: OptMoney = None
    trade_date: str | None = None
    trade_serial_no: str | None = None
    scrip_code: str | None = None
    remarks: str | None = None

    @field_validator("fill_id", "exch_order_id", "trade_serial_no", "scrip_code", mode="before")
    @classmethod
    def _str(cls, v: Any) -> Any:
        return None if v is None else str(v)


# ---------- margin ----------


class MarginCharges(_Model):
    stt: OptMoney = None
    exchange_charges: OptMoney = None
    stamp_duty: OptMoney = None
    sebi_turn_over_charges: OptMoney = None
    brokerage: OptMoney = None
    gst: OptMoney = None
    ipft_charges: OptMoney = Field(default=None, alias="IPFTCharges")
    total_charges: OptMoney = None


class MarginResult(_Model):
    total_margin: OptMoney = None
    span_margin: OptMoney = None
    ha: bool | None = None  # a boolean in practice (verified 2026-12-20), not a number
    hedge_benefit: OptMoney = None
    exposure_margin: OptMoney = None
    available_balance: OptMoney = None
    var_margin: OptMoney = None
    insufficient_balance: OptMoney = None
    delivery_margin: OptMoney = None
    brokerage: OptMoney = None
    charges: MarginCharges | None = None  # null for MCX
