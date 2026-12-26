"""python-telegram-bot wiring: long polling for commands, and the Sender for alerts.

Only TELEGRAM_ALLOWED_CHAT_IDS get answers; anything else is ignored (logged once per chat).
The bot token appears in Telegram API URLs, so httpx request logging is kept at WARNING
and the token is registered for log masking.
"""

from __future__ import annotations

import logging

from telegram import LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import AIORateLimiter, Application, ContextTypes, MessageHandler, filters

from app.core.logging import get_logger, register_secret
from app.notify.telegram.commands import BotCommands

log = get_logger(__name__)

MAX_LEN = 4000  # Telegram's limit is 4096


def _clip(text: str) -> str:
    return text if len(text) <= MAX_LEN else text[: MAX_LEN - 1] + "…"


class TelegramBot:
    def __init__(self, token: str, chat_ids: list[int], commands: BotCommands) -> None:
        register_secret(token)
        for noisy in ("httpx", "httpcore", "telegram.ext"):  # URLs carry the token
            logging.getLogger(noisy).setLevel(logging.WARNING)
        self.chat_ids = chat_ids
        self.commands = commands
        self._strangers: set[int] = set()
        self.app = (
            Application.builder().token(token).rate_limiter(AIORateLimiter(max_retries=3)).build()
        )
        allowed = filters.Chat(chat_id=chat_ids)
        self.app.add_handler(MessageHandler(filters.COMMAND & allowed, self._on_command))
        self.app.add_handler(MessageHandler(~allowed, self._on_stranger))
        self._no_preview = LinkPreviewOptions(is_disabled=True)

    async def _on_command(self, update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        chat = update.effective_chat
        if msg is None or chat is None or not msg.text:
            return
        log.info("telegram.command", chat_id=chat.id, command=msg.text.split()[0])
        reply = await self.commands.handle(chat.id, msg.text)
        await msg.reply_text(
            _clip(reply), parse_mode=ParseMode.HTML, link_preview_options=self._no_preview
        )

    async def _on_stranger(self, update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
        chat = update.effective_chat
        if chat is not None and chat.id not in self._strangers:
            self._strangers.add(chat.id)
            log.warning("telegram.ignored_chat", chat_id=chat.id)

    async def send(self, text: str) -> None:
        errors: list[str] = []
        for cid in self.chat_ids:
            try:
                await self.app.bot.send_message(
                    cid,
                    _clip(text),
                    parse_mode=ParseMode.HTML,
                    link_preview_options=self._no_preview,
                )
            except Exception as e:
                errors.append(f"{cid}: {e}")
        if errors:
            raise RuntimeError("; ".join(errors))

    async def start(self) -> None:
        await self.app.initialize()
        await self.app.start()
        assert self.app.updater is not None
        await self.app.updater.start_polling(drop_pending_updates=True, allowed_updates=["message"])
        log.info("telegram.started", chats=len(self.chat_ids))

    async def stop(self) -> None:
        if self.app.updater is not None and self.app.updater.running:
            await self.app.updater.stop()
        if self.app.running:
            await self.app.stop()
        await self.app.shutdown()
