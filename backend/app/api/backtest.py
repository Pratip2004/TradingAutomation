"""/api/backtest: the bridge to the user's backtesting engine (Phase 7).

health → proxies the engine's health endpoint (2 s timeout, cached 10 s);
run    → translate (IndAlgo spec → engine spec) + submit; a saved version or an unsaved draft;
list / get / delete → stored requests (the API watcher fills in progress and results).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, model_validator

from app.api.deps import State, User
from app.api.strategies import check
from app.backtest_bridge.client import EngineError, EngineUnreachable
from app.backtest_bridge.service import BacktestRefused
from app.backtest_bridge.store import BacktestRow
from app.strategy.schema import StrategySpec

router = APIRouter(prefix="/api/backtest", tags=["backtest"])


class EngineStatus(BaseModel):
    reachable: bool
    latency_ms: int | None
    engine_version: int | None
    breeze_connected: bool | None
    error: str | None
    url: str


class RunIn(BaseModel):
    """Either a saved version (strategy_id [+ version, default latest]) or a draft `spec`."""

    strategy_id: str | None = None
    version: int | None = None
    spec: dict[str, Any] | None = None
    from_date: date
    to_date: date

    @model_validator(mode="after")
    def _one_source(self) -> RunIn:
        if (self.strategy_id is None) == (self.spec is None):
            raise ValueError("give either strategy_id or spec")
        return self


class BacktestOut(BaseModel):
    id: str
    created_at: datetime
    finished_at: datetime | None
    name: str
    underlying: str
    strategy_id: str | None
    strategy_version: int | None
    from_date: date
    to_date: date
    status: str  # running | done | error | lost
    engine_run_id: str | None
    progress_done: int
    progress_total: int
    message: str
    error: str | None
    summary: dict[str, Any]


class BacktestDetail(BacktestOut):
    spec: dict[str, Any]
    engine_spec: dict[str, Any]
    result: dict[str, Any] | None


class DataCheck(BaseModel):
    underlying: str
    weekdays: int
    spot_days: int
    option_days: int


def _out(r: BacktestRow) -> BacktestOut:
    return BacktestOut(
        id=r.id,
        created_at=r.created_at,
        finished_at=r.finished_at,
        name=r.name,
        underlying=r.underlying,
        strategy_id=r.strategy_id,
        strategy_version=r.strategy_version,
        from_date=r.from_date,
        to_date=r.to_date,
        status=r.status,
        engine_run_id=r.engine_run_id,
        progress_done=r.progress_done,
        progress_total=r.progress_total,
        message=r.message,
        error=r.error,
        summary=r.summary,
    )


def _unreachable(e: Exception) -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE, f"The backtest engine is unreachable ({e})."
    )


@router.get("/health")
async def health(st: State, _u: User, fresh: bool = False) -> EngineStatus:
    h = await st.backtests.health(fresh=fresh)
    return EngineStatus(**h.model_dump(), url=st.settings.backtest_engine_url)


@router.get("/data-check")
async def data_check(
    st: State, _u: User, underlying: str, from_date: date, to_date: date
) -> DataCheck:
    """How much of the period the engine already has locally (the rest it fetches while running)."""
    try:
        out = await st.backtests.client.data_check(underlying, from_date, to_date)
    except EngineUnreachable as e:
        raise _unreachable(e) from e
    except EngineError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e.args[0])) from e
    return DataCheck.model_validate(out)


@router.post("/run", status_code=status.HTTP_201_CREATED)
async def run(body: RunIn, st: State, _u: User) -> BacktestOut:
    strategy_id: str | None = None
    version: int | None = None
    if body.strategy_id is not None:
        try:
            v = await st.strategies.get_version(body.strategy_id, body.version)
        except KeyError as e:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such strategy version") from e
        spec: StrategySpec = v.spec
        strategy_id, version = v.strategy_id, v.version
    else:
        checked, parsed = check(body.spec or {})
        if not checked.ok or parsed is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, checked.model_dump(mode="json")
            )
        spec = parsed
    try:
        row = await st.backtests.submit(
            spec, body.from_date, body.to_date, strategy_id=strategy_id, strategy_version=version
        )
    except BacktestRefused as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from e
    except EngineUnreachable as e:
        raise _unreachable(e) from e
    return _out(row)


@router.get("")
async def list_backtests(
    st: State,
    _u: User,
    strategy_id: str | None = None,
    limit: int = Query(100, ge=1, le=500),
) -> list[BacktestOut]:
    return [_out(r) for r in await st.backtests.store.recent(limit, strategy_id)]


@router.get("/{bt_id}")
async def get_backtest(bt_id: str, st: State, _u: User) -> BacktestDetail:
    r = await st.backtests.store.get(bt_id)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such backtest")
    return BacktestDetail(
        **_out(r).model_dump(),
        spec=r.spec or {},
        engine_spec=r.engine_spec or {},
        result=r.result,
    )


@router.delete("/{bt_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_backtest(bt_id: str, st: State, _u: User) -> None:
    if not await st.backtests.store.delete(bt_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such backtest")
