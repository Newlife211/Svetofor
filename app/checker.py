"""Проверка ИНН через @Sveto4rus_bot от имени пользовательского аккаунта (Pyrogram)."""
import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

from app import config
from app.parser import parse_response

logger = logging.getLogger("checker")


@dataclass
class CheckResult:
    inn: str
    raw_response: str | None
    color: str
    blacklisted: int | None
    company_name: str | None
    error: str | None = None


class UserClientNotConfigured(Exception):
    pass


class BotServiceMessage(Exception):
    """@Sveto4rus_bot ответил служебным сообщением (нет подписки, нужен канал и т.п.)."""
    pass


SERVICE_MARKERS = ("подписк", "подписан", "оплат", "лимит")


def _service_text(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in SERVICE_MARKERS) and "списк" not in low and "найден" not in low


def _is_result_text(text: str, inn: str) -> bool:
    low = text.lower()
    return inn in text or "списк" in low or "найден" in low


async def _wait_response(client, chat_id, sent_id: int, inn: str, timeout: int) -> str | None:
    """Ждём ответ бота: опрашиваем историю чата, учитываем правки сообщений."""
    deadline = time.monotonic() + timeout
    first_seen: float | None = None
    last_text = None
    while time.monotonic() < deadline:
        await asyncio.sleep(1.5)
        incoming = []
        async for msg in client.get_chat_history(chat_id, limit=10):
            if msg.id <= sent_id:
                break
            if msg.outgoing:
                continue
            body = msg.text or msg.caption or ""
            if body:
                incoming.append((msg.id, body))
        if not incoming:
            continue
        incoming.sort()
        service = [b for _, b in incoming if _service_text(b)]
        if service and not any(_is_result_text(b, inn) for _, b in incoming):
            raise BotServiceMessage(service[-1])
        result_parts = [b for _, b in incoming if _is_result_text(b, inn)]
        if result_parts:
            text = "\n\n".join(result_parts)
            if first_seen is None or text != last_text:
                first_seen = time.monotonic()
                last_text = text
            elif time.monotonic() - first_seen >= 2.5:
                return text
    return last_text


async def check_inns(
    inns: list[str],
    on_result: Callable[[CheckResult], Awaitable[None]] | None = None,
) -> list[CheckResult]:
    if not config.USER_CLIENT_CONFIGURED:
        raise UserClientNotConfigured(
            "Не настроен user-клиент: задайте TELEGRAM_API_ID, TELEGRAM_API_HASH и TELEGRAM_SESSION_STRING"
        )
    from pyrogram import Client  # ленивый импорт

    results: list[CheckResult] = []
    client = Client(
        name="svetofor_user",
        api_id=config.API_ID,
        api_hash=config.API_HASH,
        session_string=config.SESSION_STRING,
        in_memory=True,
        no_updates=True,
    )
    async with client:
        me = await client.get_me()
        if me.is_bot:
            raise UserClientNotConfigured(
                "TELEGRAM_SESSION_STRING выдана для бота @%s, а нужна сессия личного аккаунта с подпиской "
                "«Светофора». Сгенерируйте её заново командой python scripts/generate_session.py, "
                "указав номер телефона, а не токен бота." % (me.username or me.id)
            )
        logger.info("User-клиент подключён как id=%s", me.id)
        bot_chat = await client.get_chat(config.SVETOFOR_BOT)
        chat_id = bot_chat.id

        has_history = False
        async for _ in client.get_chat_history(chat_id, limit=1):
            has_history = True
        if not has_history:
            logger.info("Диалог с @%s пуст — отправляю /start", config.SVETOFOR_BOT)
            await client.send_message(chat_id, "/start")
            await asyncio.sleep(4)

        for idx, inn in enumerate(inns):
            try:
                logger.info("Отправляю ИНН %s в @%s", inn, config.SVETOFOR_BOT)
                sent = await client.send_message(chat_id, inn)
                text = await _wait_response(client, chat_id, sent.id, inn, config.RESPONSE_TIMEOUT)
                if not text:
                    logger.warning("Таймаут ответа по ИНН %s", inn)
                    res = CheckResult(inn, None, "timeout", None, None, error="timeout")
                else:
                    parsed = parse_response(text, inn)
                    res = CheckResult(inn, text, parsed["color"], parsed["blacklisted"], parsed["company_name"])
                    logger.info("ИНН %s: color=%s blacklisted=%s name=%s", inn, res.color, res.blacklisted, res.company_name)
            except BotServiceMessage as exc:
                logger.warning("ИНН %s: служебный ответ бота: %s", inn, exc)
                res = CheckResult(inn, str(exc), "error", None, None,
                                  error=f"@{config.SVETOFOR_BOT} не выполнил проверку: {str(exc)[:250]}")
            except Exception as exc:  # noqa: BLE001
                logger.exception("Ошибка проверки ИНН %s", inn)
                # FloodWait — ждём и продолжаем
                wait = getattr(exc, "value", None)
                if isinstance(wait, int) and 0 < wait <= 120:
                    await asyncio.sleep(wait)
                res = CheckResult(inn, None, "error", None, None, error=str(exc)[:300])
            results.append(res)
            if on_result:
                await on_result(res)
            if idx < len(inns) - 1:
                await asyncio.sleep(config.PAUSE_BETWEEN)
    return results
