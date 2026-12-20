from __future__ import annotations

import pytest

from app.core.enums import Exchange, FeedSegment, InstrumentSource
from app.instruments.ids import ScripRef, feed_segment_for, join_rest


def test_formats() -> None:
    r = ScripRef(FeedSegment.NSE, "2885")
    assert r.rest == "NSE_2885"
    assert r.ws == "NSE:2885"
    assert r.order_id == "2885"


@pytest.mark.parametrize("code", ["NSE_2885", "NSE:2885", "nse_2885"])
def test_parse(code: str) -> None:
    assert ScripRef.parse(code) == ScripRef(FeedSegment.NSE, "2885")


@pytest.mark.parametrize("code", ["XYZ_1", "NSE", "NSE_", "2885", "NSE_1_2", "NSE_1 2"])
def test_parse_invalid(code: str) -> None:
    with pytest.raises(ValueError):
        ScripRef.parse(code)


def test_join() -> None:
    refs = [ScripRef.parse("NSE_1"), ScripRef.parse("MCX:495214")]
    assert join_rest(refs) == "NSE_1,MCX_495214"


@pytest.mark.parametrize(
    ("src", "ex", "seg"),
    [
        (InstrumentSource.EQUITY, Exchange.NSE, FeedSegment.NSE),
        (InstrumentSource.EQUITY, Exchange.BSE, FeedSegment.BSE),
        (InstrumentSource.FNO, Exchange.NSE, FeedSegment.NFO),
        (InstrumentSource.FNO, Exchange.BSE, FeedSegment.BFO),
        (InstrumentSource.INDEX, Exchange.NSE, FeedSegment.NIDX),
        (InstrumentSource.INDEX, Exchange.BSE, FeedSegment.BIDX),
        (InstrumentSource.MCX, Exchange.MCX, FeedSegment.MCX),
    ],
)
def test_feed_segment(src: InstrumentSource, ex: Exchange, seg: FeedSegment) -> None:
    assert feed_segment_for(src, ex) is seg


def test_feed_segment_invalid() -> None:
    with pytest.raises(ValueError):
        feed_segment_for(InstrumentSource.MCX, Exchange.NSE)
