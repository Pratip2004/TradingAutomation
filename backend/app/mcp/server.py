"""FastMCP server (CLAUDE.md §11), mounted on the API at /mcp, bearer MCP_API_KEY.

Read tools: status, positions, orders, P&L, alerts, strategies, option chain, quotes, candles.
Write tools: validate/create strategy versions, start a PAPER deployment, pause, kill.

No tool can start a LIVE deployment or place an order: deployments are created PAPER-only here,
and orders only ever come from strategy runtimes inside the worker.
"""

from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from fastapi import HTTPException
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from sqlalchemy import func, select
from starlette.types import ASGIApp, Receive, Scope, Send

from app import control
from app.api import deployments as dep_api
from app.api import market as market_api
from app.api import strategies as strat_api
from app.api import trading as trading_api
from app.api.deps import ApiState
from app.control import ControlError
from app.core.clock import IST
from app.core.enums import CandleInterval, Exchange
from app.db.models import Instrument
from app.instruments.ids import ScripRef
from app.notify.store import AlertStore

ME = "mcp"
INTERVALS = {
    "1m": CandleInterval.M1, "3m": CandleInterval.M3, "5m": CandleInterval.M5,
    "10m": CandleInterval.M10, "15m": CandleInterval.M15, "30m": CandleInterval.M30,
    "60m": CandleInterval.M60, "1d": CandleInterval.D1,
}  # fmt: skip

INSTRUCTIONS = """IndAlgo: the user's self-hosted algo-trading platform on INDstocks (India).
Money values are INR strings; times are IST. Deployments run in PAPER mode from here; going live
is only possible from the web UI. Prefer read tools; ask the user before any write tool."""


def _jsonable(v: Any) -> Any:
    if hasattr(v, "model_dump"):
        return v.model_dump(mode="json")
    if isinstance(v, list):
        return [_jsonable(x) for x in v]
    return v


async def _guard[T](coro: Awaitable[T]) -> T:
    """API/HTTP and control errors → MCP tool errors with the user-facing message."""
    try:
        return await coro
    except HTTPException as e:
        detail = e.detail if isinstance(e.detail, str) else str(e.detail)
        raise ToolError(detail) from e
    except ControlError as e:
        raise ToolError(str(e)) from e


def build_mcp(get_state: Callable[[], ApiState]) -> FastMCP:
    mcp = FastMCP("IndAlgo", instructions=INSTRUCTIONS)
    ro = {"readOnlyHint": True}

    # ------------------------------------------------------------------ reads

    @mcp.tool(annotations=ro)
    async def get_status() -> dict[str, Any]:
        """Worker health, kill switch, today's account P&L, deployments, token and feed status."""
        st = get_state()
        out = _jsonable(await trading_api.engine_state(st, ME))
        if st.tokens is not None:
            t = await st.tokens.status()
            out["token"] = {
                "valid": t.valid,
                "expires_at": t.expires_at,
                "seconds_left": t.seconds_left,
            }
        if out.get("engine"):  # positions/deployments have their own tools
            eng = out["engine"]
            out["engine"] = {
                "day": eng["day"], "mode": eng["mode"], "kill": eng["kill"],
                "pnl": eng["pnl"]["account"], "funds": eng["funds"],
                "deployments": [
                    {k: d[k] for k in ("id", "name", "status", "phase", "mtm", "trades_today")}
                    for d in eng["deployments"]
                ],
                "open_positions": len(eng["positions"]),
            }  # fmt: skip
        return dict(out)

    @mcp.tool(annotations=ro)
    async def get_positions() -> list[dict[str, Any]]:
        """Open positions per deployment with average price, LTP and P&L."""
        return list(_jsonable(await trading_api.positions(get_state(), ME)))

    @mcp.tool(annotations=ro)
    async def get_orders(
        day: date | None = None, open_only: bool = False, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Orders (newest first). `day` is an IST date (default: all days); max 500."""
        rows = await trading_api.orders(
            get_state(), ME, day=day, deployment_id=None, open_only=open_only, limit=min(limit, 500)
        )
        return list(_jsonable(rows))

    @mcp.tool(annotations=ro)
    async def get_pnl(days: int = 30, deployment_id: str | None = None) -> dict[str, Any]:
        """Today's live P&L (account and per deployment) plus daily history for `days` days."""
        st = get_state()
        live = await control.engine_state(st)
        history = await trading_api.pnl_daily(
            st, ME, deployment_id=deployment_id, days=min(days, 730)
        )
        return {"today": (live or {}).get("pnl"), "daily": _jsonable(history)}

    @mcp.tool(annotations=ro)
    async def get_alerts(limit: int = 50, category: str | None = None) -> list[dict[str, Any]]:
        """Recent alerts, newest first (categories: critical fill exit deployment report info)."""
        rows = await AlertStore(get_state().sessions).recent(min(limit, 500), category=category)
        return [asdict(r) for r in rows]

    @mcp.tool(annotations=ro)
    async def list_strategies() -> list[dict[str, Any]]:
        """Saved strategies with their latest version."""
        return list(_jsonable(await strat_api.list_strategies(get_state(), ME)))

    @mcp.tool(annotations=ro)
    async def get_strategy(strategy_id: str, version: int | None = None) -> dict[str, Any]:
        """A strategy's versions and the spec JSON of `version` (default latest)."""
        st = get_state()
        d = await _guard(strat_api.detail(strategy_id, st, ME))
        v = await _guard(strat_api.get_version(strategy_id, version or d.latest_version, st, ME))
        return {"strategy": _jsonable(d), "version": _jsonable(v)}

    @mcp.tool(annotations=ro)
    async def get_option_chain(
        underlying: str,
        expiry: date | None = None,
        exchange: Literal["NSE", "BSE", "MCX"] = "NSE",
        strikes: int = 10,
    ) -> dict[str, Any]:
        """Option chain (LTP, OI, IV, Greeks) for ±`strikes` around ATM; default nearest expiry."""
        st = get_state()
        exch = Exchange(exchange)
        if expiry is None:
            ex = await _guard(market_api.expiries(st, ME, underlying=underlying, exchange=exch))
            if not ex.options:
                raise ToolError(f"no option expiries for {underlying}")
            expiry = ex.options[0]
        out = await _guard(
            market_api.option_chain(
                st,
                ME,
                underlying=underlying,
                expiry=expiry,
                exchange=exch,
                strikes=min(strikes, 50),
            )
        )
        return dict(_jsonable(out))

    @mcp.tool(annotations=ro)
    async def get_quotes(symbols: list[str]) -> dict[str, Any]:
        """Live quotes. Give trading symbols (e.g. RELIANCE, NIFTY25DEC24000CE) or scrip codes
        (NSE_2885). At most 50."""
        st = get_state()
        if st.client is None:
            raise ToolError("broker client unavailable")
        refs = {s: await _resolve(st, s) for s in symbols[:50]}
        res = await st.client.get_quotes(list(refs.values()), "full")
        out: dict[str, Any] = {}
        for sym, ref in refs.items():
            q = res.data.get(ref.rest)
            out[sym] = q.model_dump(mode="json", exclude_none=True) if q else {"error": "no quote"}
        return out

    @mcp.tool(annotations=ro)
    async def get_candles(
        symbol: str,
        interval: Literal["1m", "3m", "5m", "10m", "15m", "30m", "60m", "1d"] = "5m",
        days: int = 1,
    ) -> list[dict[str, Any]]:
        """OHLCV candles for the last `days` days (max 7 intraday, 365 daily), times in IST."""
        st = get_state()
        if st.client is None:
            raise ToolError("broker client unavailable")
        ref = await _resolve(st, symbol)
        end = datetime.now(IST)
        start = end - timedelta(days=max(1, min(days, 365 if interval == "1d" else 7)))
        res = await st.client.get_historical([ref], INTERVALS[interval], start, end)
        series = res.data.get(ref.rest)
        return [
            {"t": datetime.fromtimestamp(c.ts, IST).isoformat(), "o": str(c.o), "h": str(c.h),
             "l": str(c.l), "c": str(c.c), "v": c.v}
            for c in (series.candles or [] if series else [])
        ]  # fmt: skip

    # ------------------------------------------------------------------ writes

    @mcp.tool(annotations={"readOnlyHint": True, "idempotentHint": True})
    async def validate_strategy(spec: dict[str, Any]) -> dict[str, Any]:
        """Validate and compile a strategy spec without saving it."""
        return dict(_jsonable(await strat_api.validate(strat_api.SpecIn(spec=spec), ME)))

    @mcp.tool
    async def create_strategy_version(
        spec: dict[str, Any], strategy_id: str | None = None
    ) -> dict[str, Any]:
        """Save a spec as a new strategy, or as the next version of `strategy_id`."""
        st = get_state()
        body = strat_api.SpecIn(spec=spec)
        if strategy_id:
            return dict(_jsonable(await _guard(strat_api.add_version(strategy_id, body, st, ME))))
        return dict(_jsonable(await _guard(strat_api.create(body, st, ME))))

    @mcp.tool
    async def start_paper_deployment(
        strategy_id: str, version: int | None = None, capital: float | None = None
    ) -> dict[str, Any]:
        """Deploy a strategy version in PAPER mode and start it (simulated fills, no orders)."""
        body = dep_api.DeploymentIn(
            strategy_id=strategy_id, version=version, mode="PAPER",
            capital=None if capital is None else Decimal(str(capital)),
            start=True,
        )  # fmt: skip
        return dict(_jsonable(await _guard(dep_api.create(body, get_state(), ME))))

    @mcp.tool
    async def pause_deployment(deployment_id: str) -> dict[str, Any]:
        """Pause a deployment: no new entries; open positions keep their exits."""
        d = await _guard(control.deployment_action(get_state(), deployment_id, "pause"))
        return {"paused": d.id}

    @mcp.tool(annotations={"destructiveHint": True})
    async def kill(confirm: Literal["KILL"], reason: str, scope: str = "account") -> dict[str, Any]:
        """Trigger the kill switch (account, or one deployment id): blocks entries, cancels working
        orders and squares off per the kill policy. Only after the user explicitly asks."""
        if confirm != "KILL":
            raise ToolError('confirm must be "KILL"')
        out = await _guard(control.kill(get_state(), f"MCP: {reason}"[:300], scope=scope))
        return {"queued": out.queued, "result": out.result}

    return mcp


async def _resolve(st: ApiState, symbol: str) -> ScripRef:
    s = symbol.strip()
    if "_" in s or ":" in s:
        try:
            return ScripRef.parse(s)
        except ValueError:
            pass
    stmt = (
        select(Instrument)
        .where(func.upper(Instrument.trading_symbol) == s.upper())
        .order_by(Instrument.feed_segment)
        .limit(1)
    )
    async with st.sessions() as sess:
        r = await sess.scalar(stmt)
    if r is None:
        raise ToolError(f"unknown symbol {symbol!r}; use an exact trading symbol or a scrip code")
    return ScripRef.parse(f"{r.feed_segment}_{r.security_id}")


class BearerKey:
    """ASGI guard: `Authorization: Bearer <MCP_API_KEY>`, constant-time; 503 when no key is set."""

    def __init__(self, app: ASGIApp, key: Callable[[], str]) -> None:
        self.app = app
        self.key = key

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            key = self.key()
            got = dict(scope.get("headers") or []).get(b"authorization", b"").decode("latin-1")
            status = 0
            if not key:
                status, msg = 503, b"MCP disabled: set MCP_API_KEY"
            elif not hmac.compare_digest(got.encode(), f"Bearer {key}".encode()):
                status, msg = 401, b"invalid or missing bearer key"
            if status:
                await send({
                    "type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"text/plain"), (b"www-authenticate", b"Bearer")],
                })  # fmt: skip
                await send({"type": "http.response.body", "body": msg})
                return
        await self.app(scope, receive, send)
