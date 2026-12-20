"""Shared integration fixtures: a separate `indalgo_test` DB on the docker-compose Postgres, rebuilt
from the models for every test. Skipped when Postgres is unreachable. Never touches the broker."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db import models  # noqa: F401  (register tables)
from app.db.base import Base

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
