from __future__ import annotations

import pytest

from app.broker.indstocks.ratelimit import (
    CategoryLimit,
    InMemoryDailyCounter,
    RateCategory,
    RateLimiter,
    TokenBucket,
)


class FakeTime:
    def __init__(self) -> None:
        self.t = 0.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


async def test_bucket_burst_then_throttle() -> None:
    ft = FakeTime()
    b = TokenBucket(5, monotonic=ft.monotonic, sleep=ft.sleep)
    for _ in range(5):
        await b.acquire()
    assert ft.slept == []
    await b.acquire()
    assert ft.slept and pytest.approx(ft.slept[0], rel=1e-6) == 0.2


async def test_bucket_rate_over_time() -> None:
    ft = FakeTime()
    b = TokenBucket(8, monotonic=ft.monotonic, sleep=ft.sleep)
    for _ in range(8 + 80):
        await b.acquire()
    # 80 beyond the burst at 8/s take ~10s
    assert ft.t == pytest.approx(10.0, rel=1e-6)


async def test_try_acquire() -> None:
    ft = FakeTime()
    b = TokenBucket(1, monotonic=ft.monotonic, sleep=ft.sleep)
    assert b.try_acquire()
    assert not b.try_acquire()
    ft.t += 1
    assert b.try_acquire()


async def test_daily_counter_counts() -> None:
    counter = InMemoryDailyCounter()
    ft = FakeTime()
    lim = RateLimiter(
        {c: CategoryLimit(1000, 10) for c in RateCategory},
        counter,
        monotonic=ft.monotonic,
        sleep=ft.sleep,
    )
    for _ in range(9):
        await lim.acquire(RateCategory.QUOTES)
    assert await counter.incr(RateCategory.QUOTES) == 10
