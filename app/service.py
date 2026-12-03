"""Бизнес-логика: запуск проверки, сравнение с предыдущими результатами, отправка отчётов."""
import asyncio
import logging
from datetime import datetime

from app import config, db, reporter, schedule
from app.checker import CheckResult, UserClientNotConfigured, check_inns
from app.telegram_bot import send, send_blocks

logger = logging.getLogger("service")

_background: set[asyncio.Task] = set()


def spawn(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


def report_chat(fallback_chat: int | None) -> int | None:
    return config.GROUP_ID or fallback_chat


async def get_check_time() -> str:
    sch = await db.run(schedule.get_schedule)
    return ", ".join(sch["times"])


async def run_check(trigger: str = "manual", requested_chat: int | None = None,
                    started_by: str | None = None) -> dict:
    """Полный цикл: проверить все активные компании и отправить отчёт."""
    chat = report_chat(requested_chat)
    run_id: int | None = None
    run_status = "error"
    items: list[dict] = []
    if not await db.run(db.try_acquire_run_lock):
        logger.info("Проверка уже выполняется — пропуск (%s)", trigger)
        if requested_chat:
            await send(requested_chat, "⏳ Проверка уже выполняется, дождитесь отчёта.")
        return {"status": "already_running"}
    try:
        companies = await db.run(db.list_companies, True)
        if not companies:
            await send(chat, "📭 Список компаний для мониторинга пуст. Добавьте компании командой /add")
            return {"status": "empty"}

        if not config.USER_CLIENT_CONFIGURED:
            logger.warning("User-клиент не настроен — проверка невозможна")
            await send(chat, "⚠️ Проверка не выполнена: не настроен пользовательский аккаунт Telegram "
                             "(TELEGRAM_API_ID / TELEGRAM_API_HASH / TELEGRAM_SESSION_STRING).")
            return {"status": "user_client_not_configured"}

        by_inn = {c["inn"]: c for c in companies}
        prev_map = {}
        for c in companies:
            prev_map[c["inn"]] = await db.run(db.get_last_successful_check, c["inn"])

        run_id = (await db.run(db.create_run, trigger, len(companies), started_by))["id"]
        approx = max(1, round(len(companies) * (config.PAUSE_BETWEEN + 8) / 60))
        await send(chat, f"🔎 Начинаю проверку {len(companies)} компаний через @{config.SVETOFOR_BOT} "
                         f"(≈{approx} мин)…")

        async def on_result(res: CheckResult) -> None:
            saved = await db.run(db.save_check, res.inn, res.raw_response, res.color,
                                 res.blacklisted, res.company_name, trigger, run_id)
            if res.company_name:
                await db.run(db.update_company_name_if_empty, res.inn, res.company_name)
            prev = prev_map.get(res.inn)
            item = {
                **saved,
                "name": by_inn[res.inn]["name"],
                "error": res.error,
                "changes": reporter.compute_changes(saved, prev),
                "prev_color": prev["color"] if prev else None,
                "color_changed": bool(prev and res.color in db.SUCCESS_COLORS and prev["color"] != res.color),
                "blacklist_changed": bool(prev and res.blacklisted is not None
                                          and prev["blacklisted"] != res.blacklisted),
            }
            items.append(item)

        try:
            await check_inns([c["inn"] for c in companies], on_result=on_result)
        except UserClientNotConfigured as exc:
            await send(chat, f"⚠️ {exc}")
            return {"status": "user_client_not_configured"}
        except Exception as exc:  # noqa: BLE001
            logger.exception("Сбой user-клиента во время проверки")
            await send(chat, f"❗ Ошибка подключения к Telegram от имени пользователя: "
                             f"{reporter.escape(str(exc)[:300])}")
            if not items:
                return {"status": "error", "error": str(exc)}

        await send_report(chat, items, trigger)
        logger.info("Проверка завершена: %s компаний", len(items))
        run_status = "ok" if len(items) == len(companies) else "partial"
        return {
            "status": "ok",
            "run_id": run_id,
            "checked": len(items),
            "attention": sum(1 for i in items if reporter.needs_attention(i)),
        }
    finally:
        if run_id is not None:
            try:
                await db.run(db.finish_run, run_id, run_status,
                             sum(1 for i in items if reporter.needs_attention(i)),
                             sum(1 for i in items if i["blacklisted"] == 1))
            except Exception:  # noqa: BLE001
                logger.exception("Не удалось закрыть прогон %s", run_id)
        await db.run(db.release_run_lock)


REPORT_MODES = ("full", "changes", "summary")


def get_report_mode() -> str:
    """full — все компании; changes — только с изменениями/требующие внимания; summary — только сводка."""
    mode = db.get_setting("report_mode", "full")
    return mode if mode in REPORT_MODES else "full"


def _has_changes(item: dict) -> bool:
    return reporter.needs_attention(item) or any(
        c not in ("Нет изменений",) for c in item.get("changes", []))


async def send_report(chat: int | None, items: list[dict], trigger: str) -> None:
    mode = await db.run(get_report_mode)
    if mode == "full":
        shown = items
    elif mode == "changes":
        shown = [i for i in items if _has_changes(i)]
    else:
        shown = []
    blocks = [reporter.header(len(items), trigger)] + [reporter.company_block(i) for i in shown]
    if mode == "changes" and not shown:
        blocks.append("✅ Изменений по сравнению с прошлой проверкой нет.")
    await send_blocks(chat, blocks)
    for item in items:
        if item["blacklisted"] == 1:
            await send(chat, reporter.blacklist_alert(item))
    for item in items:
        if item["color_changed"]:
            await send(chat, reporter.color_change_alert(item, item["prev_color"]))
    await send(chat, reporter.summary(items))


async def tick() -> dict:
    """Вызывается планировщиком каждые 5 минут: запускает проверку, если наступил слот расписания."""
    now = datetime.now(config.MSK)
    sch = await db.run(schedule.get_schedule)
    slot = schedule.due_slot(sch, now)
    if not slot:
        return {"status": "waiting", "now_msk": now.strftime("%a %H:%M"), "times": sch["times"],
                "days": sch["days"], "enabled": sch["enabled"]}
    if not await db.run(db.claim_slot, slot):
        return {"status": "already_done", "slot": slot}
    await db.run(db.set_setting, "last_auto_run_date", slot)
    logger.info("Запуск плановой проверки (слот %s МСК)", slot)
    spawn(run_check("scheduled"))
    return {"status": "started", "slot": slot}


async def check_single(inn: str, chat: int | None) -> dict:
    """Разовая проверка одной компании (не обязательно из списка мониторинга). Отчёт — в chat."""
    if not config.USER_CLIENT_CONFIGURED:
        await send(chat, "⚠️ Не настроен пользовательский аккаунт Telegram — проверка невозможна.")
        return {"status": "user_client_not_configured"}
    if not await db.run(db.try_acquire_run_lock):
        await send(chat, "⏳ Сейчас идёт другая проверка. Повторите команду через пару минут.")
        return {"status": "already_running"}
    try:
        company = await db.run(db.get_company, inn)
        in_list = bool(company and company.get("active"))
        prev = await db.run(db.get_last_successful_check, inn)
        await send(chat, f"🔎 Проверяю ИНН <code>{inn}</code> через @{config.SVETOFOR_BOT}...")
        try:
            results = await check_inns([inn])
        except Exception as exc:  # noqa: BLE001
            logger.exception("Сбой разовой проверки %s", inn)
            await send(chat, f"❗ Ошибка проверки: {reporter.escape(str(exc)[:300])}")
            return {"status": "error"}
        res = results[0]
        saved = await db.run(db.save_check, res.inn, res.raw_response, res.color,
                             res.blacklisted, res.company_name, "single")
        item = {
            **saved,
            "name": (company or {}).get("name"),
            "error": res.error,
            "changes": reporter.compute_changes(saved, prev) if prev else ["Первая проверка этой компании"],
            "prev_color": prev["color"] if prev else None,
            "color_changed": bool(prev and res.color in db.SUCCESS_COLORS and prev["color"] != res.color),
        }
        markup = None
        if saved.get("raw_response"):
            from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
            markup = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="Подробнее о компании", callback_data=f"det:{saved['id']}")]])
        await send(chat, reporter.single_card(item, in_list), reply_markup=markup)
        return {"status": "ok", "color": res.color, "blacklisted": res.blacklisted}
    finally:
        await db.run(db.release_run_lock)


class CheckBusy(Exception):
    pass


async def check_in_background(inn: str, source: str = "app") -> None:
    """Разовая проверка без сообщений в чат (для Mini App: результат появится в истории)."""
    try:
        await check_for_api(inn, source, wait_seconds=600)
    except Exception:  # noqa: BLE001
        logger.exception("Фоновая проверка %s не удалась", inn)


async def check_for_api(inn: str, source: str, wait_seconds: int = 90) -> dict:
    """Синхронная проверка одной компании для внешнего API. Ждёт освобождения блокировки до wait_seconds."""
    if not config.USER_CLIENT_CONFIGURED:
        raise UserClientNotConfigured("Не настроен пользовательский аккаунт Telegram")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_seconds
    while not await db.run(db.try_acquire_run_lock):
        if loop.time() >= deadline:
            raise CheckBusy("Сейчас выполняется другая проверка, повторите позже")
        await asyncio.sleep(3)
    try:
        prev = await db.run(db.get_last_successful_check, inn)
        res = (await check_inns([inn]))[0]
        saved = await db.run(db.save_check, res.inn, res.raw_response, res.color,
                             res.blacklisted, res.company_name, source)
        logger.info("API-проверка %s (%s): %s", inn, source, res.color)
        return {"check": saved, "prev": prev, "error": res.error}
    finally:
        await db.run(db.release_run_lock)
