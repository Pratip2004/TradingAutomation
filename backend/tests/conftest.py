from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

# Never let tests pick up a real .env with live credentials.
os.environ.setdefault("APP_ENV", "test")
os.environ["LIVE_TRADING_ENABLED"] = "false"

from app.broker.indstocks.client import IndstocksClient
from app.broker.indstocks.ratelimit import CategoryLimit, RateCategory, RateLimiter

FIXTURES = Path(__file__).parent / "fixtures" / "indstocks"
BASE = "https://api.indstocks.test"
TOKEN = "tok-abcdef-123456789"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


async def _no_sleep(_: float) -> None:
    return None


@pytest.fixture
def fast_limiter() -> RateLimiter:
    big = CategoryLimit(1000, None)
    return RateLimiter({c: big for c in RateCategory})


@pytest.fixture
async def client(fast_limiter: RateLimiter) -> AsyncIterator[IndstocksClient]:
    async def provider() -> str:
        return TOKEN

    http = httpx.AsyncClient()
    c = IndstocksClient(
        base_url=BASE, token_provider=provider, limiter=fast_limiter, http=http, sleep=_no_sleep
    )
    yield c
    await http.aclose()


@pytest.fixture
def t0() -> datetime:
    # 2026-12-21 07:05:10 IST, 10s into a TOTP window
    return datetime(2026, 12, 21, 1, 35, 10, tzinfo=UTC)
