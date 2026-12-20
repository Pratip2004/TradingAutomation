"""Parsing of the instruments master CSV (GET /market/instruments?source=...).

Documented quirks (2026-12-20):
- TICK_SIZE is an integer in PAISE.
- EXPIRY_DATE is `MM/DD/YYYY HH:MM` on mcx, "raw" (format undocumented) on fno.
- UPPER_LIMIT/LOWER_LIMIT are absolute prices on equity/fno but PERCENTAGES on mcx.
- index CSV has 3 columns; the 2nd is labelled SEGMENT but holds the index name: read by position.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from app.core.enums import Exchange, FeedSegment, InstrumentSource
from app.core.logging import get_logger
from app.core.money import paise_to_rupees, to_decimal
from app.instruments.ids import ScripRef, feed_segment_for

log = get_logger(__name__)

_EXPIRY_FORMATS = (
    "%Y-%m-%d",
    "%m/%d/%Y %H:%M",
    "%m/%d/%Y",
    "%d-%m-%Y",
    "%d-%b-%Y",
    "%d%b%Y",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%d/%m/%Y",
)


def parse_expiry(raw: str | None) -> date | None:
    if raw is None:
        return None
    s = raw.strip()
    if not s or s in ("0", "-1", "NA", "N/A"):
        return None
    if s.isdigit() and len(s) >= 9:  # epoch seconds / ms
        n = int(s)
        from app.core.clock import IST

        return datetime.fromtimestamp(n / 1000 if n > 10**11 else n, tz=IST).date()
    for fmt in _EXPIRY_FORMATS:
        try:
            # tz-naive parse is fine here: only the calendar date is kept.
            return datetime.strptime(s, fmt).date()  # noqa: DTZ007
        except ValueError:
            continue
    return None


def _dec(raw: str | None) -> Decimal | None:
    if raw is None or not raw.strip():
        return None
    try:
        return to_decimal(raw)
    except ValueError:
        return None


def _int(raw: str | None) -> int | None:
    d = _dec(raw)
    return int(d) if d is not None else None


def _str(raw: str | None) -> str | None:
    if raw is None:
        return None
    s = raw.strip()
    return s or None


@dataclass(frozen=True, slots=True)
class InstrumentRow:
    source: InstrumentSource
    exchange: Exchange
    security_id: str
    feed_segment: FeedSegment
    trading_symbol: str | None = None
    instrument_name: str | None = None
    instrument_type: str | None = None
    symbol_name: str | None = None
    underlying_symbol: str | None = None
    custom_symbol: str | None = None
    series: str | None = None
    isin: str | None = None
    expiry_code: str | None = None
    expiry_flag: str | None = None
    expiry_date: date | None = None
    strike_price: Decimal | None = None
    option_type: str | None = None
    lot_size: int | None = None
    tick_size: Decimal | None = None  # rupees (converted from paise)
    freeze_qty: int | None = None
    upper_limit: Decimal | None = None
    lower_limit: Decimal | None = None
    limits_are_pct: bool = False
    general_factor: Decimal | None = None  # price multiplier, e.g. GOLDM 0.1 (quoted per 10g)
    delivery_unit: str | None = None
    segment_raw: str | None = None

    @property
    def ref(self) -> ScripRef:
        return ScripRef(self.feed_segment, self.security_id)


def _exchange(raw: str | None) -> Exchange | None:
    if not raw:
        return None
    try:
        return Exchange(raw.strip().upper())
    except ValueError:
        return None


def parse_instruments_csv(text: str, source: InstrumentSource) -> Iterator[InstrumentRow]:
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    try:
        header = [h.strip().upper() for h in next(reader)]
    except StopIteration:
        return
    skipped = 0

    if source is InstrumentSource.INDEX:
        for cols in reader:
            if len(cols) < 3:
                skipped += 1
                continue
            exch = _exchange(cols[0])
            sid = cols[2].strip()
            if exch is None or not sid:
                skipped += 1
                continue
            name = cols[1].strip()
            yield InstrumentRow(
                source=source,
                exchange=exch,
                security_id=sid,
                feed_segment=feed_segment_for(source, exch),
                trading_symbol=name,
                symbol_name=name,
                instrument_type="INDEX",
            )
        if skipped:
            log.warning("instruments_rows_skipped", source=source.value, count=skipped)
        return

    idx = {h: i for i, h in enumerate(header)}
    missing = {"EXCH", "SECURITY_ID"} - idx.keys()
    if missing:
        raise ValueError(f"instruments CSV ({source}) missing columns: {sorted(missing)}")

    def get(cols: list[str], name: str) -> str | None:
        i = idx.get(name)
        return cols[i] if i is not None and i < len(cols) else None

    is_mcx = source is InstrumentSource.MCX
    for cols in reader:
        if not cols:
            continue
        exch = _exchange(get(cols, "EXCH"))
        sid = (get(cols, "SECURITY_ID") or "").strip()
        if exch is None or not sid:
            skipped += 1
            continue
        try:
            feed = feed_segment_for(source, exch)
        except ValueError:
            skipped += 1
            continue
        tick_raw = _dec(get(cols, "TICK_SIZE"))
        strike = _dec(get(cols, "STRIKE_PRICE"))
        opt = _str(get(cols, "OPTION_TYPE"))
        yield InstrumentRow(
            source=source,
            exchange=exch,
            security_id=sid,
            feed_segment=feed,
            trading_symbol=_str(get(cols, "TRADING_SYMBOL")),
            instrument_name=_str(get(cols, "INSTRUMENT_NAME")),
            instrument_type=_str(get(cols, "SEM_EXCH_INSTRUMENT_TYPE")),
            symbol_name=_str(get(cols, "SYMBOL_NAME")),
            underlying_symbol=_str(get(cols, "UNDERLYING_SCRIP_NAME")),
            custom_symbol=_str(get(cols, "CUSTOM_SYMBOL")),
            series=_str(get(cols, "SERIES")),
            isin=_str(get(cols, "ISIN")),
            expiry_code=_str(get(cols, "EXPIRY_CODE")),
            expiry_flag=_str(get(cols, "EXPIRY_FLAG")),
            expiry_date=parse_expiry(get(cols, "EXPIRY_DATE")),
            # futures carry dummy values (strike -0.01/0, option type XX/blank)
            strike_price=strike if strike is not None and strike > 0 else None,
            option_type=opt.upper() if opt and opt.upper() in ("CE", "PE") else None,
            lot_size=_int(get(cols, "LOT_UNITS")),
            tick_size=paise_to_rupees(tick_raw) if tick_raw is not None else None,
            freeze_qty=_int(get(cols, "FREEZE_QTY")),
            upper_limit=_dec(get(cols, "UPPER_LIMIT")),
            lower_limit=_dec(get(cols, "LOWER_LIMIT")),
            limits_are_pct=is_mcx,
            general_factor=_dec(get(cols, "GENERAL_FACTOR")),
            delivery_unit=_str(get(cols, "DELIVERY_UNIT")),
            segment_raw=_str(get(cols, "SEGMENT")),
        )
    if skipped:
        log.warning("instruments_rows_skipped", source=source.value, count=skipped)
