"""Control surface shared by Telegram, MCP and the CLI (the REST API has its own routes).

Everything goes through the worker's command channel, like the UI. Two rules apply here:
- a kill with the worker down is stored in `kill_events`, so the worker comes up killed;
- nothing here can start a LIVE deployment or place an order. Promotion to live is UI-only
  (CLAUDE.md §11).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select

from app.api.deps import ApiState
from app.core.clock import IST
from app.db.models import OrderRecord
from app.risk.kill import ACCOUNT, KillEvent, KillSource
from app.strategy.repository import Deployment
from app.trading.bus import CommandError, WorkerUnavailable

OPEN_STATUSES = ("NEW", "SUBMITTED", "OPEN", "PARTIAL", "UNKNOWN")
ACTIONS = ("start", "pause", "resume", "stop", "unhalt")


class ControlError(Exception):
    """A user-facing refusal (unknown deployment, worker down, engine refused)."""


@dataclass(frozen=True, slots=True)
class KillOutcome:
    queued: bool  # the worker was down: stored, applied when it starts
    result: dict[str, Any] | None


async def find_deployment(st: ApiState, ref: str) -> Deployment:
    """A deployment by full id or any unique fragment of it (`dp_01JX…` → `01JX`, `JX7Q`)."""
    ref = ref.strip()
    if not ref:
        raise ControlError("give a deployment id")
    exact = await st.strategies.get_deployment(ref)
    if exact is not None:
        return exact
    hits = [d for d in await st.strategies.deployments() if ref.lower() in d.id.lower()]
    if not hits:
        raise ControlError(f"no deployment matches {ref!r}")
    if len(hits) > 1:
        raise ControlError(f"{ref!r} matches {len(hits)} deployments; give more of the id")
    return hits[0]


async def deployment_action(st: ApiState, ref: str, action: str) -> Deployment:
    if action not in ACTIONS:
        raise ControlError(f"unknown action {action!r}")
    dep = await find_deployment(st, ref)
    if action == "start" and dep.mode.value != "PAPER":
        raise ControlError("only paper deployments can be started here; live is UI-only")
    await _call(st, f"deployment.{action}", {"id": dep.id})
    return dep


async def kill(st: ApiState, reason: str, scope: str = ACCOUNT) -> KillOutcome:
    try:
        res = await st.commands.call("kill", {"scope": scope, "reason": reason})
        return KillOutcome(False, res)
    except WorkerUnavailable:
        await st.kills.append(KillEvent(scope, True, reason, KillSource.MANUAL, st.clock.now()))
        return KillOutcome(True, None)
    except CommandError as e:
        raise ControlError(str(e)) from e


async def kill_reset(st: ApiState, reason: str, scope: str = ACCOUNT) -> bool:
    return bool(await _call(st, "kill.reset", {"scope": scope, "reason": reason}))


async def engine_state(st: ApiState) -> dict[str, Any] | None:
    """The worker's latest snapshot (None when it isn't running)."""
    return await st.commands.state()


async def orders(
    st: ApiState, day: date | None = None, *, open_only: bool = False, limit: int = 50
) -> list[OrderRecord]:
    q = select(OrderRecord).order_by(OrderRecord.created_at.desc()).limit(limit)
    if day is not None:
        a = datetime.combine(day, time(0), IST)
        q = q.where(OrderRecord.created_at >= a, OrderRecord.created_at < a + timedelta(days=1))
    if open_only:
        q = q.where(OrderRecord.status.in_(OPEN_STATUSES))
    async with st.sessions() as s:
        return list(await s.scalars(q))


async def reconcile(st: ApiState) -> dict[str, Any]:
    return dict(await _call(st, "reconcile", {}))


async def _call(st: ApiState, cmd: str, args: dict[str, Any]) -> Any:
    try:
        return await st.commands.call(cmd, args)
    except WorkerUnavailable as e:
        raise ControlError("the trading worker isn't running") from e
    except CommandError as e:
        raise ControlError(str(e)) from e
