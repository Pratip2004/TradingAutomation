"""Token persistence: Postgres (encrypted) + Redis mirror."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.crypto import SecretCipher
from app.core.logging import get_logger
from app.db.models import TokenRecord

log = get_logger(__name__)

REDIS_TOKEN_KEY = "broker:token"  # noqa: S105 (key name, not a secret)


@dataclass(frozen=True, slots=True)
class StoredToken:
    token: str
    expires_at: datetime
    generated_at: datetime

    def __repr__(self) -> str:  # never leak the token via repr
        return f"StoredToken(expires_at={self.expires_at.isoformat()}, token=****)"


class TokenStore(Protocol):
    async def load(self) -> StoredToken | None: ...
    async def save(self, token: StoredToken) -> None: ...


class InMemoryTokenStore:
    def __init__(self, initial: StoredToken | None = None) -> None:
        self.current = initial

    async def load(self) -> StoredToken | None:
        return self.current

    async def save(self, token: StoredToken) -> None:
        self.current = token


class PostgresTokenStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], cipher: SecretCipher) -> None:
        self._sessions = sessions
        self._cipher = cipher

    async def load(self) -> StoredToken | None:
        async with self._sessions() as s:
            row = (
                await s.execute(
                    select(TokenRecord).order_by(TokenRecord.generated_at.desc()).limit(1)
                )
            ).scalar_one_or_none()
        if row is None:
            return None
        return StoredToken(
            token=self._cipher.decrypt(row.encrypted_token),
            expires_at=row.expires_at,
            generated_at=row.generated_at,
        )

    async def save(self, token: StoredToken) -> None:
        async with self._sessions() as s, s.begin():
            s.add(
                TokenRecord(
                    encrypted_token=self._cipher.encrypt(token.token),
                    expires_at=token.expires_at,
                    generated_at=token.generated_at,
                )
            )


class RedisTokenMirror:
    def __init__(self, redis: Redis, cipher: SecretCipher) -> None:
        self._redis = redis
        self._cipher = cipher

    async def load(self) -> StoredToken | None:
        raw = await self._redis.get(REDIS_TOKEN_KEY)
        if not raw:
            return None
        d = json.loads(raw)
        return StoredToken(
            token=self._cipher.decrypt(d["enc"]),
            expires_at=datetime.fromisoformat(d["expires_at"]),
            generated_at=datetime.fromisoformat(d["generated_at"]),
        )

    async def save(self, token: StoredToken) -> None:
        payload = json.dumps(
            {
                "enc": self._cipher.encrypt(token.token),
                "expires_at": token.expires_at.isoformat(),
                "generated_at": token.generated_at.isoformat(),
            }
        )
        await self._redis.set(REDIS_TOKEN_KEY, payload, exat=int(token.expires_at.timestamp()))


class MirroredTokenStore:
    """Postgres is the source of truth; Redis is a fast mirror. Redis failures are non-fatal."""

    def __init__(self, primary: TokenStore, mirror: TokenStore) -> None:
        self._primary = primary
        self._mirror = mirror

    async def load(self) -> StoredToken | None:
        try:
            t = await self._mirror.load()
            if t is not None:
                return t
        except Exception as e:
            log.warning("token_mirror_load_failed", error=str(e))
        t = await self._primary.load()
        if t is not None:
            try:
                await self._mirror.save(t)
            except Exception as e:
                log.warning("token_mirror_save_failed", error=str(e))
        return t

    async def save(self, token: StoredToken) -> None:
        await self._primary.save(token)
        try:
            await self._mirror.save(token)
        except Exception as e:
            log.warning("token_mirror_save_failed", error=str(e))
