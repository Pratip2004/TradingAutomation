"""Per-category token buckets (in-process) + daily usage counters (Redis).

These are API politeness limiters. The global 8 OPS order ceiling is a separate,
hard bucket owned by the OMS (rule 6).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from redis.asyncio import Redis

from app.core.clock import IST, Clock, SystemClock
from app.core.logging import get_logger

log = get_logger(__name__)


class RateCategory(StrEnum):
    ORDERS = "orders"
    QUOTES = "quotes"
    DATA = "data"
    NON_TRADING = "non_trading"


@dataclass(frozen=True)
class CategoryLimit:
    per_second: float
    per_day: int | None


# Docs §Conventions (verified 2026-12-20). Orders: 10/s at the broker; OMS caps at 8/s globally.
DEFAULT_LIMITS: dict[RateCategory, CategoryLimit] = {
    RateCategory.ORDERS: CategoryLimit(10, None),
    RateCategory.QUOTES: CategoryLimit(5, 100_000),
    RateCategory.DATA: CategoryLimit(5, 100_000),
    RateCategory.NON_TRADING: CategoryLimit(15, 100_000),
}

DAILY_WARN_FRACTION = 0.8


class TokenBucket:
    def __init__(
        self,
        rate_per_s: float,
        capacity: float | None = None,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if rate_per_s <= 0:
            raise ValueError("rate must be positive")
        self._rate = rate_per_s
        self._capacity = capacity if capacity is not None else rate_per_s
        self._tokens = self._capacity
        self._monotonic = monotonic
        self._sleep = sleep
        self._last = monotonic()
        self._lock = asyncio.Lock()

    def _refill(self) -> None:
        now = self._monotonic()
        self._tokens = min(self._capacity, self._tokens + (now - self._last) * self._rate)
        self._last = now

    async def acquire(self, n: float = 1.0) -> None:
        if n > self._capacity:
            raise ValueError("request exceeds bucket capacity")
        async with self._lock:
            while True:
                self._refill()
                if self._tokens >= n:
                    self._tokens -= n
                    return
                await self._sleep((n - self._tokens) / self._rate)

    def try_acquire(self, n: float = 1.0) -> bool:
        self._refill()
        if self._tokens >= n:
            self._tokens -= n
            return True
        return False


class DailyUsageCounter(Protocol):
    async def incr(self, category: RateCategory) -> int: ...


class InMemoryDailyCounter:
    def __init__(self, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self._counts: dict[tuple[str, str], int] = {}

    async def incr(self, category: RateCategory) -> int:
        key = (category.value, self._clock.now().astimezone(IST).date().isoformat())
        self._counts[key] = self._counts.get(key, 0) + 1
        return self._counts[key]


class RedisDailyCounter:
    def __init__(self, redis: Redis, clock: Clock | None = None) -> None:
        self._redis = redis
        self._clock = clock or SystemClock()

    async def incr(self, category: RateCategory) -> int:
        day = self._clock.now().astimezone(IST).date().isoformat()
        key = f"ratelimit:daily:{category.value}:{day}"
        pipe = self._redis.pipeline()
        pipe.incr(key)
        pipe.expire(key, 2 * 86400)
        count, _ = await pipe.execute()
        return int(count)


class RateLimiter:
    """Combines per-second buckets with daily usage tracking (warn at 80%)."""

    def __init__(
        self,
        limits: dict[RateCategory, CategoryLimit] | None = None,
        daily: DailyUsageCounter | None = None,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._limits = limits or DEFAULT_LIMITS
        self._buckets = {
            c: TokenBucket(lim.per_second, monotonic=monotonic, sleep=sleep)
            for c, lim in self._limits.items()
        }
        self._daily = daily
        self._warned: set[tuple[RateCategory, str]] = set()

    async def acquire(self, category: RateCategory) -> None:
        await self._buckets[category].acquire()
        if self._daily is None:
            return
        try:
            count = await self._daily.incr(category)
        except Exception as e:  # Redis down must not block trading reads
            log.warning("daily_counter_failed", category=category.value, error=str(e))
            return
        per_day = self._limits[category].per_day
        if per_day and count >= per_day * DAILY_WARN_FRACTION:
            day = datetime.now(IST).date().isoformat()
            if (category, day) not in self._warned:
                self._warned.add((category, day))
                log.warning(
                    "daily_rate_limit_80pct", category=category.value, count=count, limit=per_day
                )
