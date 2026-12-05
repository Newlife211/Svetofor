"""Публичные ссылки на отчёт по одной проверке (/r/<token>) и текст для отправки.

Ссылку видит любой, у кого она есть: доступа к Mini App для этого не нужно.
Токен — номер проверки и HMAC-подпись случайным секретом из таблицы settings,
поэтому подобрать ссылку на чужую проверку нельзя. Чтобы отозвать все ссылки разом,
удалите настройку share_secret (будет создан новый секрет).
"""
import hashlib
import hmac
import os
import secrets
from html import escape
from urllib.parse import quote

from app import config, db, reporter
from app.parser import extract_details

_SECRET_KEY = "share_secret"
_bot_username: str | None = None

COLOR_EMOJI = {"green": "🟢", "yellow": "🟡", "red": "🔴", "unknown": "⚪", "timeout": "⏱", "error": "❗"}
COLOR_CSS = {"green": "#2fb35a", "yellow": "#e6a800", "red": "#e5383b", "unknown": "#9aa0a6",
             "timeout": "#3a8dde", "error": "#3a8dde"}


def _secret() -> bytes:
    value = db.get_setting(_SECRET_KEY, "")
    if not value:
        value = secrets.token_hex(32)
        db.set_setting(_SECRET_KEY, value)
    return value.encode()


def _sig(check_id: int, secret: bytes) -> str:
    return hmac.new(secret, f"check:{check_id}".encode(), hashlib.sha256).hexdigest()[:20]


def make_token(check_id: int) -> str:
    return f"{check_id}-{_sig(check_id, _secret())}"


def parse_token(token: str) -> int | None:
    try:
        raw_id, sig = token.split("-", 1)
        check_id = int(raw_id)
    except (ValueError, AttributeError):
        return None
    return check_id if hmac.compare_digest(_sig(check_id, _secret()), sig) else None


async def bot_username() -> str | None:
    global _bot_username
    if _bot_username is None:
        from app.telegram_bot import get_bot
        bot = get_bot()
        if bot is not None:
            try:
                _bot_username = (await bot.me()).username
            except Exception:  # noqa: BLE001
                return None
    return _bot_username


async def service_url() -> str:
    """Куда вести того, с кем поделились отчётом: SERVICE_URL или чат с ботом."""
    custom = os.environ.get("SERVICE_URL", "").strip()
    if custom:
        return custom
    username = await bot_username()
    if username:
        return f"https://t.me/{username}"
    return (os.environ.get("APP_ORIGIN") or "").rstrip("/") or "https://t.me/" + config.SVETOFOR_BOT


def summary(check: dict) -> dict:
    det = extract_details(check.get("raw_response") or "")
    color = check["color"]
    label = reporter.COLOR_META.get(color, reporter.COLOR_META["unknown"])[1]
    bl = check["blacklisted"]
    bl_text = "НАЙДЕНА" if bl == 1 else "не найдена" if bl == 0 else "не определено"
    if bl == 1 and det["refusals_count"]:
        bl_text += f" (отказов: {det['refusals_count']})"
    return {
        "inn": check["inn"],
        "name": check.get("company_name") or f"ИНН {check['inn']}",
        "color": color,
        "color_label": label,
        "emoji": COLOR_EMOJI.get(color, "⚪"),
        "blacklisted": bl,
        "bl_text": bl_text,
        "checked_msk": reporter.to_msk(check["checked_at"]),
        "risk_level": det["risk_level"],
        "main_risk": det["main_risk"],
        "affiliates_warning": det["affiliates_warning"],
        "refusals": det["refusals"],
        "raw": (check.get("raw_response") or "").strip(),
    }


def share_text(check: dict, url: str, service: str) -> str:
    s = summary(check)
    lines = [
        "🚦 Проверка контрагента",
        f"{s['name']} (ИНН {s['inn']})",
        f"Светофор ЗСК: {s['emoji']} {s['color_label']}",
        f"Чёрные списки ЦБ: {'⛔ ' if s['blacklisted'] == 1 else ''}{s['bl_text']}",
        f"Проверено: {s['checked_msk']} МСК",
        "",
        f"Подробный отчёт: {url}",
        f"Проверяйте контрагентов в «Светофор Монитор»: {service}",
    ]
    return "\n".join(lines)


def telegram_share_url(url: str, text_without_url: str) -> str:
    return f"https://t.me/share/url?url={quote(url, safe='')}&text={quote(text_without_url, safe='')}"


PAGE_CSS = """
:root{--bg:#f2f2f7;--card:#fff;--text:#111;--hint:#6e6e73;--sep:#e5e5ea;--accent:#2481cc}
@media(prefers-color-scheme:dark){:root{--bg:#0f0f10;--card:#1c1c1e;--text:#f2f2f2;--hint:#8d8e93;--sep:#2c2c2e;--accent:#3e88f7}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:16px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif}
.wrap{max-width:640px;margin:0 auto;padding:20px 14px 40px}
.brand{display:flex;align-items:center;gap:8px;color:var(--hint);font-size:14px;margin:0 4px 14px}
.lights{display:flex;gap:4px}.lights i{width:9px;height:9px;border-radius:50%}
.card{background:var(--card);border-radius:16px;padding:16px 18px;margin-bottom:12px}
h1{font-size:22px;margin:0 0 4px;line-height:1.25}.muted{color:var(--hint);font-size:14px}
.status{display:flex;align-items:center;gap:14px;margin-top:14px}
.dot{width:24px;height:24px;border-radius:50%;flex:none}
.big{font-size:19px;font-weight:700}
.alert{background:color-mix(in srgb,#e5383b 13%,var(--card));border-radius:14px;padding:12px 14px;margin-bottom:12px}
.warn{background:color-mix(in srgb,#e6a800 16%,var(--card));border-radius:12px;padding:10px 12px;margin-top:12px;font-size:15px}
dl{display:grid;grid-template-columns:auto 1fr;gap:8px 16px;margin:14px 0 0;font-size:15px}dt{color:var(--hint)}dd{margin:0}
.red{color:#e5383b;font-weight:700}
details{background:var(--card);border-radius:16px;margin-bottom:12px}
summary{padding:14px 18px;cursor:pointer;font-weight:600;list-style:none}summary::-webkit-details-marker{display:none}
summary:after{content:"▾";float:right;color:var(--hint)}details[open] summary:after{content:"▴"}
pre{white-space:pre-wrap;word-break:break-word;font:13px/1.5 ui-monospace,Menlo,monospace;margin:0;padding:0 18px 16px}
.cta{background:linear-gradient(135deg,#1f6fb5,#2481cc);color:#fff;border-radius:18px;padding:18px}
.cta p{margin:6px 0 14px;opacity:.9;font-size:15px}
.btn{display:block;text-align:center;background:#fff;color:#1f6fb5;border-radius:12px;padding:13px;font-weight:700;text-decoration:none}
.foot{color:var(--hint);font-size:12px;text-align:center;margin-top:16px}
"""


def render_page(check: dict, service: str) -> str:
    s = summary(check)
    e = escape
    color = COLOR_CSS.get(s["color"], "#9aa0a6")
    refusals = ""
    if s["refusals"]:
        dates = [r["date"] for r in s["refusals"] if r.get("date")]
        if dates:
            refusals = f"<dt>Даты отказов</dt><dd>{e(', '.join(dates))}</dd>"
    rows = [
        f"<dt>Чёрные списки ЦБ</dt><dd class=\"{'red' if s['blacklisted'] == 1 else ''}\">{e(s['bl_text'])}</dd>",
        refusals,
        f"<dt>Уровень риска</dt><dd>{e(s['risk_level'])}</dd>" if s["risk_level"] else "",
        f"<dt>Главный риск</dt><dd>{e(s['main_risk'])}</dd>" if s["main_risk"] else "",
    ]
    og_title = f"{s['name']} — {s['color_label']}" + (", найдена в списках ЦБ" if s["blacklisted"] == 1 else "")
    og_desc = f"ИНН {s['inn']}. Светофор ЗСК: {s['color_label']}. Чёрные списки ЦБ: {s['bl_text']}. " \
              f"Проверено {s['checked_msk']} МСК."
    alert = ('<div class="alert">🛑 <b>ВНИМАНИЕ!</b> Компания найдена в чёрных списках ЦБ (115-ФЗ / 550-П).</div>'
             if s["blacklisted"] == 1 else "")
    affiliates = f'<div class="warn">{e(s["affiliates_warning"])}</div>' if s["affiliates_warning"] else ""
    raw = (f'<details><summary>Полный ответ «Светофора»</summary><pre>{e(s["raw"])}</pre></details>'
           if s["raw"] else "")
    return f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>{e(og_title)} · Светофор Монитор</title>
<meta property="og:title" content="{e(og_title)}">
<meta property="og:description" content="{e(og_desc)}">
<meta property="og:type" content="article">
<meta name="description" content="{e(og_desc)}">
<style>{PAGE_CSS}</style></head>
<body><div class="wrap">
<div class="brand"><span class="lights"><i style="background:#e5383b"></i><i style="background:#e6a800"></i><i style="background:#2fb35a"></i></span>Отчёт о проверке контрагента</div>
{alert}
<div class="card">
<h1>{e(s['name'])}</h1>
<div class="muted">ИНН {e(s['inn'])} · проверено {e(s['checked_msk'])} МСК</div>
<div class="status"><span class="dot" style="background:{color}"></span>
<div><div class="big">{e(s['color_label'])}</div><div class="muted">Светофор ЗСК</div></div></div>
<dl>{''.join(rows)}</dl>
{affiliates}
</div>
{raw}
<div class="cta">
<div class="big">🚦 Светофор Монитор</div>
<p>Ежедневная автоматическая проверка контрагентов: светофор ЗСК, чёрные списки ЦБ (115-ФЗ / 550-П), отчёты в Telegram и Excel.</p>
<a class="btn" href="{e(service)}">Открыть сервис</a>
</div>
<div class="foot">Данные получены через @{e(config.SVETOFOR_BOT)} на момент проверки.<br>Ссылкой поделился пользователь сервиса.</div>
</div></body></html>"""
