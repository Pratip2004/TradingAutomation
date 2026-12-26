"""Shared integration fixtures: a separate `indalgo_test` DB on the docker-compose Postgres, rebuilt
from the models for every test. Skipped when Postgres is unreachable. Never touches the broker."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.deps import ApiState
from app.api.security import hash_password
from app.config import Settings, get_settings
from app.core.clock import SystemClock
from app.db import models  # noqa: F401  (register tables)
from app.db.base import Base
from app.trading.bus import HEARTBEAT_KEY, CommandServer

PASSWORD = "correct horse battery"

ADMIN_URL = os.environ.get(
    "TEST_DATABASE_ADMIN_URL", "postgresql+asyncpg://indalgo:indalgo@localhost:5433/postgres"
)
TEST_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://indalgo:indalgo@localhost:5433/indalgo_test"
)


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    admin = create_async_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = 'indalgo_test'")
            )
            if not exists:
                await conn.execute(text("CREATE DATABASE indalgo_test"))
    except OSError as e:
        pytest.skip(f"postgres unavailable: {e}")
    finally:
        await admin.dispose()
    engine = create_async_engine(TEST_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def redis_url() -> str:
    base = get_settings().redis_url.rsplit("/", 1)[0]
    return f"{base}/14"


def test_settings() -> Settings:
    s = get_settings().model_copy()
    s.admin_username = "pratip"
    s.admin_password_hash = SecretStr(hash_password(PASSWORD))
    s.jwt_secret = SecretStr("x" * 48)
    s.app_env = "test"
    return s


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r: Redis = Redis.from_url(redis_url(), decode_responses=True)
    try:
        await r.ping()
    except Exception as e:
        pytest.skip(f"redis unavailable: {e}")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest.fixture
def state(sessions: async_sessionmaker[AsyncSession], redis: Redis) -> ApiState:
    return ApiState.build(settings=test_settings(), clock=SystemClock(), sessions=sessions,
                          redis=redis, client=None, tokens=None)  # fmt: skip


@pytest.fixture
async def worker(redis: Redis) -> AsyncIterator[list[tuple[str, dict[str, Any]]]]:
    """A stub worker: records commands, answers them, keeps a heartbeat and a state snapshot."""
    calls: list[tuple[str, dict[str, Any]]] = []

    def handler(name: str) -> Any:
        async def run(args: dict[str, Any]) -> Any:
            calls.append((name, args))
            if name == "kill":
                return {"scope": args["scope"], "activated": True}
            if name == "reconcile":
                return {"clean": True, "updated": [], "issues": []}
            if name == "token.regenerate":
                return {"started": True, "finished": False}
            return {"ok": True}

        return run

    names = ["token.regenerate", "deployment.start", "deployment.pause", "deployment.resume",
             "deployment.stop", "deployment.unhalt", "kill", "kill.reset", "limits.reload",
             "reconcile"]  # fmt: skip
    srv = CommandServer(redis, {n: handler(n) for n in names})
    await redis.set(HEARTBEAT_KEY, "now", ex=60)
    task = asyncio.create_task(srv.run())
    yield calls
    task.cancel()
