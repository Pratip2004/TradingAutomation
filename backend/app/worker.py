"""Trading runtime entrypoint (separate process).

Token + instruments jobs, the market-data pipeline (price feed pool, candles, health, Redis
mirror), the order-update listener (log only) and the trading engine (paper deployments, risk,
kill switch), which the API drives over the Redis command channel (`app.trading.bus`).
"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Awaitable, Callable
from typing import Any

from app.broker.indstocks.auth import TokenManager
from app.config import get_settings
from app.core.container import build_container
from app.core.logging import configure_logging, get_logger
from app.marketdata.history import CandleStore
from app.marketdata.service import MarketDataService, parse_watchlist
from app.marketdata.ticks import FeedMode
from app.scheduler.jobs import build_scheduler, job_instruments, job_token
from app.scheduler.reports import add_report_jobs
from app.trading.wiring import EngineRunner, build_engine

log = get_logger(__name__)

Handler = Callable[[dict[str, Any]], Awaitable[Any]]


def token_regenerate_handler(tokens: TokenManager, quick_fail_s: float = 2.0) -> Handler:
    """`token.regenerate`: forced generation in the background.

    The command server is sequential, and a generation can wait ~30 s for a TOTP window; running
    it as a task keeps kill commands flowing. Quick failures (cooldown, lockout) surface to the
    caller; later ones are alerted by the TokenManager. Never returns the token.
    """
    running: list[asyncio.Task[Any]] = []

    def _done(t: asyncio.Task[Any]) -> None:
        if not t.cancelled() and t.exception() is not None:
            log.warning("token.regenerate_failed", error=str(t.exception()))

    async def handle(_a: dict[str, Any]) -> dict[str, Any]:
        if running and not running[-1].done():
            return {"started": False, "reason": "a regeneration is already running"}
        task = asyncio.create_task(tokens.generate(force=True), name="token-regenerate")
        task.add_done_callback(_done)
        running[:] = [task]
        done, _ = await asyncio.wait({task}, timeout=quick_fail_s)
        if done and (exc := task.exception()) is not None:
            raise exc
        return {"started": True, "finished": bool(done)}

    return handle


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    async with build_container(settings) as c:
        log.info("worker_starting", live_trading_enabled=settings.live_trading_enabled)
        await job_token(c)  # on-demand at startup if missing/expired
        await job_instruments(c)
        sched = build_scheduler(c)
        sched.start()

        md = MarketDataService(
            settings=settings,
            client=c.client,
            token_provider=c.tokens.get_token,
            on_auth_failure=c.tokens.handle_rejection,
            redis=c.redis,
            store=CandleStore(settings.data_dir),
        )
        await md.start()
        watch = parse_watchlist(settings.feed_watchlist)
        if watch:
            await md.watch("watchlist", watch, FeedMode.FULL)
        runner = EngineRunner(
            build_engine(c, md, md.clock, md.calendar),
            md,
            c.redis,
            extra={"token.regenerate": token_regenerate_handler(c.tokens)},
        )
        add_report_jobs(sched, c, runner, md)
        engine_task = asyncio.create_task(runner.run(), name="engine")
        log.info("worker_ready", watchlist=[r.ws for r in watch])
        done, _ = await asyncio.wait(
            [engine_task, asyncio.create_task(stop.wait())], return_when=asyncio.FIRST_COMPLETED
        )
        if engine_task in done and engine_task.exception() is not None:
            log.error("engine_crashed", error=repr(engine_task.exception()))
        engine_task.cancel()
        await md.stop()
        sched.shutdown(wait=False)
        log.info("worker_stopped")


if __name__ == "__main__":
    asyncio.run(run())
