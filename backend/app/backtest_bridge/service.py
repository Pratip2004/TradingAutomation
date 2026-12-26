"""Backtest bridge service: translate → submit → watch → store (Phase 7).

The watcher runs in the API process. It reads the active requests from Postgres on every pass,
so an API restart simply resumes watching. Engine jobs are in-memory there: if the engine
restarts, its job 404s and the request becomes `lost`. Nothing here touches the broker.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from typing import Any

import structlog

from app.backtest_bridge.client import (
    EngineClient,
    EngineError,
    EngineHealth,
    EngineUnreachable,
    JobLost,
)
from app.backtest_bridge.store import BacktestRow, BacktestStore
from app.backtest_bridge.translator import backtestability, to_engine_spec
from app.core.clock import Clock, to_ist
from app.strategy.schema import StrategySpec

log = structlog.get_logger(__name__)

HEALTH_TTL = timedelta(seconds=10)
POLL_EVERY_S = 3.0
GIVE_UP_AFTER = timedelta(hours=6)  # a job still "running" this long is treated as failed
MAX_RANGE_DAYS = 3 * 366
SUMMARY_KEYS = (
    "net_pnl",
    "trades",
    "win_rate",
    "max_drawdown",
    "profit_factor",
    "sharpe",
    "avg_trade",
    "costs",
)

Notify = Callable[[str, str], Awaitable[None]]  # (level, message)


class BacktestRefused(Exception):
    """The request can't be sent (not backtestable, bad dates, engine rejected it)."""


def summarize(result: dict[str, Any]) -> dict[str, Any]:
    m = result.get("metrics") or {}
    out = {k: m.get(k) for k in SUMMARY_KEYS if k in m}
    if "engine_version" in result:
        out["engine_version"] = result["engine_version"]
    return out


def check_dates(from_date: date, to_date: date, today: date) -> None:
    if to_date < from_date:
        raise BacktestRefused("The end date is before the start date.")
    if to_date > today:
        raise BacktestRefused("The end date is in the future.")
    if (to_date - from_date).days > MAX_RANGE_DAYS:
        raise BacktestRefused("Backtest at most 3 years at a time.")


class BacktestService:
    def __init__(
        self,
        store: BacktestStore,
        client: EngineClient,
        clock: Clock,
        notify: Notify | None = None,
    ) -> None:
        self.store = store
        self.client = client
        self._clock = clock
        self._notify = notify
        self._health: tuple[datetime, EngineHealth] | None = None

    # ------------------------------------------------------------------ health

    async def health(self, fresh: bool = False) -> EngineHealth:
        now = self._clock.now()
        if not fresh and self._health and now - self._health[0] < HEALTH_TTL:
            return self._health[1]
        h = await self.client.health()
        self._health = (now, h)
        return h

    # ------------------------------------------------------------------ submit

    async def submit(
        self,
        spec: StrategySpec,
        from_date: date,
        to_date: date,
        *,
        strategy_id: str | None = None,
        strategy_version: int | None = None,
    ) -> BacktestRow:
        reasons = backtestability(spec)
        if reasons:
            raise BacktestRefused(" ".join(reasons))
        check_dates(from_date, to_date, to_ist(self._clock.now()).date())
        engine_spec = to_engine_spec(spec)
        try:
            job_id = await self.client.submit(engine_spec, from_date, to_date)
        except EngineUnreachable:
            self._health = None
            raise
        except EngineError as e:
            raise BacktestRefused(f"The engine refused the spec: {e.args[0]}") from e
        row = await self.store.create(
            name=spec.name,
            underlying=spec.underlying,
            strategy_id=strategy_id,
            strategy_version=strategy_version,
            from_date=from_date,
            to_date=to_date,
            spec=spec.model_dump(mode="json"),
            engine_spec=engine_spec,
            engine_job_id=job_id,
        )
        log.info("backtest.submitted", backtest_id=row.id, job_id=job_id, name=spec.name)
        return row

    # ------------------------------------------------------------------ watch

    async def poll_once(self) -> int:
        """Advance every active request once. Returns how many are still active."""
        active = await self.store.active()
        still = 0
        for row in active:
            if not await self._poll(row):
                still += 1
        return still

    async def _poll(self, row: BacktestRow) -> bool:
        """True when the row reached a terminal state."""
        now = self._clock.now()
        if row.engine_job_id is None:
            await self.store.update(row.id, status="error", error="no engine job id")
            return True
        try:
            job = await self.client.job(row.engine_job_id)
        except JobLost:
            await self.store.update(
                row.id,
                status="lost",
                error="The engine restarted and lost this job. Run it again.",
                message="",
            )
            await self._tell("warning", f"Backtest lost (engine restarted): {row.name}")
            return True
        except EngineError as e:
            if now - row.created_at > GIVE_UP_AFTER:
                await self.store.update(
                    row.id, status="error", error=f"Gave up waiting for the engine: {e}"
                )
                return True
            await self.store.update(row.id, message="Engine unreachable: waiting")
            return False
        if job.status == "done" and job.result is not None:
            result = job.result
            run_id = result.get("run_id")
            summary = summarize(result)
            await self.store.update(
                row.id,
                status="done",
                result=result,
                summary=summary,
                engine_run_id=run_id if isinstance(run_id, str) else None,
                progress_done=job.total or job.done,
                progress_total=job.total,
                message="Done",
            )
            log.info("backtest.done", backtest_id=row.id, **summary)
            pnl = summary.get("net_pnl")
            trades = summary.get("trades")
            await self._tell(
                "info",
                f"Backtest done: {row.name} ({row.from_date} → {row.to_date}): "
                f"{trades} trades, net ₹{pnl:,.0f}"
                if isinstance(pnl, (int, float))
                else f"Backtest done: {row.name}",
            )
            return True
        if job.status == "error":
            await self.store.update(
                row.id, status="error", error=job.error or "engine error", message=""
            )
            await self._tell("warning", f"Backtest failed: {row.name}: {job.error or 'error'}")
            return True
        if now - row.created_at > GIVE_UP_AFTER:
            await self.store.update(row.id, status="error", error="Timed out after 6 hours")
            return True
        await self.store.update(
            row.id, progress_done=job.done, progress_total=job.total, message=job.message
        )
        return False

    async def _tell(self, level: str, message: str) -> None:
        if self._notify is None:
            return
        try:
            await self._notify(level, message)
        except Exception:
            log.warning("backtest.notify_failed", exc_info=True)

    async def run(self, stop: asyncio.Event | None = None) -> None:
        """The watcher loop (API lifespan task)."""
        stop = stop or asyncio.Event()
        while not stop.is_set():
            try:
                await self.poll_once()
            except Exception:
                log.exception("backtest.watch_failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=POLL_EVERY_S)
