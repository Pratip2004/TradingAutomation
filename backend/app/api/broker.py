"""/api/broker: connection health (token, worker, feeds). Token regeneration lives in Settings."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from app.api.deployments import command
from app.api.deps import State, User
from app.marketdata.tickbus import REDIS_FEED_STATUS_KEY

router = APIRouter(prefix="/api/broker", tags=["broker"])


class TokenOut(BaseModel):
    has_token: bool
    valid: bool
    expires_at: datetime | None
    generated_at: datetime | None
    seconds_left: int | None


class BrokerStatus(BaseModel):
    token: TokenOut | None
    worker_up: bool
    worker_heartbeat: str | None
    feed: dict[str, Any] | None
    live_trading_enabled: bool
    whitelisted_ip: str | None


@router.get("/status")
async def broker_status(st: State, _u: User) -> BrokerStatus:
    tok = None
    if st.tokens is not None:
        t = await st.tokens.status()  # never returns the token itself
        tok = TokenOut(
            has_token=t.has_token,
            valid=t.valid,
            expires_at=t.expires_at,
            generated_at=t.generated_at,
            seconds_left=t.seconds_left,
        )
    hb = await st.commands.heartbeat()
    raw = await st.redis.get(REDIS_FEED_STATUS_KEY)
    return BrokerStatus(
        token=tok,
        worker_up=hb is not None,
        worker_heartbeat=hb,
        feed=json.loads(raw) if raw else None,
        live_trading_enabled=st.settings.live_trading_enabled,
        whitelisted_ip=st.settings.whitelisted_static_ip or None,
    )


class RegenerateIn(BaseModel):
    confirm: str  # must be "REGENERATE": the new token invalidates every other one


class RegenerateOut(BaseModel):
    started: bool
    finished: bool = False
    reason: str | None = None


@router.post("/token/regenerate")
async def regenerate_token(body: RegenerateIn, st: State, _u: User) -> RegenerateOut:
    """Ask the worker (the token's owner) to generate a fresh token; poll /status for the result."""
    if body.confirm != "REGENERATE":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "type REGENERATE to confirm")
    return RegenerateOut.model_validate(await command(st, "token.regenerate", {}))
