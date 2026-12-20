"""Day P&L ledger — realised + unrealised, net of charges, per deployment and for the account.

Incremental: fed by OMS order updates (`on_order`, every new fill), rebuilt at startup from the
stored fills of the day (`load`). Unrealised P&L marks open quantity to the latest quote; an
instrument without a quote is marked at its average price and reported in `unpriced`.

Only our own orders flow through the OMS, so manual positions never count here (§6.8).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.broker.base import OrderEvent
from app.broker.paper.adapter import QuoteSource
from app.broker.paper.charges import order_charges
from app.core.clock import IST
from app.core.enums import Side
from app.instruments.contracts import Contract, ContractKind
from app.oms.models import ManagedOrder
from app.oms.store import OrderStore

ZERO = Decimal(0)


@dataclass
class _Book:
    """One instrument within one deployment: average-cost accounting."""

    contract: Contract
    net_qty: int = 0
    avg: Decimal = ZERO
    realised: Decimal = ZERO
    charges: Decimal = ZERO

    def apply(self, side: Side, qty: int, price: Decimal) -> None:
        m = self.contract.multiplier
        signed = qty if side is Side.BUY else -qty
        if self.net_qty == 0 or (self.net_qty > 0) == (signed > 0):
            total = abs(self.net_qty) + qty
            self.avg = (self.avg * abs(self.net_qty) + price * qty) / total
            self.net_qty += signed
            return
        closing = min(qty, abs(self.net_qty))
        direction = 1 if self.net_qty > 0 else -1
        self.realised += (price - self.avg) * closing * direction * m
        self.net_qty += signed
        if self.net_qty == 0:
            self.avg = ZERO
        elif (self.net_qty > 0) != (direction > 0):
            self.avg = price

    def unrealised(self, ltp: Decimal | None) -> Decimal:
        if not self.net_qty or ltp is None:
            return ZERO
        return (ltp - self.avg) * self.net_qty * self.contract.multiplier


@dataclass(frozen=True, slots=True)
class PnL:
    realised: Decimal = ZERO
    unrealised: Decimal = ZERO
    charges: Decimal = ZERO
    open_positions: int = 0

    @property
    def net(self) -> Decimal:
        return self.realised + self.unrealised - self.charges

    def __add__(self, o: PnL) -> PnL:
        return PnL(
            self.realised + o.realised,
            self.unrealised + o.unrealised,
            self.charges + o.charges,
            self.open_positions + o.open_positions,
        )


@dataclass(frozen=True, slots=True)
class PositionRow:
    deployment_id: str
    contract: Contract
    net_qty: int
    avg: Decimal
    ltp: Decimal | None
    realised: Decimal
    unrealised: Decimal
    charges: Decimal


@dataclass(frozen=True, slots=True)
class PnLSnapshot:
    day: date
    account: PnL
    by_deployment: dict[str, PnL]
    unpriced: tuple[str, ...] = ()  # security ids held without a quote (marked at average)


@dataclass
class PnLLedger:
    day: date
    brokerage: Decimal = Decimal(10)
    _books: dict[tuple[str, str], _Book] = field(default_factory=dict)
    _charged: set[str] = field(default_factory=set)  # orders whose brokerage is counted

    # ---------- feeding ----------

    async def on_order(self, order: ManagedOrder, ev: OrderEvent | None) -> None:
        """OMS listener: book the new fill carried by `ev`."""
        if ev is None or ev.fill_qty <= 0 or ev.fill_price is None:
            return
        if ev.ts.astimezone(IST).date() != self.day:
            return
        self._book(order, ev.fill_qty, ev.fill_price)

    async def load(self, store: OrderStore) -> None:
        """Rebuild today's books from stored fills (worker start)."""
        orders = {o.internal_id: o for o in await store.list_orders()}
        for f in await store.fills():
            o = orders.get(f.internal_id)
            if o is not None and f.ts.astimezone(IST).date() == self.day:
                self._book(o, f.qty, f.price)

    def _book(self, order: ManagedOrder, qty: int, price: Decimal) -> None:
        i = order.intent
        key = (i.deployment_id, i.contract.security_id)
        book = self._books.setdefault(key, _Book(i.contract))
        book.apply(i.side, qty, price)
        first = order.internal_id not in self._charged
        self._charged.add(order.internal_id)
        book.charges += order_charges(
            exchange=i.contract.exchange,
            is_option=i.contract.kind is not ContractKind.FUT,
            side=i.side,
            price=price,
            qty=qty,
            on=self.day,
            brokerage=self.brokerage if first else ZERO,  # flat per executed order
            multiplier=i.contract.multiplier,
        ).total

    # ---------- reading ----------

    def snapshot(self, quotes: QuoteSource) -> PnLSnapshot:
        per: dict[str, PnL] = defaultdict(PnL)
        unpriced: list[str] = []
        for (dep, sid), b in self._books.items():
            ltp = None
            if b.net_qty:
                q = quotes.quote(b.contract.ref)
                ltp = q.ltp if q is not None else None
                if ltp is None:
                    unpriced.append(sid)
            per[dep] = per[dep] + PnL(b.realised, b.unrealised(ltp), b.charges, int(b.net_qty != 0))
        account = sum(per.values(), PnL())
        return PnLSnapshot(self.day, account, dict(per), tuple(sorted(set(unpriced))))

    def open_positions(self, deployment_id: str | None = None) -> int:
        return sum(
            1
            for (dep, _sid), b in self._books.items()
            if b.net_qty and (deployment_id is None or dep == deployment_id)
        )

    def rows(self, quotes: QuoteSource) -> list[PositionRow]:
        """Every instrument traded today, per deployment (open and closed), for display."""
        out: list[PositionRow] = []
        for (dep, _sid), b in sorted(self._books.items()):
            q = quotes.quote(b.contract.ref) if b.net_qty else None
            ltp = q.ltp if q is not None else None
            u = b.unrealised(ltp)
            out.append(
                PositionRow(dep, b.contract, b.net_qty, b.avg, ltp, b.realised, u, b.charges)
            )
        return out

    def open_books(self) -> list[tuple[str, Contract, int]]:
        """(deployment_id, contract, net_qty) of every open position."""
        return [(d, b.contract, b.net_qty) for (d, _s), b in self._books.items() if b.net_qty]

    def positions(self) -> set[tuple[str, str]]:
        """(deployment_id, security_id) of every open position."""
        return {key for key, b in self._books.items() if b.net_qty}

    def net_qty(self, deployment_id: str, security_id: str) -> int:
        b = self._books.get((deployment_id, security_id))
        return b.net_qty if b else 0
