"""Exchange session calendar (IST).

- NSE/BSE cash, F&O and indices: 09:15–15:30.
- MCX: 09:00 – 23:55, or 23:30 while US DST is in effect (MCX evening session tracks US hours).
- Weekends closed. Holidays (and MCX days without an evening session) come from an injected
  table. Until the DB-backed holiday table exists (later phase), callers pass it in or rely on
  the API's closed-market errors.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.core.clock import IST, ist_combine, require_aware
from app.core.enums import FeedSegment

_NY = ZoneInfo("America/New_York")

NSE_FAMILY = frozenset(
    {
        FeedSegment.NSE,
        FeedSegment.BSE,
        FeedSegment.NFO,
        FeedSegment.BFO,
        FeedSegment.NIDX,
        FeedSegment.BIDX,
    }
)
INDEX_SEGMENTS = frozenset({FeedSegment.NIDX, FeedSegment.BIDX})

NSE_OPEN, NSE_CLOSE = time(9, 15), time(15, 30)
MCX_OPEN = time(9, 0)
MCX_CLOSE_WINTER, MCX_CLOSE_US_DST = time(23, 55), time(23, 30)

# Broker intraday auto-square-off cutoffs (CLAUDE.md §6.10). Our square-off must happen before
# these.
NSE_INTRADAY_CUTOFF = time(15, 20)
NSE_STOCK_FNO_EXPIRY_CUTOFF = time(14, 15)  # stock derivatives on their expiry day
MCX_INTRADAY_CUTOFF, MCX_INTRADAY_CUTOFF_US_DST, MCX_INTRADAY_CUTOFF_NO_EVENING = (
    time(23, 45),
    time(23, 20),
    time(16, 50),
)
SQUARE_OFF_BUFFER = timedelta(minutes=10)


def group_of(seg: FeedSegment) -> str:
    return "MCX" if seg is FeedSegment.MCX else "NSE"


def us_dst_active(d: date) -> bool:
    noon = datetime.combine(d, time(12), tzinfo=_NY)
    dst = noon.dst()
    return bool(dst and dst != timedelta(0))


class MarketCalendar:
    def __init__(
        self,
        holidays: Mapping[str, set[date]] | None = None,
        mcx_no_evening: set[date] | None = None,
    ) -> None:
        self._holidays = {k: set(v) for k, v in (holidays or {}).items()}
        self._mcx_no_evening = set(mcx_no_evening or ())

    def is_trading_day(self, seg: FeedSegment, d: date) -> bool:
        return d.weekday() < 5 and d not in self._holidays.get(group_of(seg), set())

    def session(self, seg: FeedSegment, d: date) -> tuple[datetime, datetime] | None:
        if not self.is_trading_day(seg, d):
            return None
        if seg is FeedSegment.MCX:
            if d in self._mcx_no_evening:
                close = time(17, 0)
            else:
                close = MCX_CLOSE_US_DST if us_dst_active(d) else MCX_CLOSE_WINTER
            return ist_combine(d, MCX_OPEN), ist_combine(d, close)
        return ist_combine(d, NSE_OPEN), ist_combine(d, NSE_CLOSE)

    def session_open(self, seg: FeedSegment, d: date) -> datetime:
        """Bucket anchor for intraday aggregation (REST anchors NSE at 09:15)."""
        return ist_combine(d, MCX_OPEN if seg is FeedSegment.MCX else NSE_OPEN)

    def is_open(self, seg: FeedSegment, at: datetime) -> bool:
        local = require_aware(at).astimezone(IST)
        s = self.session(seg, local.date())
        return s is not None and s[0] <= local < s[1]

    def intraday_cutoff(
        self, seg: FeedSegment, d: date, *, stock_fno_expiry: bool = False
    ) -> datetime:
        """The broker's intraday auto-square-off time for `seg` on `d`.

        `stock_fno_expiry`: the position holds a stock (not index) derivative expiring on `d`."""
        if seg is FeedSegment.MCX:
            if d in self._mcx_no_evening:
                return ist_combine(d, MCX_INTRADAY_CUTOFF_NO_EVENING)
            cut = MCX_INTRADAY_CUTOFF_US_DST if us_dst_active(d) else MCX_INTRADAY_CUTOFF
            return ist_combine(d, cut)
        if stock_fno_expiry:
            return ist_combine(d, NSE_STOCK_FNO_EXPIRY_CUTOFF)
        return ist_combine(d, NSE_INTRADAY_CUTOFF)

    def square_off_at(
        self, seg: FeedSegment, d: date, requested: time, *, stock_fno_expiry: bool = False
    ) -> datetime:
        """The strategy's square-off time, pulled in to `SQUARE_OFF_BUFFER` before the broker
        cutoff."""
        cutoff = self.intraday_cutoff(seg, d, stock_fno_expiry=stock_fno_expiry)
        return min(ist_combine(d, requested), cutoff - SQUARE_OFF_BUFFER)
