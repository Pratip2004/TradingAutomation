"""Worker-restart recovery for the paper path.

The PaperBroker keeps its book in memory, so a restart loses it. Rebuild positions from the stored
fills, continue its id sequences, and mark paper orders that were still working as CANCELLED: a
simulated exchange has nothing left to fill them. The runtimes then settle those legs in
`StrategyRuntime.recover()`. The live path doesn't need this: the real broker keeps its book, and
the Reconciler brings our store up to date from it.

Startup order: broker → OrderManager → restore_paper_book (paper) → Reconciler.run() → load the
runtime states → StrategyRuntime(state=…) → start_day → recover.
"""

from __future__ import annotations

from datetime import datetime

from app.broker.paper.adapter import PaperBroker
from app.core.enums import Mode, OrderStatus
from app.core.logging import get_logger
from app.oms.store import OrderStore

log = get_logger(__name__)

RESTART_REASON = "paper broker restarted: working order dropped"


async def restore_paper_book(broker: PaperBroker, store: OrderStore, now: datetime) -> list[str]:
    """Returns the internal ids of the working orders that were dropped."""
    orders = {o.internal_id: o for o in await store.list_orders() if o.intent.mode is Mode.PAPER}
    fills = [f for f in await store.fills() if f.internal_id in orders]
    for f in fills:
        intent = orders[f.internal_id].intent
        broker.restore_fill(
            f.security_id,
            intent.segment,
            intent.product,
            f.side,
            f.qty,
            f.price,
            intent.contract.multiplier,
        )
    broker.continue_ids(
        (o.broker_order_id for o in orders.values() if o.broker_order_id),
        (f.trade_id for f in fills if f.trade_id),
    )
    dropped = []
    for o in orders.values():
        if o.is_terminal:
            continue
        o.status, o.reason, o.updated_at = OrderStatus.CANCELLED, RESTART_REASON, now
        o.events.append((now, OrderStatus.CANCELLED))
        await store.update(o)
        dropped.append(o.internal_id)
    log.info("paper.restored", fills=len(fills), dropped=len(dropped))
    return dropped
