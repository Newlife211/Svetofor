"""API для Telegram Mini App (/api/app/*) и выдача самого приложения (/app).

Авторизация: заголовок `Authorization: tma <initData>` — строка Telegram.WebApp.initData,
подпись проверяется токеном бота. Для отладки можно передать мастер-ключ в X-API-Key.
Права: участники рабочей группы (и ID из TELEGRAM_ADMIN_ID) управляют компаниями и расписанием,
API-ключи — только администраторы группы и TELEGRAM_ADMIN_ID.
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, quote

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field

from app import config, db, export, reporter, schedule, service, share
from app.parser import INN_RE, extract_details, parse_inn_list

logger = logging.getLogger("webapp")

router = APIRouter(prefix="/api/app", tags=["Telegram Mini App"])
page_router = APIRouter(include_in_schema=False)

_STATIC_APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "app")
INIT_DATA_MAX_AGE = 24 * 3600
ROLE_CACHE_TTL = 300
MAX_TIMES = 6

# ---------- авторизация ----------


def validate_init_data(init_data: str, bot_token: str, max_age: int = INIT_DATA_MAX_AGE,
                       now: float | None = None) -> dict | None:
    """Проверить подпись initData (https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app)."""
    if not init_data or not bot_token:
        return None
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received = pairs.pop("hash", None)
    if not received:
        return None
    check_string = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, received):
        return None
    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        return None
    if max_age and (now or time.time()) - auth_date > max_age:
        return None
    try:
        user = json.loads(pairs.get("user") or "{}")
    except ValueError:
        return None
    return user if user.get("id") else None


_role_cache: dict[int, tuple[str | None, float]] = {}


async def resolve_role(user_id: int) -> str | None:
    """admin / member / None (нет доступа)."""
    if user_id in config.ADMIN_IDS:
        return "admin"
    cached = _role_cache.get(user_id)
    if cached and time.monotonic() - cached[1] < ROLE_CACHE_TTL:
        return cached[0]
    role = None
    if config.GROUP_ID is not None:
        from app.telegram_bot import get_bot
        bot = get_bot()
        if bot is not None:
            try:
                member = await bot.get_chat_member(config.GROUP_ID, user_id)
                if member.status in ("creator", "administrator"):
                    role = "admin"
                elif member.status in ("member", "restricted"):
                    role = "member"
            except Exception as exc:  # noqa: BLE001
                logger.warning("Не удалось проверить участника %s: %s", user_id, exc)
                return None  # не кешируем сбой
    _role_cache[user_id] = (role, time.monotonic())
    return role


async def app_user(authorization: str | None = Header(default=None),
                   x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> dict:
    if config.CRON_API_KEY and x_api_key == config.CRON_API_KEY:
        return {"id": 0, "first_name": "API", "username": None, "role": "admin"}
    if not authorization or not authorization.lower().startswith("tma "):
        raise HTTPException(401, "Откройте приложение из Telegram")
    user = validate_init_data(authorization[4:].strip(), config.BOT_TOKEN)
    if not user:
        raise HTTPException(401, "Сессия Telegram недействительна или устарела — перезапустите приложение")
    role = await resolve_role(int(user["id"]))
    if not role:
        raise HTTPException(403, "Доступ только для участников рабочей группы")
    return {**user, "role": role}


def admin_only(user: dict = Depends(app_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "Только для администраторов группы")
    return user


def who(user: dict) -> str:
    return f"{user['id']} @{user['username']}" if user.get("username") else str(user["id"])


# ---------- сериализация ----------


def iso(dt: datetime | None) -> str | None:
    return dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z") if dt else None


def check_out(ch: dict | None, full: bool = False) -> dict | None:
    if not ch:
        return None
    out = {"id": ch["id"], "inn": ch["inn"], "checked_at": iso(ch["checked_at"]), "color": ch["color"],
           "blacklisted": ch["blacklisted"], "company_name": ch.get("company_name"),
           "source": ch.get("source"), "run_id": ch.get("run_id")}
    if full:
        det = extract_details(ch.get("raw_response") or "")
        out.update(raw_response=ch.get("raw_response"), risk_level=det["risk_level"],
                   main_risk=det["main_risk"], refusals=det["refusals"],
                   refusals_count=det["refusals_count"], affiliates_warning=det["affiliates_warning"])
    return out


def history_item(c: dict) -> dict:
    return {**check_out(c), "name": c.get("name") or c.get("company_name")}


def run_out(r: dict | None) -> dict | None:
    if not r:
        return None
    return {**r, "started_at": iso(r["started_at"]), "finished_at": iso(r["finished_at"])}


def company_out(c: dict) -> dict:
    last = c.get("last_check")
    return {"inn": c["inn"], "name": (last or {}).get("company_name") or c["name"], "own_name": c["name"],
            "added_at": iso(c["added_at"]), "added_by": c.get("added_by"), "active": c["active"],
            "last_check": check_out(last)}


def _month_start_utc() -> datetime:
    now = datetime.now(config.MSK).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return now.astimezone(timezone.utc).replace(tzinfo=None)


def _quota() -> dict:
    from app.external_api import MONTHLY_QUOTA
    used = db.count_checks_since(_month_start_utc())
    return {"used": used, "quota": MONTHLY_QUOTA, "left": max(0, MONTHLY_QUOTA - used)}


def _monthly_estimate(companies: int, sch: dict) -> int:
    return round(companies * len(sch["times"]) * len(sch["days"]) * 30 / 7)


def _schedule_out(sch: dict, companies: int) -> dict:
    return {"times": sch["times"], "days": sch["days"], "enabled": sch["enabled"],
            "days_label": schedule.days_label(sch["days"]),
            "next_run": schedule.next_run(sch) if sch["enabled"] else None,
            "monthly_estimate": _monthly_estimate(companies, sch)}


# ---------- общее ----------


@router.get("/me", summary="Текущий пользователь и его права")
async def me(user: dict = Depends(app_user)):
    return {"id": user["id"], "first_name": user.get("first_name"), "username": user.get("username"),
            "role": user["role"], "can_manage": True, "is_admin": user["role"] == "admin",
            "svetofor_bot": config.SVETOFOR_BOT}


def _dashboard() -> dict:
    companies = db.list_companies(True)
    counts = {k: 0 for k in reporter.COLOR_META}
    counts["never"] = 0
    attention = []
    for c in companies:
        last = c["last_check"]
        if not last:
            counts["never"] += 1
            continue
        counts[last["color"] if last["color"] in counts else "unknown"] += 1
        prev = db.get_previous_successful(c["inn"], last["id"])
        reasons = []
        if last["blacklisted"] == 1:
            reasons.append("В чёрных списках ЦБ")
        if last["color"] == "red":
            reasons.append("Красный уровень риска")
        if prev and last["color"] in db.SUCCESS_COLORS and prev["color"] != last["color"]:
            reasons.append(f"Цвет: {reporter.COLOR_META.get(prev['color'], ('', '?'))[1]} → "
                           f"{reporter.COLOR_META.get(last['color'], ('', '?'))[1]}")
        if last["color"] in ("timeout", "error"):
            reasons.append("Последняя проверка без ответа")
        if reasons:
            attention.append({**company_out(c), "reasons": reasons})
    attention.sort(key=lambda a: (a["last_check"]["blacklisted"] != 1, a["last_check"]["color"] != "red"))
    sch = schedule.get_schedule()
    runs = db.list_runs(1)
    return {
        "total": len(companies),
        "blacklisted": sum(1 for c in companies if (c["last_check"] or {}).get("blacklisted") == 1),
        "counts": counts,
        "attention": attention,
        "schedule": _schedule_out(sch, len(companies)),
        "running": db.is_running(),
        "current_run": run_out(db.current_run()),
        "last_run": run_out(runs[0]) if runs else None,
        "quota": _quota(),
        "user_client_configured": config.USER_CLIENT_CONFIGURED,
        "group_configured": config.GROUP_ID is not None,
        "report_mode": service.get_report_mode(),
        "recent_checks": [history_item(c) for c in db.list_checks(5)],
    }


@router.get("/dashboard", summary="Главный экран: сводка, внимание, расписание, лимит")
async def dashboard(_: dict = Depends(app_user)):
    return await db.run(_dashboard)


# ---------- компании ----------


@router.get("/companies", summary="Компании в мониторинге")
async def companies(_: dict = Depends(app_user)):
    return [company_out(c) for c in await db.run(db.list_companies, True)]


class CompaniesAdd(BaseModel):
    text: str = Field(..., description="ИНН и названия; можно списком, каждая компания с новой строки",
                      max_length=50000)


@router.post("/companies", summary="Добавить компанию или список")
async def companies_add(body: CompaniesAdd, user: dict = Depends(app_user)):
    entries = parse_inn_list(body.text)
    if not entries:
        raise HTTPException(422, "Не найдено ни одного ИНН (10 или 12 цифр)")
    if len(entries) > 500:
        raise HTTPException(422, "Не больше 500 компаний за раз")
    results = []
    for inn, name in entries:
        status = await db.run(db.add_company, inn, name, who(user))
        results.append({"inn": inn, "name": name, "result": status})
    logger.info("Mini App: добавление от %s: %s шт.", who(user), len(results))
    return {"results": results,
            "added": sum(r["result"] == "added" for r in results),
            "reactivated": sum(r["result"] == "reactivated" for r in results),
            "exists": sum(r["result"] == "exists" for r in results)}


def _inn(inn: str) -> str:
    inn = (inn or "").strip()
    if not INN_RE.fullmatch(inn):
        raise HTTPException(422, "ИНН должен содержать 10 или 12 цифр")
    return inn


class CompanyPatch(BaseModel):
    name: str | None = Field(None, max_length=300)


@router.patch("/companies/{inn}", summary="Переименовать компанию")
async def company_patch(inn: str, body: CompanyPatch, user: dict = Depends(app_user)):
    if not await db.run(db.rename_company, _inn(inn), body.name):
        raise HTTPException(404, "Компания не найдена")
    return {"ok": True}


@router.delete("/companies/{inn}", summary="Убрать из мониторинга (история сохраняется)")
async def company_delete(inn: str, user: dict = Depends(app_user)):
    inn = _inn(inn)
    if not await db.run(db.remove_company, inn):
        raise HTTPException(404, "Компания не найдена в списке")
    logger.info("Mini App: %s удалил %s", who(user), inn)
    return {"ok": True}


def _company_card(inn: str) -> dict:
    company = db.get_company(inn)
    history = db.get_history(inn, 30)
    last = next((h for h in history if h["color"] in db.SUCCESS_COLORS), history[0] if history else None)
    prev = db.get_previous_successful(inn, last["id"]) if last else None
    changes = [c for c in reporter.compute_changes(last, prev) if c != "Нет изменений"] if last else []
    name = next((h["company_name"] for h in history if h["company_name"]), None) or (company or {}).get("name")
    return {
        "inn": inn, "name": name, "own_name": (company or {}).get("name"),
        "in_monitoring": bool(company and company["active"]),
        "added_at": iso((company or {}).get("added_at")), "added_by": (company or {}).get("added_by"),
        "last": check_out(last, full=True), "changes": changes,
        "history": [check_out(h) for h in history],
    }


@router.get("/companies/{inn}", summary="Карточка компании: последний ответ и история")
async def company_card(inn: str, _: dict = Depends(app_user)):
    return await db.run(_company_card, _inn(inn))


@router.post("/companies/{inn}/check", summary="Проверить одну компанию сейчас (в т.ч. не из списка)")
async def company_check(inn: str, user: dict = Depends(app_user)):
    inn = _inn(inn)
    if not config.USER_CLIENT_CONFIGURED:
        raise HTTPException(503, "Не настроен аккаунт Telegram для запросов к @%s" % config.SVETOFOR_BOT)
    last = await db.run(db.get_history, inn, 1)
    logger.info("Mini App: разовая проверка %s от %s", inn, who(user))
    service.spawn(service.check_in_background(inn, "app"))
    return {"status": "started", "after_id": last[0]["id"] if last else 0,
            "queued": await db.run(db.is_running)}


@router.get("/checks", summary="История всех проверок (новые сначала)")
async def checks_history(offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100),
                         q: str = Query("", max_length=100), _: dict = Depends(app_user)):
    return [history_item(c) for c in await db.run(db.list_checks, limit, offset, q)]


@router.get("/checks/{check_id}", summary="Полный ответ по одной проверке")
async def check_detail(check_id: int, _: dict = Depends(app_user)):
    ch = await db.run(db.get_check, check_id)
    if not ch:
        raise HTTPException(404, "Проверка не найдена")
    return check_out(ch, full=True)


def _share_base(request: Request) -> str:
    return (os.environ.get("APP_ORIGIN") or str(request.base_url)).rstrip("/")


@router.post("/checks/{check_id}/share", summary="Публичная ссылка на отчёт по проверке")
async def check_share(check_id: int, request: Request, user: dict = Depends(app_user)):
    ch = await db.run(db.get_check, check_id)
    if not ch:
        raise HTTPException(404, "Проверка не найдена")
    token = await db.run(share.make_token, check_id)
    url = f"{_share_base(request)}/r/{token}"
    svc = await share.service_url()
    text = share.share_text(ch, url, svc)
    text_no_url = "\n".join(l for l in text.splitlines() if not l.startswith("Подробный отчёт:"))
    logger.info("Mini App: %s поделился проверкой %s (ИНН %s)", who(user), check_id, ch["inn"])
    return {"url": url, "text": text, "telegram_share_url": share.telegram_share_url(url, text_no_url),
            "service_url": svc}


# ---------- проверка всего списка ----------


@router.post("/run", summary="Проверить весь список сейчас")
async def run_now(user: dict = Depends(app_user)):
    if await db.run(db.is_running):
        return {"status": "already_running", "current_run": run_out(await db.run(db.current_run))}
    if not await db.run(db.list_companies, True):
        raise HTTPException(422, "Список компаний пуст")
    chat = user["id"] if user["id"] else None
    logger.info("Mini App: проверка всего списка от %s", who(user))
    service.spawn(service.run_check("manual", requested_chat=chat, started_by=who(user)))
    return {"status": "started"}


@router.get("/run/current", summary="Ход текущей проверки")
async def run_current(_: dict = Depends(app_user)):
    def _get():
        return {"running": db.is_running(), "run": run_out(db.current_run())}
    return await db.run(_get)


# ---------- расписание и настройки ----------


class ScheduleIn(BaseModel):
    times: list[str] = Field(..., min_length=1, max_length=MAX_TIMES, examples=[["09:00"]])
    days: list[int] = Field(..., min_length=1, max_length=7, examples=[[0, 1, 2, 3, 4]])
    enabled: bool = True


def _schedule_get() -> dict:
    return _schedule_out(schedule.get_schedule(), len(db.list_companies(True)))


@router.get("/schedule", summary="Расписание автопроверок")
async def schedule_get(_: dict = Depends(app_user)):
    return await db.run(_schedule_get)


@router.put("/schedule", summary="Изменить расписание")
async def schedule_put(body: ScheduleIn, user: dict = Depends(app_user)):
    times = schedule.parse_times(" ".join(body.times))
    if not times or len(times) != len(set(body.times)):
        raise HTTPException(422, "Время в формате ЧЧ:ММ, например 09:00")
    days = sorted({d for d in body.days if 0 <= d <= 6})
    if not days:
        raise HTTPException(422, "Выберите хотя бы один день")

    def _save():
        schedule.set_times(times)
        schedule.set_days(days)
        schedule.set_enabled(body.enabled)
        return _schedule_get()
    out = await db.run(_save)
    logger.info("Mini App: расписание от %s: %s %s enabled=%s", who(user), times, days, body.enabled)
    return out


class SettingsIn(BaseModel):
    report_mode: str = Field(..., description="full | changes | summary")


@router.put("/settings", summary="Настройки отчёта в группу")
async def settings_put(body: SettingsIn, user: dict = Depends(app_user)):
    if body.report_mode not in service.REPORT_MODES:
        raise HTTPException(422, "report_mode: full, changes или summary")
    await db.run(db.set_setting, "report_mode", body.report_mode)
    logger.info("Mini App: режим отчёта %s от %s", body.report_mode, who(user))
    return {"report_mode": body.report_mode}


# ---------- отчёты ----------


@router.get("/runs", summary="История прогонов проверки")
async def runs(offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100), _: dict = Depends(app_user)):
    return [run_out(r) for r in await db.run(db.list_runs, limit, offset)]


def _run_detail(run_id: int) -> dict | None:
    r = db.get_run(run_id)
    if not r:
        return None
    rows = export.build_rows(db.checks_of_run(run_id))
    return {"run": run_out(r), "items": [
        {**check_out(row), "name": row["name"], "changes": row["changes"], "refusals": row["refusals"],
         "risk_level": row["risk_level"]} for row in rows]}


@router.get("/runs/{run_id}", summary="Результаты одного прогона")
async def run_detail(run_id: int, _: dict = Depends(app_user)):
    out = await db.run(_run_detail, run_id)
    if not out:
        raise HTTPException(404, "Прогон не найден")
    return out


class ExportIn(BaseModel):
    kind: str = Field(..., description="current | run | period | company | check")
    fmt: str = Field("xlsx", description="xlsx | csv")
    run_id: int | None = None
    check_id: int | None = None
    inn: str | None = None
    date_from: str | None = Field(None, description="ГГГГ-ММ-ДД (МСК)")
    date_to: str | None = Field(None, description="ГГГГ-ММ-ДД (МСК), включительно")


def _msk_day_to_utc(day: str) -> datetime:
    try:
        d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=config.MSK)
    except (TypeError, ValueError):
        raise HTTPException(422, "Дата в формате ГГГГ-ММ-ДД")
    return d.astimezone(timezone.utc).replace(tzinfo=None)


def _validate_export(p: ExportIn) -> ExportIn:
    if p.fmt not in ("xlsx", "csv"):
        raise HTTPException(422, "Формат: xlsx или csv")
    if p.kind == "run" and not p.run_id:
        raise HTTPException(422, "Укажите run_id")
    if p.kind == "check" and not p.check_id:
        raise HTTPException(422, "Укажите check_id")
    if p.kind == "company":
        p.inn = _inn(p.inn or "")
    if p.kind == "period":
        a, b = _msk_day_to_utc(p.date_from), _msk_day_to_utc(p.date_to)
        if b < a:
            raise HTTPException(422, "Дата окончания раньше даты начала")
        if (b - a).days > 366:
            raise HTTPException(422, "Период не больше года")
    if p.kind not in ("current", "run", "period", "company", "check"):
        raise HTTPException(422, "kind: current, run, period, company или check")
    return p


def build_export(p: ExportIn) -> tuple[bytes, str, str]:
    """Собрать файл отчёта. Возвращает (данные, имя файла, подпись)."""
    stamp = datetime.now(config.MSK).strftime("%Y-%m-%d_%H-%M")
    if p.kind == "current":
        checks = [c["last_check"] for c in db.list_companies(True) if c["last_check"]]
        title, base = "Текущее состояние компаний в мониторинге", f"svetofor_sostoyanie_{stamp}"
    elif p.kind == "run":
        r = db.get_run(p.run_id)
        if not r:
            raise HTTPException(404, "Прогон не найден")
        checks = db.checks_of_run(p.run_id)
        when = reporter.to_msk(r["started_at"])
        kind = "плановая" if r["trigger"] == "scheduled" else "ручная"
        title = f"Проверка №{r['id']} от {when} МСК ({kind})"
        base = f"svetofor_proverka_{r['id']}_{reporter.to_msk(r['started_at'])[:10].replace('.', '-')}"
    elif p.kind == "check":
        ch = db.get_check(p.check_id)
        if not ch:
            raise HTTPException(404, "Проверка не найдена")
        checks = [ch]
        when = reporter.to_msk(ch["checked_at"])
        title = f"Проверка ИНН {ch['inn']} от {when} МСК"
        base = f"svetofor_{ch['inn']}_{when[:10].replace('.', '-')}"
    elif p.kind == "period":
        since = _msk_day_to_utc(p.date_from)
        until = _msk_day_to_utc(p.date_to) + timedelta(days=1)
        checks = db.checks_between(since, until)
        title, base = f"Проверки за период {p.date_from} — {p.date_to}", f"svetofor_{p.date_from}_{p.date_to}"
    else:
        checks = db.checks_between(datetime(2000, 1, 1), datetime.utcnow() + timedelta(days=1), p.inn)
        title, base = f"История проверок ИНН {p.inn}", f"svetofor_inn_{p.inn}"
    rows = export.build_rows(checks)
    if p.fmt == "csv":
        data = export.to_csv(rows)
    else:
        data = export.to_xlsx(rows, title)
    return data, f"{base}.{p.fmt}", f"{title}\nСтрок: {len(rows)}"


def _export_secret() -> bytes:
    return hashlib.sha256(("svetofor-export:" + config.BOT_TOKEN + ":" + config.CRON_API_KEY).encode()).digest()


def sign_export(p: ExportIn, ttl: int = 900) -> str:
    payload = base64.urlsafe_b64encode(
        json.dumps({**p.model_dump(), "exp": int(time.time()) + ttl}, separators=(",", ":")).encode()
    ).decode().rstrip("=")
    sig = hmac.new(_export_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{payload}.{sig}"


def verify_export(token: str) -> ExportIn | None:
    try:
        payload, sig = token.rsplit(".", 1)
    except ValueError:
        return None
    good = hmac.new(_export_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(good, sig):
        return None
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if data.pop("exp", 0) < time.time():
        return None
    return ExportIn(**data)


@router.post("/export/link", summary="Временная ссылка на файл отчёта (15 минут)")
async def export_link(body: ExportIn, request: Request, _: dict = Depends(app_user)):
    p = _validate_export(body)
    token = sign_export(p)
    origin = os.environ.get("APP_ORIGIN") or str(request.base_url)
    url = origin.rstrip("/") + "/api/app/export/file?token=" + quote(token)
    stamp = datetime.now(config.MSK).strftime("%Y-%m-%d")
    return {"url": url, "file_name": f"svetofor_{p.kind}_{stamp}.{p.fmt}"}


@router.get("/export/file", summary="Скачать файл по временной ссылке")
async def export_file(token: str):
    p = verify_export(token)
    if not p:
        raise HTTPException(403, "Ссылка недействительна или устарела")
    data, filename, _ = await db.run(build_export, p)
    mime = ("text/csv; charset=utf-8" if p.fmt == "csv"
            else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return Response(data, media_type=mime, headers={
        "Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote(filename)}",
        "Cache-Control": "no-store"})


@router.post("/export/send", summary="Прислать файл отчёта в личные сообщения от бота")
async def export_send(body: ExportIn, user: dict = Depends(app_user)):
    p = _validate_export(body)
    if not user["id"]:
        raise HTTPException(422, "Доступно только при открытии из Telegram")
    from app.telegram_bot import get_bot
    bot = get_bot()
    if bot is None:
        raise HTTPException(503, "Бот не настроен")
    data, filename, caption = await db.run(build_export, p)
    from aiogram.types import BufferedInputFile
    try:
        await bot.send_document(user["id"], BufferedInputFile(data, filename=filename),
                                caption=reporter.escape(caption))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось отправить отчёт %s: %s", user["id"], exc)
        raise HTTPException(409, "Бот не может написать вам. Откройте чат с ботом, нажмите «Старт» и повторите.")
    logger.info("Mini App: отчёт %s отправлен %s", filename, who(user))
    return {"ok": True, "file_name": filename}


# ---------- API-ключи (администраторы) ----------


class KeyIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    daily_limit: int = Field(50, ge=0, le=500)


def _key_out(k: dict) -> dict:
    return {**k, "created_at": iso(k["created_at"]), "last_used_at": iso(k["last_used_at"])}


@router.get("/keys", summary="API-ключи внешних сервисов")
async def keys(_: dict = Depends(admin_only)):
    return [_key_out(k) for k in await db.run(db.list_api_keys)]


@router.post("/keys", summary="Создать API-ключ (показывается один раз)")
async def keys_create(body: KeyIn, user: dict = Depends(admin_only)):
    info, raw = await db.run(db.create_api_key, body.name.strip(), body.daily_limit)
    logger.info("Mini App: %s создал API-ключ id=%s", who(user), info["id"])
    return {**_key_out(info), "api_key": raw}


@router.delete("/keys/{key_id}", summary="Отозвать API-ключ")
async def keys_revoke(key_id: int, user: dict = Depends(admin_only)):
    if not await db.run(db.revoke_api_key, key_id):
        raise HTTPException(404, "Ключ не найден или уже отозван")
    logger.info("Mini App: %s отозвал API-ключ id=%s", who(user), key_id)
    return {"ok": True}


# ---------- публичный отчёт по ссылке ----------


@page_router.get("/r/{token}")
async def shared_report(token: str):
    check_id = await db.run(share.parse_token, token)
    ch = await db.run(db.get_check, check_id) if check_id else None
    if not ch:
        return HTMLResponse("<!DOCTYPE html><meta charset=utf-8><title>Отчёт не найден</title>"
                            "<p style='font:16px sans-serif;padding:24px'>Ссылка на отчёт недействительна "
                            "или отчёт удалён.</p>", status_code=404)
    html = share.render_page(ch, await share.service_url())
    return HTMLResponse(html, headers={"Cache-Control": "private, max-age=300", "X-Robots-Tag": "noindex"})


# ---------- страница приложения ----------


@page_router.get("/app")
@page_router.get("/app/")
def app_page():
    return FileResponse(os.path.join(_STATIC_APP, "index.html"), media_type="text/html",
                        headers={"Cache-Control": "no-cache"})
