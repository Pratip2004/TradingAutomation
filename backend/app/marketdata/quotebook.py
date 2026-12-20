"""Latest quote per instrument (in-process). Fed by the TickBus live, by the replay harness offline;
read by the paper broker, the order executor and the runtime."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from app.broker.paper.fill_model import Quote
from app.instruments.ids import ScripRef


class QuoteBook:
    def __init__(self) -> None:
        self._q: dict[ScripRef, Quote] = {}

    def update(
        self,
        ref: ScripRef,
        ltp: Decimal,
        ts: datetime,
        bid: Decimal | None = None,
        ask: Decimal | None = None,
    ) -> Quote:
        q = Quote(ltp, ts, bid, ask)
        self._q[ref] = q
        return q

    def quote(self, ref: ScripRef) -> Quote | None:
        return self._q.get(ref)
