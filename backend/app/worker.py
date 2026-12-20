"""Trading runtime entrypoint (separate process).

Phase 2: token + instruments jobs, market-data pipeline (price feed pool, candles, health,
Redis mirror) and the order-update listener (log only).
"""

from __future__ import annotations

import asyncio
import signal

from app.config import get_settings
from app.core.container import build_container
from app.core.logging import configure_logging, get_logger
from app.marketdata.history import CandleStore
from app.marketdata.service import MarketDataService, parse_watchlist
from app.marketdata.ticks import FeedMode
from app.scheduler.jobs import build_scheduler, job_instruments, job_token

log = get_logger(__name__)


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
        log.info("worker_ready", watchlist=[r.ws for r in watch])
        await stop.wait()
        await md.stop()
        sched.shutdown(wait=False)
        log.info("worker_stopped")


if __name__ == "__main__":
    asyncio.run(run())
