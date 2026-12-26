"""FastAPI app factory (API process). Reads Postgres/Redis, sends commands to the worker over Redis;
never holds a broker adapter or places orders. Bind it to 127.0.0.1 (see docs/runbook.md)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import FastAPI, WebSocket
from sqlalchemy import text

from app.api import auth, backtest, broker, deployments, market, notify, risk, strategies, trading
from app.api.deps import ApiState
from app.api.security import SESSION_COOKIE, read
from app.api.stream import build_router
from app.config import Settings, get_settings
from app.core.clock import Clock, SystemClock
from app.core.container import build_container
from app.core.logging import configure_logging
from app.mcp.server import BearerKey, build_mcp


def create_app(
    settings: Settings | None = None,
    *,
    state: ApiState | None = None,
    clock: Clock | None = None,
) -> FastAPI:
    """`state` injects a prebuilt ApiState (tests); otherwise the container is built at startup."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    mcp_http = build_mcp(lambda: app.state.api).http_app(path="/")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(mcp_http.lifespan(mcp_http))
            if state is None:
                c = await stack.enter_async_context(build_container(settings))
                app.state.api = ApiState.build(
                    settings=settings,
                    clock=clock or SystemClock(),
                    sessions=c.sessions,
                    redis=c.redis,
                    client=c.client,
                    tokens=c.tokens,
                )
            else:
                app.state.api = state
            # Phase 7: watch submitted backtests until the engine finishes them (resumes on
            # restart). Tests that inject `state` drive it with poll_once() instead.
            stop = asyncio.Event()
            watcher = (
                asyncio.create_task(app.state.api.backtests.run(stop), name="backtest-watch")
                if state is None
                else None
            )
            try:
                yield
            finally:
                stop.set()
                if watcher is not None:
                    await asyncio.gather(watcher, return_exceptions=True)

    app = FastAPI(title="IndAlgo", version="0.7.0", lifespan=lifespan)
    if state is not None:
        app.state.api = state

    for r in (auth, strategies, deployments, trading, risk, market, broker, notify, backtest):
        app.include_router(r.router)

    def authorize(ws: WebSocket) -> bool:
        st: ApiState = ws.app.state.api
        token = ws.cookies.get(SESSION_COOKIE)
        user = read(token, st.settings.jwt_secret.get_secret_value()) if token else None
        return user is not None and user == st.settings.admin_username

    class _LazyRedis:  # the stream router needs Redis before the lifespan has built it
        def __getattr__(self, name: str) -> Any:
            return getattr(app.state.api.redis, name)

    app.include_router(build_router(_LazyRedis(), authorize))  # type: ignore[arg-type]

    # MCP (streamable HTTP) for Claude: bearer MCP_API_KEY; disabled (503) while it's empty.
    app.mount("/mcp", BearerKey(mcp_http, lambda: settings.mcp_api_key.get_secret_value()))

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        st: ApiState = app.state.api
        checks: dict[str, Any] = {}
        try:
            async with st.sessions() as s:
                await s.execute(text("SELECT 1"))
            checks["db"] = "ok"
        except Exception as e:
            checks["db"] = f"error: {type(e).__name__}"
        try:
            await st.redis.ping()
            checks["redis"] = "ok"
        except Exception as e:
            checks["redis"] = f"error: {type(e).__name__}"
        checks["worker"] = "ok" if await st.commands.heartbeat() else "down"
        ok = checks["db"] == "ok" and checks["redis"] == "ok"
        return {"status": "ok" if ok else "degraded", "checks": checks}

    return app


app = create_app()  # uvicorn app.main:app --host 127.0.0.1 --port 8001
