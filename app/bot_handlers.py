"""Команды Telegram-бота (aiogram 3)."""
import logging
import os
import re
from html import escape
from urllib.parse import urljoin

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo

from app import config, db, reporter, schedule, service
from app.parser import INN_RE, parse_inn_list

logger = logging.getLogger("bot")
router = Router()

ANON_ADMIN_BOT_ID = 1087968824  # GroupAnonymousBot

HELP_TEXT = (
    "🚦 <b>Бот мониторинга контрагентов</b>\n"
    f"Ежедневно проверяет компании через @{config.SVETOFOR_BOT} и присылает отчёт в группу.\n\n"
    "📱 /app — приложение управления: компании, расписание, отчёты в Excel\n\n"
    "<b>Команды (доступны всем участникам группы):</b>\n"
    "/add &lt;ИНН&gt; [Название] — добавить компанию. Можно прислать сразу список: "
    "каждая компания с новой строки\n"
    "/remove &lt;ИНН&gt; — убрать компанию из мониторинга (можно несколько)\n"
    "/check — сразу проверить все компании из списка "
    "(или просто напишите в группе слово <b>Проверка</b>)\n\n"
    "<b>Расписание:</b>\n"
    "/settime 09:00 — время автопроверки (МСК); можно несколько: <code>/settime 09:00 15:00</code>\n"
    "/setdays будни — дни: <code>ежедневно</code>, <code>будни</code>, <code>выходные</code> "
    "или список <code>пн ср пт</code> / <code>пн-пт</code>\n"
    "/pause — приостановить автопроверки, /resume — возобновить\n"
    "/schedule — текущее расписание\n\n"
    "<b>Просмотр:</b>\n"
    "/inn &lt;ИНН&gt; — разовая проверка любой компании, даже не из списка "
    "(или напишите <code>Проверить 7716947797</code>)\n"
    "/list — список компаний и текущие статусы\n"
    "/history &lt;ИНН&gt; — последние 10 проверок компании\n"
    "/status — состояние сервиса\n"
    "/chatid — показать ID текущего чата\n\n"
    "Пример списка:\n<code>/add\n7716947797 ООО Аксиома\n7734454730 ООО Руфен Строй</code>"
)


async def is_manager(message: Message, bot: Bot) -> bool:
    """Управлять ботом могут все участники рабочей группы (и ID из TELEGRAM_ADMIN_ID)."""
    # Любое сообщение внутри рабочей группы — от её участника
    if config.GROUP_ID is not None and message.chat.id == config.GROUP_ID:
        return True
    # Анонимный администратор, пишущий от имени группы
    if message.sender_chat and message.sender_chat.id == message.chat.id and message.chat.type in ("group", "supergroup"):
        return config.GROUP_ID is None or message.chat.id == config.GROUP_ID
    user = message.from_user
    if user is None:
        return False
    if user.id in config.ADMIN_IDS:
        return True
    group = config.GROUP_ID or (message.chat.id if message.chat.type in ("group", "supergroup") else None)
    if group is None:
        return False
    try:
        member = await bot.get_chat_member(group, user.id)
        return member.status in ("creator", "administrator", "member", "restricted")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось проверить права пользователя %s: %s", user.id, exc)
        return False


async def is_viewer(message: Message, bot: Bot) -> bool:
    if config.GROUP_ID is not None and message.chat.id == config.GROUP_ID:
        return True
    if config.GROUP_ID is None and message.chat.type in ("group", "supergroup"):
        return True
    return await is_manager(message, bot)


def who(message: Message) -> str:
    u = message.from_user
    if not u:
        return "anonymous"
    return f"{u.id} @{u.username}" if u.username else str(u.id)


DENY_MANAGE = "⛔ Эта команда доступна только участникам рабочей группы."
DENY_VIEW = "⛔ Нет доступа. Бот работает только в рабочей группе и для её участников."


@router.message(CommandStart())
@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(HELP_TEXT)


@router.message(Command("app", "menu"))
async def cmd_app(message: Message, bot: Bot):
    origin = os.environ.get("APP_ORIGIN")
    if not origin:
        return await message.answer("⚠️ Приложение не настроено: не задан APP_ORIGIN.")
    me = await bot.me()
    if message.chat.type == "private":
        if not await is_viewer(message, bot):
            return await message.answer(DENY_VIEW)
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="📱 Открыть приложение", web_app=WebAppInfo(url=urljoin(origin, "/app")))]])
        return await message.answer("Управление мониторингом: компании, расписание, отчёты.", reply_markup=kb)
    # В группах Telegram не разрешает web_app-кнопки — даём ссылку на Mini App бота
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="📱 Открыть приложение", url=f"https://t.me/{me.username}?startapp=app")]])
    await message.answer("Приложение откроется в Telegram. Если ссылка не сработала — откройте чат с ботом "
                         f"@{me.username} и нажмите кнопку «Приложение» слева от поля ввода.", reply_markup=kb)


@router.message(Command("chatid"))
async def cmd_chatid(message: Message):
    uid = message.from_user.id if message.from_user else "—"
    await message.answer(f"ID этого чата: <code>{message.chat.id}</code>\nВаш ID: <code>{uid}</code>")


@router.message(Command("add"))
async def cmd_add(message: Message, command: CommandObject, bot: Bot):
    if not await is_manager(message, bot):
        return await message.answer(DENY_MANAGE)
    entries = parse_inn_list(command.args or "")
    if not entries:
        return await message.answer(
            "Укажите ИНН (10 или 12 цифр).\nПример: <code>/add 7716947797 ООО Аксиома</code>\n"
            "Или списком — каждая компания с новой строки."
        )
    lines = []
    stats = {"added": 0, "reactivated": 0, "exists": 0}
    for inn, name in entries:
        status = await db.run(db.add_company, inn, name, who(message))
        stats[status] += 1
        icon = {"added": "➕", "reactivated": "♻️", "exists": "ℹ️"}[status]
        note = {"added": "добавлена", "reactivated": "возвращена в мониторинг", "exists": "уже в списке"}[status]
        lines.append(f"{icon} <code>{inn}</code> {escape(name or '')} — {note}")
    logger.info("/add от %s: %s", who(message), stats)
    total = len(await db.run(db.list_companies, True))
    text = "\n".join(lines) + f"\n\nВсего компаний в мониторинге: {total}"
    for chunk in _chunks(text):
        await message.answer(chunk)


@router.message(Command("remove"))
async def cmd_remove(message: Message, command: CommandObject, bot: Bot):
    if not await is_manager(message, bot):
        return await message.answer(DENY_MANAGE)
    inns = list(dict.fromkeys(INN_RE.findall(command.args or "")))
    if not inns:
        return await message.answer("Укажите ИНН: <code>/remove 7716947797</code>")
    lines = []
    for inn in inns:
        ok = await db.run(db.remove_company, inn)
        lines.append(f"➖ <code>{inn}</code> — удалена из мониторинга" if ok
                     else f"ℹ️ <code>{inn}</code> — не найдена в списке")
    logger.info("/remove от %s: %s", who(message), inns)
    await message.answer("\n".join(lines) + "\n\nИстория проверок сохранена.")


@router.message(Command("list"))
async def cmd_list(message: Message, bot: Bot):
    if not await is_viewer(message, bot):
        return await message.answer(DENY_VIEW)
    companies = await db.run(db.list_companies, True)
    if not companies:
        return await message.answer("📭 Список пуст. Добавьте компании командой /add")
    check_time = await service.get_check_time()
    blocks = [f"<b>📋 Компании в мониторинге: {len(companies)}</b>\n⏰ Автопроверка: {check_time} МСК"]
    for i, c in enumerate(companies, 1):
        last = c["last_check"]
        name = escape((last or {}).get("company_name") or c["name"] or "Без названия")
        if last:
            mark = "🛑 " if last["blacklisted"] == 1 else ""
            status = f"{mark}{reporter.color_label(last['color'])}, {reporter.to_msk(last['checked_at'])}"
        else:
            status = "ещё не проверялась"
        blocks.append(f"{i}. <b>{name}</b>\nИНН <code>{c['inn']}</code> — {status}")
    from app.telegram_bot import split_blocks
    for msg in split_blocks(blocks):
        await message.answer(msg)


@router.message(Command("history"))
async def cmd_history(message: Message, command: CommandObject, bot: Bot):
    if not await is_viewer(message, bot):
        return await message.answer(DENY_VIEW)
    m = INN_RE.search(command.args or "")
    if not m:
        return await message.answer("Укажите ИНН: <code>/history 7716947797</code>")
    inn = m.group(1)
    rows = await db.run(db.get_history, inn, 10)
    if not rows:
        return await message.answer(f"По ИНН <code>{inn}</code> проверок ещё не было.")
    company = await db.run(db.get_company, inn)
    name = next((r["company_name"] for r in rows if r["company_name"]), None) or (company or {}).get("name") or ""
    lines = [f"<b>🕘 История проверок</b>\n{escape(name)}\nИНН <code>{inn}</code>\n"]
    for r in rows:
        bl = {1: "🛑 в списках ЦБ", 0: "не в списках ЦБ"}.get(r["blacklisted"], "статус ЦБ неизвестен")
        lines.append(f"{reporter.to_msk(r['checked_at'])} — {reporter.color_label(r['color'])}, {bl}")
    await message.answer("\n".join(lines))


@router.message(Command("check", "checkall"))
async def cmd_check(message: Message, bot: Bot):
    await _full_check(message, bot)


async def _full_check(message: Message, bot: Bot):
    if not await is_manager(message, bot):
        return await message.answer(DENY_MANAGE)
    if await db.run(db.is_running):
        return await message.answer("⏳ Проверка уже выполняется, дождитесь отчёта.")
    logger.info("/check от %s", who(message))
    if config.GROUP_ID and message.chat.id != config.GROUP_ID:
        await message.answer("🚀 Проверка запущена, отчёт придёт в рабочую группу.")
    service.spawn(service.run_check("manual", requested_chat=message.chat.id))


@router.message(Command("settime"))
async def cmd_settime(message: Message, command: CommandObject, bot: Bot):
    if not await is_manager(message, bot):
        return await message.answer(DENY_MANAGE)
    times = schedule.parse_times(command.args or "")
    if not times:
        sch = await db.run(schedule.get_schedule)
        return await message.answer(
            f"<b>Текущее расписание</b>\n{schedule.schedule_text(sch)}\n\n"
            "Формат: <code>/settime 09:00</code> или несколько раз в день: <code>/settime 09:00 14:00 18:30</code>")
    if len(times) > 6:
        return await message.answer("Можно указать не больше 6 проверок в день.")
    await db.run(schedule.set_times, times)
    sch = await db.run(schedule.get_schedule)
    logger.info("/settime от %s: %s", who(message), times)
    count = len(await db.run(db.list_companies, True))
    warn = ""
    per_month = count * len(times) * len(sch["days"]) * 30 // 7
    if per_month > 500:
        warn = (f"\n\n⚠️ При {count} компаниях это ≈{per_month} запросов в месяц, "
                f"а подписка @{config.SVETOFOR_BOT} даёт 500.")
    await message.answer(f"✅ Расписание обновлено (точность ±5 минут)\n{schedule.schedule_text(sch)}{warn}")


@router.message(Command("setdays"))
async def cmd_setdays(message: Message, command: CommandObject, bot: Bot):
    if not await is_manager(message, bot):
        return await message.answer(DENY_MANAGE)
    days = schedule.parse_days(command.args or "")
    if not days:
        sch = await db.run(schedule.get_schedule)
        return await message.answer(
            f"<b>Текущее расписание</b>\n{schedule.schedule_text(sch)}\n\n"
            "Примеры:\n<code>/setdays ежедневно</code>\n<code>/setdays будни</code>\n"
            "<code>/setdays пн ср пт</code>\n<code>/setdays пн-пт</code>")
    await db.run(schedule.set_days, days)
    sch = await db.run(schedule.get_schedule)
    logger.info("/setdays от %s: %s", who(message), days)
    await message.answer(f"✅ Дни проверок обновлены\n{schedule.schedule_text(sch)}")


@router.message(Command("pause"))
async def cmd_pause(message: Message, bot: Bot):
    if not await is_manager(message, bot):
        return await message.answer(DENY_MANAGE)
    await db.run(schedule.set_enabled, False)
    logger.info("/pause от %s", who(message))
    await message.answer("⏸ Автоматические проверки приостановлены. Ручные (/check, /inn) работают.\n"
                         "Возобновить: /resume")


@router.message(Command("resume"))
async def cmd_resume(message: Message, bot: Bot):
    if not await is_manager(message, bot):
        return await message.answer(DENY_MANAGE)
    await db.run(schedule.set_enabled, True)
    sch = await db.run(schedule.get_schedule)
    logger.info("/resume от %s", who(message))
    await message.answer(f"▶️ Автоматические проверки возобновлены\n{schedule.schedule_text(sch)}")


@router.message(Command("schedule"))
async def cmd_schedule(message: Message, bot: Bot):
    if not await is_viewer(message, bot):
        return await message.answer(DENY_VIEW)
    sch = await db.run(schedule.get_schedule)
    await message.answer(f"<b>📆 Расписание автопроверок</b>\n{schedule.schedule_text(sch)}")


async def _single(message: Message, bot: Bot, text: str):
    if not await is_viewer(message, bot):
        return await message.answer(DENY_VIEW)
    m = INN_RE.search(text or "")
    if not m:
        return await message.answer("Укажите ИНН (10 или 12 цифр): <code>/inn 7716947797</code>")
    inn = m.group(1)
    logger.info("Разовая проверка %s от %s", inn, who(message))
    service.spawn(service.check_single(inn, message.chat.id))


@router.message(Command("inn", "checkinn", "one"))
async def cmd_inn(message: Message, command: CommandObject, bot: Bot):
    await _single(message, bot, command.args or "")


@router.message(Command("status"))
async def cmd_status(message: Message, bot: Bot):
    if not await is_viewer(message, bot):
        return await message.answer(DENY_VIEW)
    last_date = await db.run(db.get_setting, "last_auto_run_date", "")
    running = await db.run(db.is_running)
    count = len(await db.run(db.list_companies, True))
    await message.answer(
        "<b>⚙️ Состояние сервиса</b>\n"
        f"Компаний в мониторинге: {count}\n"
        f"{schedule.schedule_text(await db.run(schedule.get_schedule))}\n"
        f"Последняя автопроверка: {last_date or '—'}\n"
        f"Проверка сейчас идёт: {'да' if running else 'нет'}\n"
        f"Аккаунт для @{config.SVETOFOR_BOT}: {'настроен ✅' if config.USER_CLIENT_CONFIGURED else 'не настроен ⚠️'}\n"
        f"Рабочая группа: {'<code>%s</code>' % config.GROUP_ID if config.GROUP_ID else 'не задана ⚠️'}"
    )


@router.callback_query(F.data.startswith("det:"))
async def cb_details(cq: CallbackQuery):
    try:
        check = await db.run(db.get_check, int(cq.data.split(":", 1)[1]))
    except (ValueError, IndexError):
        check = None
    if not check:
        return await cq.answer("Данные проверки не найдены", show_alert=True)
    try:
        await cq.answer()
    except Exception as exc:  # noqa: BLE001 — устаревший callback не должен мешать показу подробностей
        logger.warning("callback answer: %s", exc)
    msgs = reporter.details_messages(check)
    for i, text in enumerate(msgs):
        if i == 0 and cq.message:
            await cq.message.reply(text)
        else:
            await cq.bot.send_message(cq.message.chat.id, text)


TRIGGER_RE = re.compile(
    r"^\s*(?:@\w+\s+)?(проверка|проверить|проверь|проверяй|проверить все|проверить всё|проверка всех|"
    r"проверить список|проверка списка)\s*(?:@\w+)?\s*[!.]*\s*(.*)$",
    re.IGNORECASE | re.DOTALL,
)


@router.message(F.text.regexp(TRIGGER_RE))
async def text_trigger(message: Message, bot: Bot):
    """Слово «Проверка» в группе — проверить весь список; «Проверить <ИНН>» — разовая проверка."""
    m = TRIGGER_RE.match(message.text or "")
    rest = (m.group(2) or "").strip() if m else ""
    if rest and INN_RE.search(rest):
        return await _single(message, bot, rest)
    if rest:
        return  # обычная фраза, не команда
    await _full_check(message, bot)


def _chunks(text: str, size: int = 4000) -> list[str]:
    out, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > size:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    return out
