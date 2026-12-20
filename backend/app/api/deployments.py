"""/api/deployments: create (paper), lifecycle commands to the worker, list with live state."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.api.deps import State, User
from app.api.strategies import check
from app.core.enums import Mode
from app.risk.limits import OVERRIDABLE
from app.strategy.repository import Deployment
from app.trading.bus import CommandError, WorkerUnavailable

router = APIRouter(prefix="/api/deployments", tags=["deployments"])


class DeploymentIn(BaseModel):
    strategy_id: str
    version: int | None = None  # default: latest
    mode: Literal["PAPER", "LIVE"] = "PAPER"
    capital: Decimal | None = Field(None, gt=0)
    risk_overrides: dict[str, Any] = Field(default_factory=dict)
    start: bool = True


class LegLive(BaseModel):
    leg_id: str
    symbol: str
    side: int
    qty: int
    entry_price: str | None
    ltp: str | None
    stop: str | None
    target: str | None
    open: bool


class DeploymentOut(BaseModel):
    id: str
    strategy_id: str
    version: int
    name: str
    mode: str
    status: str
    capital: Decimal | None
    risk_overrides: dict[str, Any]
    started_at: datetime | None
    stopped_at: datetime | None
    # live (from the worker; None when it isn't running this deployment)
    phase: str | None = None
    halt_reason: str | None = None
    trades_today: int | None = None
    mtm: str | None = None
    kill: dict[str, Any] | None = None
    legs: list[LegLive] = Field(default_factory=list)


async def _live(st: State) -> dict[str, dict[str, Any]]:
    snap = await st.commands.state()
    return {d["id"]: d for d in (snap or {}).get("deployments", [])}


async def _out(
    st: State, d: Deployment, live: dict[str, dict[str, Any]], names: dict[str, str]
) -> DeploymentOut:
    x = live.get(d.id, {})
    return DeploymentOut(
        id=d.id,
        strategy_id=d.strategy_id,
        version=d.strategy_version,
        name=names.get(d.strategy_id, d.strategy_id),
        mode=d.mode.value,
        status=d.status.value,
        capital=d.capital,
        risk_overrides=d.risk_overrides,
        started_at=d.started_at,
        stopped_at=d.stopped_at,
        phase=x.get("phase"),
        halt_reason=x.get("halt_reason"),
        trades_today=x.get("trades_today"),
        mtm=x.get("mtm"),
        kill=x.get("kill"),
        legs=[LegLive.model_validate(lg) for lg in x.get("legs", [])],
    )


async def _names(st: State) -> dict[str, str]:
    return {s.id: s.name for s in await st.strategies.list_strategies()}


async def _one(st: State, dep_id: str) -> DeploymentOut:
    d = await st.strategies.get_deployment(dep_id)
    if d is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such deployment")
    return await _out(st, d, await _live(st), await _names(st))


async def command(st: State, cmd: str, args: dict[str, Any]) -> Any:
    try:
        return await st.commands.call(cmd, args)
    except WorkerUnavailable as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e)) from e
    except CommandError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from e


@router.get("")
async def list_deployments(st: State, _u: User) -> list[DeploymentOut]:
    live, names = await _live(st), await _names(st)
    deps = await st.strategies.deployments()
    return [await _out(st, d, live, names) for d in reversed(deps)]


@router.get("/{dep_id}")
async def get_deployment(dep_id: str, st: State, _u: User) -> DeploymentOut:
    return await _one(st, dep_id)


@router.post("", status_code=201)
async def create(body: DeploymentIn, st: State, _u: User) -> DeploymentOut:
    if body.mode == "LIVE":
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "live deployments arrive in Phase 8 (paper first, then promote)",
        )
    unknown = set(body.risk_overrides) - set(OVERRIDABLE)
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"unknown risk overrides: {', '.join(sorted(unknown))}",
        )
    try:
        sv = await st.strategies.get_version(body.strategy_id, body.version)
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such strategy version") from None
    v, _ = check(sv.spec.model_dump(mode="json"))
    if not v.deployable:
        why = [p.message for p in v.errors] + v.runtime_unsupported
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, {"message": "not deployable", "reasons": why}
        )
    d = await st.strategies.create_deployment(
        sv.strategy_id,
        sv.version,
        mode=Mode.PAPER,
        capital=body.capital,
        risk_overrides=body.risk_overrides,
        created_by=_u,
    )
    if body.start:
        await command(st, "deployment.start", {"id": d.id})
    return await _one(st, d.id)


def _action(name: str) -> Any:
    async def run(dep_id: str, st: State, _u: User) -> DeploymentOut:
        await command(st, f"deployment.{name}", {"id": dep_id})
        return await _one(st, dep_id)

    run.__name__ = f"{name}_deployment"
    return run


for _name in ("start", "pause", "resume", "stop", "unhalt"):
    router.add_api_route(
        f"/{{dep_id}}/{_name}",
        _action(_name),
        methods=["POST"],
        response_model=DeploymentOut,
        name=f"{_name}_deployment",
    )


@router.post("/{dep_id}/promote-to-live")
async def promote(dep_id: str, _u: User) -> None:
    raise HTTPException(status.HTTP_403_FORBIDDEN, "promotion to LIVE arrives in Phase 8")
