"""/api/strategies: CRUD over immutable versions, validation (compile without saving), templates."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ValidationError

from app.api.deps import State, User
from app.backtest_bridge.translator import backtestability
from app.indicators.catalog import CATALOG, RUNTIME_UNSUPPORTED
from app.strategy.compiler import compile_spec
from app.strategy.repository import StrategySummary
from app.strategy.schema import StrategySpec, runtime_support, validate_spec
from app.strategy.templates import list_templates

router = APIRouter(prefix="/api/strategies", tags=["strategies"])


class SpecIn(BaseModel):
    spec: dict[str, Any]


class Problem(BaseModel):
    path: str
    message: str


class Validation(BaseModel):
    ok: bool  # savable: no errors
    deployable: bool  # also runnable by the runtime today
    errors: list[Problem]
    warnings: list[str]
    runtime_unsupported: list[str]
    backtest_blockers: list[str]
    spec: dict[str, Any] | None  # normalised (defaults filled) when it parses


class StrategyOut(BaseModel):
    id: str
    name: str
    latest_version: int
    tags: list[str]
    underlying: str
    exchange: str
    timeframe: str
    created_at: datetime
    updated_at: datetime
    spec: dict[str, Any]
    backtest_blockers: list[str] = []  # latest version; empty → the engine can run it


class VersionOut(BaseModel):
    strategy_id: str
    version: int
    created_at: datetime
    spec: dict[str, Any]


class StrategyDetail(StrategyOut):
    versions: list[int]


class Template(BaseModel):
    id: str
    category: str
    description: str
    spec: dict[str, Any]


def _out(x: StrategySummary) -> StrategyOut:
    return StrategyOut(
        id=x.id,
        name=x.name,
        latest_version=x.latest_version,
        tags=x.tags,
        underlying=x.spec.underlying,
        exchange=x.spec.exchange,
        timeframe=x.spec.timeframe,
        created_at=x.created_at,
        updated_at=x.updated_at,
        spec=x.spec.model_dump(mode="json"),
        backtest_blockers=backtestability(x.spec),
    )


def check(raw: dict[str, Any]) -> tuple[Validation, StrategySpec | None]:
    try:
        spec = StrategySpec.model_validate(raw)
    except ValidationError as e:
        probs = [
            Problem(path=".".join(str(p) for p in err["loc"]), message=err["msg"])
            for err in e.errors()
        ]
        return Validation(
            ok=False,
            deployable=False,
            errors=probs,
            warnings=[],
            runtime_unsupported=[],
            backtest_blockers=[],
            spec=None,
        ), None
    errors, warnings = validate_spec(spec)
    probs = [Problem(path="", message=m) for m in errors]
    if not errors:
        try:
            compile_spec(spec)
        except Exception as e:  # the compiler's own checks (timeframes, indicator params…)
            probs.append(Problem(path="", message=str(e)))
    unsupported = runtime_support(spec)
    v = Validation(
        ok=not probs,
        deployable=not probs and not unsupported,
        errors=probs,
        warnings=warnings,
        runtime_unsupported=unsupported,
        backtest_blockers=backtestability(spec),
        spec=spec.model_dump(mode="json"),
    )
    return v, spec


def _require(raw: dict[str, Any]) -> StrategySpec:
    v, spec = check(raw)
    if not v.ok or spec is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, v.model_dump(mode="json"))
    return spec


@router.get("")
async def list_strategies(st: State, _u: User) -> list[StrategyOut]:
    return [_out(x) for x in await st.strategies.list_strategies()]


@router.get("/templates")
async def templates(_u: User) -> list[Template]:
    return [Template.model_validate(t) for t in list_templates()]


class IndicatorOut(BaseModel):
    name: str
    category: str
    fields: list[str]
    params: dict[str, float | int | str]
    description: str
    backtestable: bool
    runtime_supported: bool


@router.get("/catalog")
async def catalog(_u: User) -> list[IndicatorOut]:
    """The condition vocabulary (engine built-ins + extended indicators) for the builder."""
    return [
        IndicatorOut(
            name=d.name,
            category=d.category,
            fields=list(d.fields),
            params=dict(d.params),
            description=d.description,
            backtestable=d.backtestable,
            runtime_supported=d.name not in RUNTIME_UNSUPPORTED,
        )
        for d in CATALOG.values()
    ]


@router.post("/validate")
async def validate(body: SpecIn, _u: User) -> Validation:
    return check(body.spec)[0]


@router.post("", status_code=201)
async def create(body: SpecIn, st: State, _u: User) -> StrategyDetail:
    sv = await st.strategies.create(_require(body.spec))
    return await detail(sv.strategy_id, st, _u)


@router.get("/{strategy_id}")
async def detail(strategy_id: str, st: State, _u: User) -> StrategyDetail:
    try:
        x = await st.strategies.summary(strategy_id)
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such strategy") from None
    versions = await st.strategies.versions(strategy_id)
    return StrategyDetail(**_out(x).model_dump(), versions=versions)


@router.post("/{strategy_id}/versions", status_code=201)
async def add_version(strategy_id: str, body: SpecIn, st: State, _u: User) -> VersionOut:
    spec = _require(body.spec)
    try:
        sv = await st.strategies.add_version(strategy_id, spec)
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such strategy") from None
    return VersionOut(
        strategy_id=sv.strategy_id,
        version=sv.version,
        created_at=sv.created_at,
        spec=sv.spec.model_dump(mode="json"),
    )


@router.get("/{strategy_id}/versions/{version}")
async def get_version(strategy_id: str, version: int, st: State, _u: User) -> VersionOut:
    try:
        sv = await st.strategies.get_version(strategy_id, version)
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such version") from None
    return VersionOut(
        strategy_id=sv.strategy_id,
        version=sv.version,
        created_at=sv.created_at,
        spec=sv.spec.model_dump(mode="json"),
    )


@router.post("/{strategy_id}/duplicate", status_code=201)
async def duplicate(strategy_id: str, st: State, _u: User) -> StrategyDetail:
    try:
        sv = await st.strategies.get_version(strategy_id)
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such strategy") from None
    copy = sv.spec.model_copy(update={"name": f"{sv.spec.name} (copy)"[:200]})
    new = await st.strategies.create(copy)
    return await detail(new.strategy_id, st, _u)
