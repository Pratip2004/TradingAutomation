"""Integration against the docker-compose Postgres, using a separate `indalgo_test` DB.
Skipped when Postgres is unreachable. Never touches the broker."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.broker.indstocks.token_store import PostgresTokenStore, StoredToken
from app.core.crypto import SecretCipher
from app.core.enums import InstrumentSource
from app.db.base import Base
from app.db.models import Instrument, TokenRecord
from app.instruments.parsing import parse_instruments_csv
from app.instruments.repository import PostgresInstrumentRepository
from tests.conftest import fixture_text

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


async def test_instrument_upsert_and_prune(sessions: async_sessionmaker[AsyncSession]) -> None:
    repo = PostgresInstrumentRepository(sessions)
    rows = list(parse_instruments_csv(fixture_text("instruments_fno.csv"), InstrumentSource.FNO))
    assert await repo.replace_source(InstrumentSource.FNO, rows, date(2026, 12, 20)) == 3
    # duplicate ids inside one batch are tolerated (seen in the real equity CSV)
    assert (
        await repo.replace_source(InstrumentSource.FNO, [*rows, rows[0]], date(2026, 12, 20)) == 3
    )
    # next day: one contract gone
    assert await repo.replace_source(InstrumentSource.FNO, rows[:2], date(2026, 12, 21)) == 2
    async with sessions() as s:
        got = (await s.execute(select(Instrument).order_by(Instrument.security_id))).scalars().all()
    assert [i.security_id for i in got] == ["51011", "51012"]
    assert got[0].tick_size is not None and str(got[0].tick_size) == "0.0500"
    found = await repo.find_by_symbol("nifty24dec26c26000")
    assert len(found) == 1 and found[0].lot_size == 75
    with pytest.raises(ValueError):
        await repo.replace_source(InstrumentSource.FNO, [], date(2026, 12, 22))


async def test_token_store_encrypted(sessions: async_sessionmaker[AsyncSession]) -> None:
    store = PostgresTokenStore(sessions, SecretCipher(Fernet.generate_key().decode()))
    assert await store.load() is None
    now = datetime(2026, 12, 21, 1, 35, tzinfo=UTC)
    await store.save(StoredToken("token-one-1111", now + timedelta(hours=1), now))
    await store.save(
        StoredToken("token-two-2222", now + timedelta(days=1), now + timedelta(minutes=1))
    )
    got = await store.load()
    assert got is not None and got.token == "token-two-2222"
    async with sessions() as s:
        raw = (await s.execute(select(TokenRecord.encrypted_token))).scalars().all()
    assert all("token-" not in r for r in raw)
