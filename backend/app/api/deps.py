"""Shared API state and dependencies (auth, CSRF)."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.security import CSRF_COOKIE, CSRF_HEADER, SESSION_COOKIE, LoginThrottle, read
from app.backtest_bridge.client import EngineClient
from app.backtest_bridge.service import BacktestService
from app.backtest_bridge.store import BacktestStore
from app.broker.indstocks.auth import TokenManager
from app.broker.indstocks.client import IndstocksClient
from app.config import Settings
from app.core.clock import Clock
from app.instruments.repository import PostgresInstrumentRepository
from app.notify.outbox import Outbox
from app.oms.pg_store import PostgresOrderStore
from app.risk.limits import HardCaps
from app.risk.store import PostgresKillStore, RiskLimitsRepository
from app.strategy.repository import PostgresRuntimeStateStore, StrategyRepository
from app.trading.bus import CommandClient


@dataclass
class ApiState:
    settings: Settings
    clock: Clock
    sessions: async_sessionmaker[AsyncSession]
    redis: Redis
    client: IndstocksClient | None  # read-only broker calls (None in tests)
    tokens: TokenManager | None
    commands: CommandClient
    strategies: StrategyRepository
    states: PostgresRuntimeStateStore
    orders: PostgresOrderStore
    kills: PostgresKillStore
    limits: RiskLimitsRepository
    instruments: PostgresInstrumentRepository
    throttle: LoginThrottle
    backtests: BacktestService

    @classmethod
    def build(
        cls,
        *,
        settings: Settings,
        clock: Clock,
        sessions: async_sessionmaker[AsyncSession],
        redis: Redis,
        client: IndstocksClient | None,
        tokens: TokenManager | None,
    ) -> ApiState:
        return cls(
            settings=settings,
            clock=clock,
            sessions=sessions,
            redis=redis,
            client=client,
            tokens=tokens,
            commands=CommandClient(redis, clock),
            strategies=StrategyRepository(sessions, clock),
            states=PostgresRuntimeStateStore(sessions),
            orders=PostgresOrderStore(sessions),
            kills=PostgresKillStore(sessions),
            limits=RiskLimitsRepository(sessions, HardCaps.from_settings(settings), clock),
            instruments=PostgresInstrumentRepository(sessions),
            throttle=LoginThrottle(clock),
            backtests=BacktestService(
                BacktestStore(sessions, clock),
                EngineClient(settings.backtest_engine_url, settings.backtest_engine_health_path),
                clock,
                notify=Outbox(redis, clock).alert,
            ),
        )


def get_state(request: Request) -> ApiState:
    st: ApiState = request.app.state.api
    return st


State = Annotated[ApiState, Depends(get_state)]


def current_user(request: Request, st: State) -> str:
    token = request.cookies.get(SESSION_COOKIE)
    user = read(token, st.settings.jwt_secret.get_secret_value()) if token else None
    if user is None or user != st.settings.admin_username:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not signed in")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        cookie = request.cookies.get(CSRF_COOKIE) or ""
        header = request.headers.get(CSRF_HEADER) or ""
        if not cookie or not secrets.compare_digest(cookie, header):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF token missing or wrong")
    return user


User = Annotated[str, Depends(current_user)]
