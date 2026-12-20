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
