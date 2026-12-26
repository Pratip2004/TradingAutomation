"""Notifier process: outbox → alerts table → Telegram, plus the Telegram command bot.

Separate from the worker so Telegram problems can't touch trading; it commands the worker over
the same Redis channel as the UI. Without TELEGRAM_BOT_TOKEN / chat ids it still stores alerts.
"""

from __future__ import annotations

import asyncio
import signal

from redis.asyncio import Redis

from app.api.deps import ApiState
from app.config import get_settings
from app.core.clock import SystemClock
from app.core.container import build_container
from app.core.logging import configure_logging, get_logger
from app.notify.format import Formatter
from app.notify.outbox import NOTIFIER_HEARTBEAT_KEY
from app.notify.service import Notifier
from app.notify.store import AlertStore
from app.notify.telegram.bot import TelegramBot
from app.notify.telegram.commands import BotCommands

log = get_logger(__name__)


async def deployment_names(st: ApiState) -> dict[str, str]:
    names = {s.id: s.name for s in await st.strategies.list_strategies()}
    return {d.id: names.get(d.strategy_id, "") for d in await st.strategies.deployments()}


async def heartbeat(redis: Redis, telegram: bool) -> None:
    while True:
        try:
            await redis.set(NOTIFIER_HEARTBEAT_KEY, "telegram" if telegram else "store-only", ex=15)
        except Exception as e:
            log.warning("notifier.heartbeat_failed", error=str(e))
        await asyncio.sleep(5)


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    async with build_container(settings) as c:
        st = ApiState.build(
            settings=settings,
            clock=SystemClock(),
            sessions=c.sessions,
            redis=c.redis,
            client=None,  # the notifier never calls the broker
            tokens=c.tokens,  # status only
        )
        token = settings.telegram_bot_token.get_secret_value()
        chats = settings.telegram_chat_ids
        bot: TelegramBot | None = None
        if token and chats:
            bot = TelegramBot(token, chats, BotCommands(st))
            await bot.start()
        else:
            log.warning("notifier.telegram_disabled", reason="TELEGRAM_BOT_TOKEN or chat ids empty")
        notifier = Notifier(
            redis=c.redis,
            store=AlertStore(c.sessions),
            settings=settings,
            sender=bot,
            formatter=Formatter(await deployment_names(st)),
        )
        task = asyncio.create_task(notifier.run(), name="notifier")
        beat = asyncio.create_task(heartbeat(c.redis, bot is not None), name="notifier-heartbeat")
        log.info("notifier_ready", telegram=bot is not None)
        await stop.wait()
        task.cancel()
        beat.cancel()
        if bot is not None:
            await bot.stop()
        log.info("notifier_stopped")


if __name__ == "__main__":
    asyncio.run(run())
