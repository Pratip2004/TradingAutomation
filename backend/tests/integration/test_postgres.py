"""Integration against the docker-compose Postgres, using a separate `indalgo_test` DB.
Skipped when Postgres is unreachable. Never touches the broker."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.broker.indstocks.token_store import PostgresTokenStore, StoredToken
from app.core.crypto import SecretCipher
from app.core.enums import InstrumentSource
from app.db.models import Instrument, TokenRecord
from app.instruments.parsing import parse_instruments_csv
from app.instruments.repository import PostgresInstrumentRepository
from tests.conftest import fixture_text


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
