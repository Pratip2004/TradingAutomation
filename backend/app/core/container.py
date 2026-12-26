"""Explicit wiring of Phase 1 services (no hidden singletons beyond settings)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.broker.indstocks.auth import TokenManager
from app.broker.indstocks.client import IndstocksClient
from app.broker.indstocks.ratelimit import RateLimiter, RedisDailyCounter
from app.broker.indstocks.token_store import (
    MirroredTokenStore,
    PostgresTokenStore,
    RedisTokenMirror,
)
from app.config import Settings
from app.core.crypto import SecretCipher
from app.db.session import make_engine, make_sessionmaker
from app.notify.outbox import Outbox


@dataclass
class Container:
    settings: Settings
    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]
    redis: Redis
    tokens: TokenManager
    client: IndstocksClient


@asynccontextmanager
async def build_container(settings: Settings) -> AsyncIterator[Container]:
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    redis: Redis = Redis.from_url(settings.redis_url, decode_responses=True)
    cipher = SecretCipher(settings.fernet_key.get_secret_value())
    store = MirroredTokenStore(
        PostgresTokenStore(sessions, cipher), RedisTokenMirror(redis, cipher)
    )
    http = httpx.AsyncClient(timeout=settings.http_timeout_s, http2=False)
    tokens = TokenManager(
        client_id=settings.indstocks_client_id.get_secret_value(),
        mpin=settings.indstocks_mpin.get_secret_value(),
        totp_secret=settings.indstocks_totp_secret.get_secret_value(),
        token_url=settings.indstocks_token_url,
        store=store,
        http=http,
        alert=Outbox(redis).alert,  # token failures reach the UI and Telegram
    )
    client = IndstocksClient(
        base_url=settings.indstocks_base_url,
        token_provider=tokens.get_token,
        limiter=RateLimiter(daily=RedisDailyCounter(redis)),
        http=http,
        on_token_rejected=tokens.handle_rejection,
    )
    try:
        yield Container(settings, engine, sessions, redis, tokens, client)
    finally:
        await http.aclose()
        await redis.aclose()
        await engine.dispose()
