"""Генерация TELEGRAM_SESSION_STRING (сессия ЛИЧНОГО аккаунта Telegram для запросов к «Светофору»).

На сервере (Docker):
    cd /docker/svetofor && docker compose exec -w /srv/app app python scripts/generate_session.py
На своём компьютере:
    pip install pyrogram==2.0.106 tgcrypto
    python scripts/generate_session.py

Понадобятся api_id и api_hash с https://my.telegram.org (раздел API development tools),
номер телефона аккаунта с подпиской «Светофора» и код подтверждения из Telegram.
Токен бота здесь не подходит: боты не могут переписываться с другими ботами.
"""
import asyncio
import getpass
import re
import sys

from pyrogram import Client
from pyrogram.errors import RPCError, SessionPasswordNeeded


def ask(prompt: str) -> str:
    value = input(prompt).strip()
    if not value:
        sys.exit("Пустой ответ — запустите скрипт заново.")
    return value


def explain(exc: Exception) -> str:
    """Полное описание ошибки Telegram (у некоторых ошибок Pyrogram текст пустой)."""
    parts = [type(exc).__name__]
    for attr in ("ID", "CODE", "value"):
        val = getattr(exc, attr, None)
        if val not in (None, ""):
            parts.append(f"{attr}={val}")
    text = str(exc).strip()
    if text:
        parts.append(text)
    return " | ".join(parts)


HINTS = {
    "PHONE_NUMBER_INVALID": "номер указан неверно: нужен международный формат, например +37061234567",
    "PHONE_NUMBER_BANNED": "этот номер заблокирован в Telegram",
    "PHONE_NUMBER_FLOOD": "слишком много попыток входа — подождите несколько часов",
    "FLOOD_WAIT": "слишком много попыток — подождите указанное число секунд",
    "API_ID_INVALID": "неверная пара api_id / api_hash — скопируйте их заново с my.telegram.org",
    "API_ID_PUBLISHED_FLOOD": "api_id заблокирован — создайте новое приложение на my.telegram.org",
    "PHONE_CODE_INVALID": "неверный код",
    "PHONE_CODE_EXPIRED": "код устарел — запустите скрипт заново",
    "PASSWORD_HASH_INVALID": "неверный облачный пароль",
}


def hint(exc: Exception) -> str:
    key = str(getattr(exc, "ID", "") or type(exc).__name__).upper()
    for k, v in HINTS.items():
        if k in key or k.replace("_", "") in key.replace("_", ""):
            return "\nПодсказка: " + v
    return ""


async def main() -> None:
    api_id_raw = ask("Введите api_id (число): ")
    if not api_id_raw.isdigit():
        sys.exit("api_id — это число с my.telegram.org.")
    api_hash = ask("Введите api_hash: ")
    phone = re.sub(r"[\s\-()]", "", ask("Номер телефона аккаунта с подпиской «Светофора» (например +37061234567): "))
    if ":" in phone:
        sys.exit("Это токен бота. Нужен номер телефона личного аккаунта — боты не могут писать в «Светофор».")
    if not re.fullmatch(r"\+?\d{7,15}", phone):
        sys.exit("Номер должен состоять из цифр, в международном формате, например +37061234567.")
    if not phone.startswith("+"):
        phone = "+" + phone

    client = Client("session_gen", api_id=int(api_id_raw), api_hash=api_hash, in_memory=True, no_updates=True)
    await client.connect()
    try:
        try:
            sent = await client.send_code(phone)
        except RPCError as e:
            sys.exit(f"\nTelegram не отправил код: {explain(e)}{hint(e)}")
        except Exception as e:  # noqa: BLE001 — например, новый тип отправки кода, неизвестный этой версии
            sys.exit(f"\nНе удалось запросить код: {explain(e)}")
        where = getattr(sent.type, "name", str(sent.type))
        print(f"\nКод отправлен ({where}). Обычно он приходит в приложение Telegram на этом аккаунте.")

        code = re.sub(r"\D", "", ask("Введите код: "))
        try:
            await client.sign_in(phone, sent.phone_code_hash, code)
        except SessionPasswordNeeded:
            password = getpass.getpass("Включена двухэтапная проверка. Облачный пароль (не отображается): ")
            try:
                await client.check_password(password)
            except RPCError as e:
                sys.exit(f"\nПароль не принят: {explain(e)}{hint(e)}")
        except RPCError as e:
            sys.exit(f"\nВход не выполнен: {explain(e)}{hint(e)}")

        me = await client.get_me()
        if me.is_bot:
            sys.exit("Получилась сессия бота — она не подойдёт. Нужен личный аккаунт.")
        session = await client.export_session_string()
        name = " ".join(filter(None, [me.first_name, me.last_name]))
        print(f"\nГотово! Аккаунт: {name} (@{me.username or '—'}, id {me.id})")
        print("\nTELEGRAM_SESSION_STRING (никому не показывайте!):\n")
        print(session)
        print()
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nОтменено.")
