"""token.regenerate runs in the background so the sequential command server never blocks."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.worker import token_regenerate_handler


class FakeTokens:
    def __init__(self, delay: float = 0.0, error: Exception | None = None) -> None:
        self.delay, self.error, self.calls = delay, error, 0

    async def generate(self, *, force: bool = False) -> Any:
        assert force
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return object()


async def test_fast_success_reports_finished() -> None:
    h = token_regenerate_handler(FakeTokens(), quick_fail_s=0.5)  # type: ignore[arg-type]
    assert await h({}) == {"started": True, "finished": True}


async def test_slow_generation_returns_immediately_and_dedupes() -> None:
    t = FakeTokens(delay=0.3)
    h = token_regenerate_handler(t, quick_fail_s=0.01)  # type: ignore[arg-type]
    assert await h({}) == {"started": True, "finished": False}
    again = await h({})
    assert again["started"] is False and t.calls == 1
    await asyncio.sleep(0.35)
    assert (await h({}))["started"] is True and t.calls == 2


async def test_quick_failure_surfaces() -> None:
    h = token_regenerate_handler(FakeTokens(error=RuntimeError("cooldown: 42s")), quick_fail_s=0.5)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="cooldown"):
        await h({})
