"""/api/risk: account limits (clamped to the env hard caps), kill switch, kill history."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field, ValidationError

from app.api.deployments import command
from app.api.deps import State, User
from app.core.logging import get_logger
from app.risk.kill import ACCOUNT, KillEvent, KillSource
from app.risk.limits import HardCaps, KillPolicy, RiskLimits
from app.trading.bus import CommandError, WorkerUnavailable

log = get_logger(__name__)
router = APIRouter(prefix="/api/risk", tags=["risk"])


class LimitsOut(BaseModel):
    limits: dict[str, Any]
    hard_caps: dict[str, Any]
    notes: list[str]
    applied: bool = True  # False: saved, but the worker wasn't reachable to reload them


class KillIn(BaseModel):
    scope: str = ACCOUNT
    reason: str = Field("manual kill from the UI", max_length=300)
    confirm: str  # must be "KILL"


class ResetIn(BaseModel):
    scope: str = ACCOUNT
    reason: str = Field("manual reset from the UI", max_length=300)
    confirm: str  # must be "RESET"


class KillEventOut(BaseModel):
    scope: str
    active: bool
    reason: str
    source: str
    policy: str | None
    at: datetime


class KillResultOut(BaseModel):
    queued: bool  # True: the worker was down; the kill is stored and applied when it starts
    result: dict[str, Any] | None = None


@router.get("/limits")
async def get_limits(st: State, _u: User) -> LimitsOut:
    limits, notes = await st.limits.load()
    caps = HardCaps.from_settings(st.settings)
    return LimitsOut(
        limits=limits.model_dump(mode="json"), hard_caps=caps.model_dump(mode="json"), notes=notes
    )


@router.put("/limits")
async def put_limits(body: dict[str, Any], st: State, _u: User) -> LimitsOut:
    try:
        limits = RiskLimits.model_validate(body)
    except ValidationError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, e.errors()) from e
    saved, notes = await st.limits.save(limits)
    log.info("risk.limits_saved", notes=notes)
    applied = True
    try:
        await st.commands.call("limits.reload")
    except (WorkerUnavailable, CommandError):
        applied = False
    caps = HardCaps.from_settings(st.settings)
    return LimitsOut(
        limits=saved.model_dump(mode="json"),
        hard_caps=caps.model_dump(mode="json"),
        notes=notes,
        applied=applied,
    )


@router.get("/policies")
async def policies(_u: User) -> list[str]:
    return [p.value for p in KillPolicy]


@router.post("/kill")
async def kill(body: KillIn, st: State, _u: User) -> KillResultOut:
    if body.confirm != "KILL":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "type KILL to confirm")
    try:
        res = await st.commands.call("kill", {"scope": body.scope, "reason": body.reason})
        return KillResultOut(queued=False, result=res)
    except WorkerUnavailable:
        # Kill beats everything: store it so the worker comes up killed.
        await st.kills.append(
            KillEvent(body.scope, True, body.reason, KillSource.MANUAL, st.clock.now())
        )
        log.error("risk.kill_queued_worker_down", scope=body.scope)
        return KillResultOut(queued=True)
    except CommandError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from e


@router.post("/kill/reset")
async def reset(body: ResetIn, st: State, _u: User) -> dict[str, bool]:
    if body.confirm != "RESET":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "type RESET to confirm")
    done = await command(st, "kill.reset", {"scope": body.scope, "reason": body.reason})
    return {"reset": bool(done)}


@router.get("/kill/events")
async def kill_events(st: State, _u: User) -> list[KillEventOut]:
    events = await st.kills.events()
    return [
        KillEventOut(
            scope=e.scope,
            active=e.active,
            reason=e.reason,
            source=e.source.value,
            policy=e.policy,
            at=e.at,
        )
        for e in reversed(events)
    ]
