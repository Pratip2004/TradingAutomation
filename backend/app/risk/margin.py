"""Margin gate (§6.6 #5): required margin vs available funds, with MARGIN_BUFFER_PCT headroom.

- `MarginSource.required(intent)`: the broker's `/margin` for one order (read-only call).
- Baskets (multi-leg entries) are approved as a whole before the first leg is placed. `/margin`
  prices one order at a time and can't see the rest of the basket, so a short option covered by a
  long option of the same type, expiry and quantity in the basket (a defined-risk spread) is capped
  at its maximum loss: strike width × qty × multiplier. That is roughly what the exchange charges
  for a spread, and never more than the naked margin.
- `FundsSource.available(intent)`: live → `/funds` detailed balance for that kind of order;
  paper → a virtual balance minus margin blocked by open paper positions.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from app.broker.base import OrderEvent
from app.broker.indstocks.client import IndstocksClient
from app.core.enums import Exchange, Side
from app.instruments.contracts import ContractKind
from app.oms.models import ManagedOrder, OrderIntent
from app.portfolio.pnl import PnLLedger

ZERO = Decimal(0)


class MarginSource(Protocol):
    async def required(self, intent: OrderIntent) -> Decimal: ...


class FundsSource(Protocol):
    async def available(self, intent: OrderIntent) -> Decimal: ...


class IndstocksMargin:
    def __init__(self, client: IndstocksClient) -> None:
        self._client = client

    async def required(self, intent: OrderIntent) -> Decimal:
        c = intent.contract
        r = await self._client.get_margin(
            segment=intent.segment,
            exchange=c.exchange,
            security_id=c.security_id,
            side=intent.side,
            quantity=intent.qty,
            price=intent.limit_price,
            product=intent.product,
        )
        if r.total_margin is None:
            raise ValueError(f"/margin returned no total_margin for {c.security_id}")
        return r.total_margin


class IndstocksFunds:
    """Live: the `/funds` detailed balance that applies to this kind of order."""

    def __init__(self, client: IndstocksClient) -> None:
        self._client = client

    async def available(self, intent: OrderIntent) -> Decimal:
        f = await self._client.get_funds()
        b = f.detailed_avl_balance
        if b is None:
            return ZERO
        c = intent.contract
        if c.kind is ContractKind.FUT:
            v = b.future
        elif intent.side is Side.SELL:
            v = b.option_sell
        elif c.exchange is Exchange.MCX:
            v = b.comm_option_buy
        else:
            v = b.option_buy
        return v or ZERO


@dataclass
class PaperFunds:
    """Virtual funds for paper mode: `balance` + today's realised net (from the ledger) − margin
    blocked by open paper positions. A block is released when its position is flat again."""

    balance: Decimal
    ledger: PnLLedger | None = None
    _blocked: dict[tuple[str, str], Decimal] = field(default_factory=dict)

    async def available(self, intent: OrderIntent) -> Decimal:
        realised = ZERO
        if self.ledger is not None:
            snap = self.ledger.snapshot(_NoQuotes())
            realised = snap.account.realised - snap.account.charges
        return self.balance + realised - sum(self._blocked.values(), ZERO)

    def block(self, deployment_id: str, security_id: str, amount: Decimal) -> None:
        key = (deployment_id, security_id)
        self._blocked[key] = self._blocked.get(key, ZERO) + amount

    def release(self, deployment_id: str, security_id: str) -> None:
        self._blocked.pop((deployment_id, security_id), None)

    @property
    def blocked(self) -> Decimal:
        return sum(self._blocked.values(), ZERO)

    async def on_order(self, order: ManagedOrder, _ev: OrderEvent | None) -> None:
        """OMS listener: release a block once its instrument is flat and nothing is working."""
        if not order.is_terminal:
            return
        key = (order.intent.deployment_id, order.intent.contract.security_id)
        if key not in self._blocked:
            return
        held = self.ledger.net_qty(*key) if self.ledger is not None else 0
        if held == 0:
            del self._blocked[key]


class _NoQuotes:
    def quote(self, _ref: object) -> None:
        return None


# ---------- basket ----------


@dataclass(frozen=True, slots=True)
class BasketMargin:
    required: Decimal
    per_leg: tuple[Decimal, ...]
    capped_legs: tuple[str, ...]  # legs whose margin was capped as a covered spread


async def basket_margin(intents: Sequence[OrderIntent], source: MarginSource) -> BasketMargin:
    per_leg: list[Decimal] = []
    capped: list[str] = []
    longs = [i for i in intents if i.side is Side.BUY and i.contract.kind is not ContractKind.FUT]
    used: set[int] = set()
    for i in intents:
        need = await source.required(i)
        c = i.contract
        if i.side is Side.SELL and c.kind is not ContractKind.FUT and c.strike is not None:
            cover = next(
                (
                    k
                    for k, h in enumerate(longs)
                    if k not in used
                    and h.contract.kind is c.kind
                    and h.contract.expiry == c.expiry
                    and h.qty == i.qty
                    and h.contract.strike is not None
                ),
                None,
            )
            if cover is not None:
                used.add(cover)
                hedge = longs[cover].contract
                assert hedge.strike is not None
                max_loss = abs(hedge.strike - c.strike) * i.qty * c.multiplier
                if max_loss < need:
                    need = max_loss
                    capped.append(i.leg_id)
        per_leg.append(need)
    return BasketMargin(sum(per_leg, ZERO), tuple(per_leg), tuple(capped))
