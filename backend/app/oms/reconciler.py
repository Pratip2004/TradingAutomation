"""Reconciler (§6.8) — skeleton for the paper path; the live specifics come with Phase 8.

Compares the broker's order book and positions with our records:
- a working order the book reports differently → its state is applied through the OMS;
- an order we sent that the book doesn't know after `grace_s` → UNKNOWN + issue;
- an `IA:` order in the book we don't know → issue (adoption needs the DB layer);
- net position per instrument differs from our fills → issue (caller pauses the deployment).
It never places orders to "fix" anything.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum

from app.broker.base import TERMINAL, OrderEvent
from app.core.clock import Clock
from app.core.enums import OrderStatus, Side
from app.core.logging import get_logger
from app.oms.manager import OrderManager
from app.oms.models import can_transition

log = get_logger(__name__)


class IssueKind(StrEnum):
    MISSING_AT_BROKER = "MISSING_AT_BROKER"
    UNKNOWN_IA_ORDER = "UNKNOWN_IA_ORDER"
    POSITION_MISMATCH = "POSITION_MISMATCH"


@dataclass(frozen=True, slots=True)
class Issue:
    kind: IssueKind
    detail: str
    security_id: str | None = None
    internal_id: str | None = None
    deployment_ids: tuple[str, ...] = ()


@dataclass
class ReconcileReport:
    updated: list[str] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.issues


class Reconciler:
    def __init__(self, oms: OrderManager, *, clock: Clock, grace_s: float = 30) -> None:
        self.oms = oms
        self.clock = clock
        self.grace = timedelta(seconds=grace_s)

    async def run(self) -> ReconcileReport:
        report = ReconcileReport()
        book = await self.oms.broker_orders()
        by_id = {b.broker_order_id: b for b in book}
        by_tag = {b.remarks: b for b in book if b.remarks}
        now = self.clock.now()
        known_tags: set[str] = set()

        for o in await self.oms.store.non_terminal():
            known_tags.add(o.remarks)
            b = by_id.get(o.broker_order_id or "") or by_tag.get(o.remarks)
            if b is None:
                if (
                    o.created_at
                    and now - o.created_at > self.grace
                    and o.status is not OrderStatus.UNKNOWN
                ):
                    o.status, o.needs_reconcile = OrderStatus.UNKNOWN, True
                    await self.oms.store.update(o)
                    report.issues.append(
                        Issue(
                            IssueKind.MISSING_AT_BROKER,
                            f"{o.internal_id} not in the broker's order book",
                            o.intent.contract.security_id,
                            o.internal_id,
                            (o.intent.deployment_id,),
                        )
                    )
                continue
            if b.status != o.status and (
                can_transition(o.status, b.status) or b.filled_qty > o.filled_qty
            ):
                fill_qty = b.filled_qty - o.filled_qty
                await self.oms.on_broker_event(
                    OrderEvent(
                        b.broker_order_id,
                        b.status,
                        now,
                        filled_qty=b.filled_qty,
                        avg_price=b.avg_price,
                        fill_qty=max(fill_qty, 0),
                        fill_price=b.avg_price if fill_qty > 0 else None,
                        limit_price=b.limit_price,
                        remarks=b.remarks,
                    )
                )
                report.updated.append(o.internal_id)

        for b in book:
            ours = bool(b.remarks and b.remarks.startswith("IA:"))
            if not ours or b.status in TERMINAL or b.remarks in known_tags:
                continue
            if await self.oms.store.by_remarks(b.remarks or "") is None:
                detail = f"broker order {b.broker_order_id} ({b.remarks}) isn't ours locally"
                report.issues.append(Issue(IssueKind.UNKNOWN_IA_ORDER, detail, b.security_id))

        await self._positions(report)
        for i in report.issues:
            log.warning("reconcile.issue", kind=i.kind, detail=i.detail, security_id=i.security_id)
        return report

    async def _positions(self, report: ReconcileReport) -> None:
        expected: dict[str, int] = defaultdict(int)
        owners: dict[str, set[str]] = defaultdict(set)
        for f in await self.oms.store.fills():
            expected[f.security_id] += f.qty if f.side is Side.BUY else -f.qty
            owners[f.security_id].add(f.deployment_id)
        actual: dict[str, int] = defaultdict(int)
        for p in await self.oms.broker_positions():
            actual[p.security_id] += p.net_qty
        for sid in set(expected) | {s for s, q in actual.items() if q}:
            if sid not in expected:
                continue  # a manual position (no IA fills): shown as MANUAL, never touched
            theirs = actual.get(sid, 0)
            if expected[sid] != theirs:
                detail = f"{sid}: ours {expected[sid]} vs broker {theirs}"
                deps = tuple(sorted(owners[sid]))
                report.issues.append(
                    Issue(IssueKind.POSITION_MISMATCH, detail, sid, deployment_ids=deps)
                )
