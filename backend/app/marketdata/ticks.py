"""Price-feed frames → Tick.

Docs (2026-12-15) + live probe (2026-12-20):
- Frame is a JSON string; the payload may be JSON-inside-a-JSON-string: decode until not a str.
- Envelope: {"mode", "instrument", "timestamp", "data"}. `instrument` is the BARE token
  (no segment), so the connection must map token → ScripRef (and never hold two refs
  with the same bare token).
- `timestamp` = server send time (ms). `ltt` (full mode only) = exchange last-trade time (ms).
- quote: `close` is the LAST TRADED PRICE (not previous close).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from app.core.money import to_decimal
from app.instruments.ids import ScripRef


class FeedMode(StrEnum):
    LTP = "ltp"
    QUOTE = "quote"
    DEPTH = "depth"
    FULL = "full"


@dataclass(frozen=True, slots=True)
class DepthLevel:
    price: Decimal
    quantity: int


@dataclass(frozen=True, slots=True)
class Tick:
    ref: ScripRef
    mode: FeedMode
    ts: datetime  # exchange time (ltt) when available, else server send time
    ts_is_exchange: bool
    server_ts: datetime | None
    received_at: datetime
    ltp: Decimal | None = None
    volume: int | None = None  # cumulative day volume
    oi: int | None = None
    bid: Decimal | None = None
    ask: Decimal | None = None
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    prev_close: Decimal | None = None
    atp: Decimal | None = None
    ltq: int | None = None
    total_buy_qty: int | None = None
    total_sell_qty: int | None = None
    bids: tuple[DepthLevel, ...] = ()
    asks: tuple[DepthLevel, ...] = ()

    def to_json(self) -> dict[str, Any]:
        def s(v: object) -> object:
            return str(v) if isinstance(v, Decimal) else v

        return {
            "instrument": self.ref.ws,
            "mode": self.mode.value,
            "ts": self.ts.isoformat(),
            "ts_is_exchange": self.ts_is_exchange,
            "ltp": s(self.ltp),
            "volume": self.volume,
            "oi": self.oi,
            "bid": s(self.bid),
            "ask": s(self.ask),
            "open": s(self.open),
            "high": s(self.high),
            "low": s(self.low),
            "prev_close": s(self.prev_close),
        }


def decode_frame(raw: str | bytes) -> Any:
    """json.loads until the result is no longer a string (handles double encoding)."""
    obj: Any = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    for _ in range(3):
        if not isinstance(obj, str):
            return obj
        obj = json.loads(obj)
    return obj


def epoch_to_dt(v: Any) -> datetime | None:
    """Accept epoch s or ms (unit undocumented; values seen are 13-digit ms)."""
    if v is None or isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    if n > 1e11:
        n /= 1000.0
    return datetime.fromtimestamp(n, tz=UTC)


def _d(v: Any) -> Decimal | None:
    if v is None:
        return None
    try:
        return to_decimal(v)
    except ValueError:
        return None


def _i(v: Any) -> int | None:
    d = _d(v)
    return int(d) if d is not None else None


def _levels(v: Any) -> tuple[DepthLevel, ...]:
    if not isinstance(v, list):
        return ()
    out: list[DepthLevel] = []
    for lvl in v:
        if isinstance(lvl, dict):
            p, q = _d(lvl.get("price")), _i(lvl.get("quantity"))
            if p is not None and q is not None:
                out.append(DepthLevel(p, q))
    return tuple(out)


Resolver = Callable[[str], ScripRef | None]


def parse_price_message(obj: Any, resolve: Resolver, received_at: datetime) -> Tick | None:
    if not isinstance(obj, dict):
        return None
    data = obj.get("data")
    instrument = obj.get("instrument")
    if not isinstance(data, dict) or instrument is None:
        return None
    try:
        mode = FeedMode(str(obj.get("mode", "")).lower())
    except ValueError:
        return None
    inst = str(instrument)
    ref = ScripRef.parse(inst) if ScripRef.looks_like_code(inst) else resolve(inst)
    if ref is None:
        return None
    server_ts = epoch_to_dt(obj.get("timestamp"))
    ltt = epoch_to_dt(data.get("ltt"))
    ts = ltt or server_ts or received_at
    ltp = _d(data.get("ltp"))
    if ltp is None and mode is FeedMode.QUOTE:
        ltp = _d(data.get("close"))  # quote: close == last traded price
    return Tick(
        ref=ref,
        mode=mode,
        ts=ts,
        ts_is_exchange=ltt is not None,
        server_ts=server_ts,
        received_at=received_at,
        ltp=ltp,
        volume=_i(data.get("volume")),
        oi=_i(data.get("oi")),
        bid=_d(data.get("bid_price")),
        ask=_d(data.get("ask_price")),
        open=_d(data.get("open")),
        high=_d(data.get("high")),
        low=_d(data.get("low")),
        prev_close=_d(data.get("prev_close")),
        atp=_d(data.get("atp")),
        ltq=_i(data.get("ltq")),
        total_buy_qty=_i(data.get("total_buy_qty")),
        total_sell_qty=_i(data.get("total_sell_qty")),
        bids=_levels(data.get("bids")),
        asks=_levels(data.get("asks")),
    )
