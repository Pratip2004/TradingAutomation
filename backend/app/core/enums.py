"""Domain enums. Never pass raw strings for these concepts."""

from __future__ import annotations

from enum import StrEnum


class Exchange(StrEnum):
    NSE = "NSE"
    BSE = "BSE"
    MCX = "MCX"


class Segment(StrEnum):
    EQUITY = "EQUITY"
    DERIVATIVE = "DERIVATIVE"
    COMMODITY = "COMMODITY"


class Product(StrEnum):
    CNC = "CNC"
    INTRADAY = "INTRADAY"
    MARGIN = "MARGIN"


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(StrEnum):
    LIMIT = "LIMIT"
    MARKET = "MARKET"


class OrderStatus(StrEnum):
    NEW = "NEW"
    SUBMITTED = "SUBMITTED"
    OPEN = "OPEN"
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    UNKNOWN = "UNKNOWN"


class Mode(StrEnum):
    PAPER = "PAPER"
    LIVE = "LIVE"


class InstrumentSource(StrEnum):
    """`source` values for GET /market/instruments."""

    EQUITY = "equity"
    FNO = "fno"
    INDEX = "index"
    MCX = "mcx"


class FeedSegment(StrEnum):
    """Market-data prefixes. REST: `NSE_2885`; WS: `NSE:2885`."""

    NSE = "NSE"
    BSE = "BSE"
    NFO = "NFO"
    BFO = "BFO"
    NIDX = "NIDX"
    BIDX = "BIDX"
    MCX = "MCX"


class CandleInterval(StrEnum):
    M1 = "1minute"
    M2 = "2minute"
    M3 = "3minute"
    M4 = "4minute"
    M5 = "5minute"
    M10 = "10minute"
    M15 = "15minute"
    M30 = "30minute"
    M60 = "60minute"
    M120 = "120minute"
    M180 = "180minute"
    M240 = "240minute"
    D1 = "1day"
    W1 = "1week"
    MO1 = "1month"


class OptionChainSegment(StrEnum):
    INDEX = "INDEX"
    EQUITY = "EQUITY"
    COMMODITY = "COMMODITY"
