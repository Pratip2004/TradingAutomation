"""Trading runtime entrypoint (separate process). Phase 1: token + instruments jobs only."""

from __future__ import annotations

import asyncio
import signal

from app.config import get_settings
from app.core.container import build_container
from app.core.logging import configure_logging, get_logger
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
        log.info("worker_ready")
        await stop.wait()
        sched.shutdown(wait=False)
        log.info("worker_stopped")


if __name__ == "__main__":
    asyncio.run(run())
