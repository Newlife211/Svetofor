"""Экземпляр aiogram-бота и утилиты отправки сообщений."""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from app import config

if TYPE_CHECKING:
    from aiogram import Bot, Dispatcher

logger = logging.getLogger("telegram_bot")

MAX_LEN = 4000

_bot: Bot | None = None
_dp: Dispatcher | None = None


def get_bot() -> Bot | None:
    global _bot
    if _bot is None and config.BOT_CONFIGURED:
        from aiogram import Bot
        from aiogram.client.default import DefaultBotProperties
        from aiogram.enums import ParseMode
        _bot = Bot(config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML,
                                                                  link_preview_is_disabled=True))
    return _bot


def get_dispatcher() -> Dispatcher:
    global _dp
    if _dp is None:
        from aiogram import Dispatcher
        from app.bot_handlers import router
        _dp = Dispatcher()
        _dp.include_router(router)
    return _dp


async def close_bot() -> None:
    global _bot
    if _bot is not None:
        await _bot.session.close()
        _bot = None


def split_blocks(blocks: list[str], sep: str = "\n\n") -> list[str]:
    """Склеить блоки в сообщения не длиннее лимита Telegram."""
    messages: list[str] = []
    current = ""
    for block in blocks:
        if len(block) > MAX_LEN:
            block = block[:MAX_LEN - 20] + "…"
        candidate = f"{current}{sep}{block}" if current else block
        if len(candidate) > MAX_LEN:
            messages.append(current)
            current = block
        else:
            current = candidate
    if current:
        messages.append(current)
    return messages


async def send(chat_id: int | None, text: str, reply_markup=None) -> bool:
    bot = get_bot()
    if bot is None or chat_id is None:
        logger.warning("Сообщение не отправлено (бот или чат не настроены): %s", text[:120])
        return False
    for attempt in range(3):
        try:
            await bot.send_message(chat_id, text, reply_markup=reply_markup)
            return True
        except Exception as exc:  # noqa: BLE001
            retry = getattr(exc, "retry_after", None)
            logger.warning("Ошибка отправки в %s (попытка %s): %s", chat_id, attempt + 1, exc)
            await asyncio.sleep(retry or 2)
    logger.error("Не удалось отправить сообщение в %s", chat_id)
    return False


async def send_blocks(chat_id: int | None, blocks: list[str]) -> None:
    for msg in split_blocks(blocks):
        await send(chat_id, msg)
        await asyncio.sleep(0.4)
