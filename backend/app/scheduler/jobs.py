"""Phase 1 scheduled jobs (IST). More jobs arrive with later phases (§6.10)."""

from __future__ import annotations

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.core.clock import IST
from app.core.container import Container
from app.core.logging import get_logger
from app.instruments.repository import PostgresInstrumentRepository
from app.instruments.service import InstrumentsService

log = get_logger(__name__)


async def job_token(c: Container) -> None:
    try:
        await c.tokens.generate(force=False)
    except Exception as e:
        log.error("job_token_failed", error=str(e))


async def job_instruments(c: Container) -> None:
    try:
        svc = InstrumentsService(
            c.client, PostgresInstrumentRepository(c.sessions), c.settings.data_dir
        )
        await svc.refresh()
    except Exception as e:
        log.error("job_instruments_failed", error=str(e))


def build_scheduler(c: Container) -> AsyncIOScheduler:
    sched = AsyncIOScheduler(timezone=IST)
    common = {"misfire_grace_time": 600, "coalesce": True, "max_instances": 1}
    sched.add_job(
        job_token, CronTrigger(hour=7, minute=5, timezone=IST), args=[c], id="token", **common
    )
    sched.add_job(
        job_instruments,
        CronTrigger(hour=8, minute=0, timezone=IST),
        args=[c],
        id="instruments",
        **common,
    )
    return sched
