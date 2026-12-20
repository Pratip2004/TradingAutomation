"""The ONE place that builds/parses instrument ID strings.

- REST quotes/historical: `SEGMENT_TOKEN`  e.g. `NSE_2885`
- WebSocket:             `SEGMENT:TOKEN`  e.g. `NSE:2885`
- Orders:                bare `security_id`
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.enums import Exchange, FeedSegment, InstrumentSource


@dataclass(frozen=True, slots=True)
class ScripRef:
    segment: FeedSegment
    security_id: str

    def __post_init__(self) -> None:
        if not self.security_id or not self.security_id.strip():
            raise ValueError("empty security_id")
        if any(c in self.security_id for c in "_:, "):
            raise ValueError(f"invalid security_id {self.security_id!r}")

    @property
    def rest(self) -> str:
        return f"{self.segment.value}_{self.security_id}"

    @property
    def ws(self) -> str:
        return f"{self.segment.value}:{self.security_id}"

    @property
    def order_id(self) -> str:
        return self.security_id

    @classmethod
    def parse(cls, code: str) -> ScripRef:
        """Accept `NSE_2885` or `NSE:2885` (case-insensitive segment)."""
        s = code.strip()
        for sep in ("_", ":"):
            if sep in s:
                seg, sid = s.split(sep, 1)
                try:
                    return cls(FeedSegment(seg.upper()), sid)
                except ValueError as e:
                    raise ValueError(f"invalid scrip code {code!r}") from e
        raise ValueError(f"invalid scrip code {code!r}")

    @staticmethod
    def looks_like_code(s: str) -> bool:
        try:
            ScripRef.parse(s)
        except ValueError:
            return False
        return True


def feed_segment_for(source: InstrumentSource, exchange: Exchange) -> FeedSegment:
    match source, exchange:
        case InstrumentSource.EQUITY, Exchange.NSE:
            return FeedSegment.NSE
        case InstrumentSource.EQUITY, Exchange.BSE:
            return FeedSegment.BSE
        case InstrumentSource.FNO, Exchange.NSE:
            return FeedSegment.NFO
        case InstrumentSource.FNO, Exchange.BSE:
            return FeedSegment.BFO
        case InstrumentSource.INDEX, Exchange.NSE:
            return FeedSegment.NIDX
        case InstrumentSource.INDEX, Exchange.BSE:
            return FeedSegment.BIDX
        case InstrumentSource.MCX, Exchange.MCX:
            return FeedSegment.MCX
    raise ValueError(f"no feed segment for {source}/{exchange}")


def join_rest(refs: list[ScripRef]) -> str:
    return ",".join(r.rest for r in refs)
