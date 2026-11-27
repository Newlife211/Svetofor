"""Генерация TELEGRAM_SESSION_STRING для Pyrogram.

Запуск (на своём компьютере):
    pip install pyrogram==2.0.106 tgcrypto
    python generate_session.py

Понадобятся api_id и api_hash с https://my.telegram.org (раздел API development tools),
номер телефона и код подтверждения из Telegram.
"""
import asyncio

from pyrogram import Client


async def main() -> None:
    api_id = int(input("Введите api_id: ").strip())
    api_hash = input("Введите api_hash: ").strip()
    async with Client("session_gen", api_id=api_id, api_hash=api_hash, in_memory=True) as client:
        session = await client.export_session_string()
        me = await client.get_me()
        print(f"\nГотово! Аккаунт: {me.first_name} (id {me.id})")
        print("\nTELEGRAM_SESSION_STRING (никому не показывайте!):\n")
        print(session)


if __name__ == "__main__":
    asyncio.run(main())
