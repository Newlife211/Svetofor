"""FastAPI-приложение: вебхук Telegram-бота, эндпоинты для планировщика и управления."""
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from urllib.parse import urljoin

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from app import config

config.setup_logging()

from app import db, reporter, service  # noqa: E402
from app.external_api import admin_router as api_keys_router, router as api_v1_router  # noqa: E402
from app.parser import INN_RE  # noqa: E402
from app.telegram_bot import close_bot, get_bot, get_dispatcher  # noqa: E402
from app.webapp import page_router as webapp_page_router, router as webapp_router  # noqa: E402

logger = logging.getLogger("main")

SCHEDULER_INTERVAL = int(os.environ.get("SCHEDULER_INTERVAL_SECONDS", "60"))


async def _scheduler_loop() -> None:
    """Встроенный планировщик: раз в минуту проверяет, не наступило ли время автопроверки.

    Внешний cron (POST /api/tick) можно оставить: слот занимается атомарно, двойного запуска не будет.
    Отключить: INTERNAL_SCHEDULER=0 (например, если платформа усыпляет сервис и нужен только внешний cron).
    """
    await asyncio.sleep(15)
    while True:
        try:
            res = await service.tick()
            if res.get("status") == "started":
                logger.info("Встроенный планировщик запустил проверку: %s", res.get("slot"))
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка встроенного планировщика")
        await asyncio.sleep(SCHEDULER_INTERVAL)


@asynccontextmanager
async def lifespan(_: FastAPI):
    if not config.BOT_CONFIGURED:
        logger.warning("TELEGRAM_BOT_TOKEN не задан — бот не будет работать")
    if not config.USER_CLIENT_CONFIGURED:
        logger.warning("TELEGRAM_SESSION_STRING / API_ID / API_HASH не заданы — user-клиент не будет запускаться")
    if config.GROUP_ID is None:
        logger.warning("TELEGRAM_GROUP_ID не задан — отчёты будут отправляться в чат, где вызвана команда")
    if not config.CRON_API_KEY:
        logger.warning("CRON_API_KEY не задан — служебные эндпоинты недоступны")
    scheduler = None
    if config.DATABASE_URL:
        try:
            await db.run(db.close_stale_runs)
        except Exception:  # noqa: BLE001
            logger.warning("Не удалось закрыть зависшие прогоны (миграции ещё не применены?)")
        if os.environ.get("INTERNAL_SCHEDULER", "1") != "0":
            scheduler = asyncio.create_task(_scheduler_loop())
            logger.info("Встроенный планировщик включён (каждые %s с)", SCHEDULER_INTERVAL)
    logger.info("Сервис мониторинга запущен")
    yield
    if scheduler:
        scheduler.cancel()
    await close_bot()


app = FastAPI(
    title="Светофор Монитор — API мониторинга контрагентов",
    description="Telegram-бот ежедневной проверки контрагентов через @Sveto4rus_bot. "
                "Служебные эндпоинты требуют заголовок X-API-Key.",
    docs_url="/docs",
    lifespan=lifespan,
)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=False,
                   allow_methods=["*"], allow_headers=["*"])

app.include_router(api_v1_router)
app.include_router(api_keys_router)
app.include_router(webapp_router)
app.include_router(webapp_page_router)

_STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")


def require_api_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    if not config.CRON_API_KEY or x_api_key != config.CRON_API_KEY:
        raise HTTPException(status_code=401, detail="Неверный или отсутствующий X-API-Key")


@app.get("/", summary="Корень", description="Браузер (в т.ч. Telegram Mini App) перенаправляется на /app; программные клиенты получают JSON-статус.")
def root(request: Request):
    if "text/html" in request.headers.get("accept", ""):
        query = request.url.query
        return RedirectResponse(url="/app" + ("?" + query if query else ""), status_code=307)
    return {"status": "ok", "service": "svetofor_monitor"}


@app.get("/health", summary="Проверка работоспособности")
def health():
    return {"status": "healthy"}


@app.get("/version.json", summary="Версия сборки (контракт деплоя)")
def version():
    path = os.path.join(_STATIC_DIR, "version.json")
    if os.path.exists(path):
        return FileResponse(path, media_type="application/json", headers={"Access-Control-Allow-Origin": "*"})
    return JSONResponse({}, status_code=404, headers={"Access-Control-Allow-Origin": "*"})


@app.get("/api/status", summary="Состояние конфигурации (без секретов)")
async def status():
    data = {
        "bot_configured": config.BOT_CONFIGURED,
        "user_client_configured": config.USER_CLIENT_CONFIGURED,
        "group_configured": config.GROUP_ID is not None,
        "svetofor_bot": config.SVETOFOR_BOT,
    }
    try:
        data["check_time"] = await service.get_check_time()
        data["running"] = await db.run(db.is_running)
        data["db"] = "ok"
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка БД в /api/status")
        data["db"] = f"error: {exc.__class__.__name__}"
    return data


# ---------- Telegram webhook ----------

@app.post("/telegram/webhook", summary="Вебхук для обновлений Telegram", include_in_schema=True)
async def telegram_webhook(request: Request,
                           x_telegram_bot_api_secret_token: str | None = Header(default=None)):
    bot = get_bot()
    if bot is None:
        raise HTTPException(status_code=503, detail="Бот не настроен")
    if x_telegram_bot_api_secret_token != config.WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="Неверный секрет вебхука")
    from aiogram.types import Update
    payload = await request.json()
    try:
        update = Update.model_validate(payload, context={"bot": bot})
        await get_dispatcher().feed_update(bot, update)
    except Exception:  # noqa: BLE001
        logger.exception("Ошибка обработки обновления Telegram")
    return {"ok": True}


@app.post("/api/telegram/setup-webhook", summary="Зарегистрировать вебхук и список команд бота",
          dependencies=[Depends(require_api_key)])
async def setup_webhook():
    bot = get_bot()
    if bot is None:
        raise HTTPException(status_code=503, detail="Бот не настроен (TELEGRAM_BOT_TOKEN)")
    origin = os.environ.get("APP_ORIGIN")
    if not origin:
        raise HTTPException(status_code=500, detail="APP_ORIGIN не задан")
    from aiogram.types import BotCommand, MenuButtonWebApp, WebAppInfo
    url = urljoin(origin, "/telegram/webhook")
    await bot.set_webhook(url, secret_token=config.WEBHOOK_SECRET, allowed_updates=["message", "callback_query"],
                          drop_pending_updates=True)
    app_url = urljoin(origin, "/app")
    await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Приложение", web_app=WebAppInfo(url=app_url)))
    await bot.set_my_commands([
        BotCommand(command="app", description="Открыть приложение управления"),
        BotCommand(command="list", description="Список компаний и статусы"),
        BotCommand(command="add", description="Добавить компанию: /add ИНН Название"),
        BotCommand(command="remove", description="Убрать компанию: /remove ИНН"),
        BotCommand(command="check", description="Сразу проверить весь список"),
        BotCommand(command="inn", description="Разовая проверка: /inn ИНН"),
        BotCommand(command="history", description="История: /history ИНН"),
        BotCommand(command="schedule", description="Текущее расписание"),
        BotCommand(command="settime", description="Время: /settime 09:00 15:00"),
        BotCommand(command="setdays", description="Дни: /setdays будни | пн ср пт"),
        BotCommand(command="pause", description="Приостановить автопроверки"),
        BotCommand(command="resume", description="Возобновить автопроверки"),
        BotCommand(command="status", description="Состояние сервиса"),
        BotCommand(command="help", description="Помощь"),
    ])
    info = await bot.get_webhook_info()
    logger.info("Вебхук зарегистрирован: %s", url)
    return {"ok": True, "url": info.url, "app_url": app_url, "pending_update_count": info.pending_update_count}


# ---------- Планировщик ----------

@app.post("/api/tick", summary="Тик планировщика (вызывается каждые 5 минут)",
          description="Запускает проверку списка, если наступил слот расписания (время/дни задаются командами /settime и /setdays в группе) и он ещё не выполнялся.",
          dependencies=[Depends(require_api_key)])
async def tick():
    return await service.tick()


@app.post("/api/run-check", summary="Запустить проверку немедленно",
          dependencies=[Depends(require_api_key)])
async def run_check_now():
    if await db.run(db.is_running):
        return {"status": "already_running"}
    service.spawn(service.run_check("manual"))
    return {"status": "started"}


# ---------- Управление компаниями ----------

class CompanyIn(BaseModel):
    inn: str = Field(..., description="ИНН (10 или 12 цифр)")
    name: str | None = Field(None, description="Название компании")


def _validate_inn(inn: str) -> str:
    inn = inn.strip()
    if not INN_RE.fullmatch(inn):
        raise HTTPException(status_code=422, detail="ИНН должен содержать 10 или 12 цифр")
    return inn


def _serialize(c: dict) -> dict:
    out = dict(c)
    for k in ("added_at",):
        if out.get(k):
            out[k] = out[k].isoformat()
    if out.get("last_check"):
        lc = dict(out["last_check"])
        lc["checked_at"] = lc["checked_at"].isoformat() if lc.get("checked_at") else None
        out["last_check"] = lc
    return out


@app.get("/api/companies", summary="Список компаний в мониторинге", dependencies=[Depends(require_api_key)])
async def companies_list():
    return [_serialize(c) for c in await db.run(db.list_companies, True)]


@app.post("/api/companies", summary="Добавить компанию", dependencies=[Depends(require_api_key)])
async def companies_add(body: CompanyIn):
    inn = _validate_inn(body.inn)
    return {"inn": inn, "result": await db.run(db.add_company, inn, body.name, "api")}


@app.delete("/api/companies/{inn}", summary="Убрать компанию из мониторинга",
            dependencies=[Depends(require_api_key)])
async def companies_remove(inn: str):
    inn = _validate_inn(inn)
    if not await db.run(db.remove_company, inn):
        raise HTTPException(status_code=404, detail="Компания не найдена")
    return {"inn": inn, "result": "removed"}


@app.get("/api/companies/{inn}/history", summary="История проверок компании (последние 10)",
         dependencies=[Depends(require_api_key)])
async def companies_history(inn: str):
    inn = _validate_inn(inn)
    rows = await db.run(db.get_history, inn, 10)
    return [{**r, "checked_at": r["checked_at"].isoformat(), "color_label": reporter.color_label(r["color"])}
            for r in rows]
