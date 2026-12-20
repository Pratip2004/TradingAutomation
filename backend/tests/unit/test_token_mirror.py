from __future__ import annotations

from datetime import UTC, datetime, timedelta

import fakeredis.aioredis
from cryptography.fernet import Fernet

from app.broker.indstocks.token_store import (
    REDIS_TOKEN_KEY,
    InMemoryTokenStore,
    MirroredTokenStore,
    RedisTokenMirror,
    StoredToken,
)
from app.core.crypto import SecretCipher


async def test_mirror_roundtrip_and_fallback() -> None:
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    cipher = SecretCipher(Fernet.generate_key().decode())
    mirror = RedisTokenMirror(redis, cipher)
    primary = InMemoryTokenStore()
    store = MirroredTokenStore(primary, mirror)
    now = datetime.now(UTC)
    t = StoredToken("tok-mirror-9999", now + timedelta(hours=2), now)
    await store.save(t)
    raw = await redis.get(REDIS_TOKEN_KEY)
    assert raw and "tok-mirror" not in raw
    assert 0 < await redis.ttl(REDIS_TOKEN_KEY) <= 7200
    loaded = await store.load()
    assert loaded is not None and loaded.token == t.token
    await redis.delete(REDIS_TOKEN_KEY)
    assert (await store.load()) == t  # falls back to primary and re-mirrors
    assert await redis.get(REDIS_TOKEN_KEY)


async def test_mirror_failure_is_non_fatal() -> None:
    class Broken:
        async def load(self) -> StoredToken | None:
            raise ConnectionError("redis down")

        async def save(self, token: StoredToken) -> None:
            raise ConnectionError("redis down")

    primary = InMemoryTokenStore()
    store = MirroredTokenStore(primary, Broken())
    now = datetime.now(UTC)
    t = StoredToken("tok-x-12345678", now + timedelta(hours=1), now)
    await store.save(t)
    assert await store.load() == t
