"""Публичное API v1 для внешних сервисов: проверка контрагента через @Sveto4rus_bot."""
import logging
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

from app import config, db, reporter, service
from app.checker import UserClientNotConfigured
from app.parser import INN_RE, extract_details

logger = logging.getLogger("external_api")
router = APIRouter(prefix="/api/v1", tags=["Внешнее API v1"])
admin_router = APIRouter(prefix="/api/v1/keys", tags=["Управление API-ключами"])

MONTHLY_QUOTA = 500


def _extract_key(x_api_key: str | None, authorization: str | None) -> str | None:
    if x_api_key:
        return x_api_key.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


async def client_key(x_api_key: str | None = Header(default=None, alias="X-API-Key"),
                     authorization: str | None = Header(default=None)) -> dict:
    raw = _extract_key(x_api_key, authorization)
    if not raw:
        raise HTTPException(401, "Передайте ключ в заголовке X-API-Key или Authorization: Bearer <ключ>")
    if config.CRON_API_KEY and raw == config.CRON_API_KEY:
        return {"id": 0, "name": "master", "daily_limit": 0}
    key = await db.run(db.verify_api_key, raw)
    if not key:
        raise HTTPException(401, "Неверный или отозванный API-ключ")
    return key


def master_key(x_api_key: str | None = Header(default=None, alias="X-API-Key"),
               authorization: str | None = Header(default=None)) -> None:
    raw = _extract_key(x_api_key, authorization)
    if not config.CRON_API_KEY or raw != config.CRON_API_KEY:
        raise HTTPException(401, "Требуется мастер-ключ администратора")


def _validate_inn(inn: str) -> str:
    inn = (inn or "").strip()
    if not INN_RE.fullmatch(inn):
        raise HTTPException(422, "ИНН должен содержать 10 или 12 цифр")
    return inn


def _iso(dt: datetime | None) -> str | None:
    if not dt:
        return None
    return dt.replace(tzinfo=timezone.utc).isoformat()


# ---------- схемы ----------

class Refusal(BaseModel):
    code: str = Field(..., description="Код отказа (115-ФЗ / 550-П)")
    date: str | None = Field(None, description="Дата отказа")
    added: str | None = Field(None, description="Дата добавления в базу")
    reason_code: str | None = None
    organization: str | None = None


class CheckResult(BaseModel):
    inn: str
    company_name: str | None = Field(None, description="Актуальное название компании")
    status: Literal["ok", "timeout", "error"] = Field(..., description="Результат запроса к @Sveto4rus_bot")
    color: str = Field(..., description="Светофор ЗСК: green / yellow / red / unknown (timeout/error при сбое)")
    color_label: str = Field(..., description="Цвет по-русски")
    risk_level: str | None = Field(None, description="Строка «Уровень риска» из ЗСК")
    main_risk: str | None = Field(None, description="Строка «Главный риск», если есть")
    blacklisted: bool | None = Field(None, description="Найдена в чёрных списках ЦБ (115/550/764-П); null — не определено")
    refusals_count: int = Field(0, description="Количество отказов по 115/550")
    refusals: list[Refusal] = []
    affiliates_warning: str | None = Field(None, description="Предупреждение о рисках аффилированных компаний")
    in_monitoring: bool = Field(..., description="Компания в списке ежедневного мониторинга")
    changed: bool | None = Field(None, description="Изменились ли цвет/статус ЦБ по сравнению с прошлой проверкой")
    changes: list[str] = []
    previous_color: str | None = None
    checked_at: str | None = Field(None, description="Время проверки (UTC, ISO 8601)")
    from_cache: bool = Field(False, description="True — результат взят из базы без нового запроса")
    check_id: int | None = None
    raw_response: str | None = Field(None, description="Полный текст ответа @Sveto4rus_bot")
    error: str | None = None


class CheckRequest(BaseModel):
    inn: str = Field(..., description="ИНН (10 или 12 цифр)", examples=["9707039383"])
    max_age_minutes: int = Field(
        0, ge=0, le=60 * 24 * 30,
        description="Если есть проверка не старше N минут — вернуть её без нового запроса (экономит лимит). 0 — всегда проверять заново.")
    include_raw: bool = Field(True, description="Включить полный текст ответа бота")


async def _build(check: dict, prev: dict | None, from_cache: bool, include_raw: bool,
                 error: str | None = None) -> CheckResult:
    company = await db.run(db.get_company, check["inn"])
    color = check["color"]
    status = "ok" if color in db.SUCCESS_COLORS else ("timeout" if color == "timeout" else "error")
    det = extract_details(check.get("raw_response") or "")
    changes, changed = [], None
    if prev and status == "ok" and prev["id"] != check["id"]:
        changes = [c for c in reporter.compute_changes(check, prev) if c != "Нет изменений"]
        changed = prev["color"] != color or prev["blacklisted"] != check["blacklisted"]
    bl = check["blacklisted"]
    return CheckResult(
        inn=check["inn"], company_name=check.get("company_name") or (company or {}).get("name"),
        status=status, color=color, color_label=reporter.COLOR_META.get(color, reporter.COLOR_META["unknown"])[1],
        risk_level=det["risk_level"], main_risk=det["main_risk"],
        blacklisted=None if bl is None else bool(bl),
        refusals_count=det["refusals_count"], refusals=det["refusals"],
        affiliates_warning=det["affiliates_warning"],
        in_monitoring=bool(company and company.get("active")),
        changed=changed, changes=changes, previous_color=prev["color"] if prev and prev["id"] != check["id"] else None,
        checked_at=_iso(check.get("checked_at")), from_cache=from_cache, check_id=check["id"],
        raw_response=check.get("raw_response") if include_raw else None, error=error,
    )


def _today_start_utc() -> datetime:
    now = datetime.now(config.MSK)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc).replace(tzinfo=None)


def _month_start_utc() -> datetime:
    now = datetime.now(config.MSK)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc).replace(tzinfo=None)


# ---------- эндпоинты ----------

@router.post("/check", response_model=CheckResult, summary="Проверить компанию по ИНН",
             description="Отправляет ИНН в @Sveto4rus_bot и возвращает разобранный результат. "
                         "Запрос синхронный: обычно 5–30 секунд (если идёт плановая проверка — до 2 минут). "
                         "Каждый новый запрос расходует 1 запрос подписки (500/мес). "
                         "Используйте max_age_minutes, чтобы получать свежий результат из базы бесплатно.",
             responses={401: {"description": "Нет/неверный ключ"}, 422: {"description": "Неверный ИНН"},
                        429: {"description": "Превышен дневной лимит ключа"},
                        503: {"description": "Сервис занят или аккаунт не настроен"}})
async def api_check(body: CheckRequest, key: dict = Depends(client_key)):
    inn = _validate_inn(body.inn)
    if body.max_age_minutes:
        last = await db.run(db.get_last_successful_check, inn)
        if last and last["checked_at"] >= datetime.utcnow() - timedelta(minutes=body.max_age_minutes):
            prev = await db.run(_prev_before, inn, last["id"])
            return await _build(last, prev, True, body.include_raw)
    source = f"api:{key['id']}"
    if key.get("daily_limit"):
        used = await db.run(db.count_checks_since, _today_start_utc(), source)
        if used >= key["daily_limit"]:
            raise HTTPException(429, f"Дневной лимит ключа исчерпан ({key['daily_limit']} проверок в сутки, МСК)")
    logger.info("API /check %s от ключа %s (%s)", inn, key["id"], key["name"])
    try:
        out = await service.check_for_api(inn, source)
    except service.CheckBusy as exc:
        raise HTTPException(503, str(exc), headers={"Retry-After": "60"})
    except UserClientNotConfigured as exc:
        raise HTTPException(503, str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.exception("API-проверка %s упала", inn)
        raise HTTPException(502, f"Ошибка связи с @{config.SVETOFOR_BOT}: {str(exc)[:200]}")
    return await _build(out["check"], out["prev"], False, body.include_raw, out["error"])


def _prev_before(inn: str, check_id: int) -> dict | None:
    rows = db.get_history(inn, 20)
    return next((r for r in rows if r["id"] < check_id and r["color"] in db.SUCCESS_COLORS), None)


@router.get("/result/{inn}", response_model=CheckResult, summary="Последний сохранённый результат (бесплатно)",
            description="Возвращает последнюю успешную проверку из базы, без запроса к @Sveto4rus_bot.")
async def api_result(inn: str, include_raw: bool = Query(True), key: dict = Depends(client_key)):
    inn = _validate_inn(inn)
    last = await db.run(db.get_last_successful_check, inn)
    if not last:
        raise HTTPException(404, "По этому ИНН проверок ещё не было")
    prev = await db.run(_prev_before, inn, last["id"])
    return await _build(last, prev, True, include_raw)


@router.get("/history/{inn}", summary="История проверок компании")
async def api_history(inn: str, limit: int = Query(10, ge=1, le=100), key: dict = Depends(client_key)):
    inn = _validate_inn(inn)
    rows = await db.run(db.get_history, inn, limit)
    return [{"check_id": r["id"], "checked_at": _iso(r["checked_at"]), "color": r["color"],
             "color_label": reporter.COLOR_META.get(r["color"], reporter.COLOR_META["unknown"])[1],
             "blacklisted": None if r["blacklisted"] is None else bool(r["blacklisted"]),
             "company_name": r["company_name"]} for r in rows]


@router.get("/usage", summary="Расход запросов: подписка и лимит ключа")
async def api_usage(key: dict = Depends(client_key)):
    month = await db.run(db.count_checks_since, _month_start_utc())
    out = {"subscription_month_used": month, "subscription_month_quota": MONTHLY_QUOTA,
           "subscription_month_left": max(0, MONTHLY_QUOTA - month), "key_name": key["name"]}
    if key["id"]:
        out["key_today_used"] = await db.run(db.count_checks_since, _today_start_utc(), f"api:{key['id']}")
        out["key_daily_limit"] = key["daily_limit"]
    return out


# ---------- управление ключами (мастер-ключ) ----------

class KeyCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200, description="Название внешнего сервиса", examples=["CRM"])
    daily_limit: int = Field(50, ge=0, le=500, description="Макс. новых проверок в сутки (0 — без лимита)")


def _key_out(k: dict) -> dict:
    return {**k, "created_at": _iso(k["created_at"]), "last_used_at": _iso(k["last_used_at"])}


@admin_router.post("", summary="Создать API-ключ для внешнего сервиса", dependencies=[Depends(master_key)],
                   description="Ключ показывается только один раз — сохраните его.")
async def keys_create(body: KeyCreate):
    info, raw = await db.run(db.create_api_key, body.name, body.daily_limit)
    logger.info("Создан API-ключ id=%s (%s)", info["id"], body.name)
    return {**_key_out(info), "api_key": raw}


@admin_router.get("", summary="Список API-ключей", dependencies=[Depends(master_key)])
async def keys_list():
    return [_key_out(k) for k in await db.run(db.list_api_keys)]


@admin_router.delete("/{key_id}", summary="Отозвать API-ключ", dependencies=[Depends(master_key)])
async def keys_revoke(key_id: int):
    if not await db.run(db.revoke_api_key, key_id):
        raise HTTPException(404, "Ключ не найден или уже отозван")
    logger.info("Отозван API-ключ id=%s", key_id)
    return {"id": key_id, "result": "revoked"}
