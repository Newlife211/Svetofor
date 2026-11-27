"""Формирование текстов отчётов (HTML-разметка Telegram)."""
from datetime import datetime, timezone
from html import escape

from app import config

COLOR_META = {
    "green": ("🟢", "Зелёный"),
    "yellow": ("🟡", "Жёлтый"),
    "red": ("🔴", "Красный"),
    "unknown": ("⚪", "Не определён"),
    "timeout": ("⏱", "Нет ответа"),
    "error": ("❗", "Ошибка проверки"),
}

STOP_BANNER = "🛑🛑🛑 <b>ВНИМАНИЕ!!!</b> 🛑🛑🛑"


def color_label(color: str | None) -> str:
    emoji, label = COLOR_META.get(color or "unknown", COLOR_META["unknown"])
    return f"{emoji} {label}"


def to_msk(dt: datetime | None) -> str:
    if not dt:
        return "—"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(config.MSK).strftime("%d.%m.%Y %H:%M")


def blacklist_label(value: int | None) -> str:
    if value == 1:
        return "⚠️ <b>НАЙДЕН В СПИСКАХ</b>"
    if value == 0:
        return "Не найден в чёрных списках"
    return "Не удалось определить"


def compute_changes(cur: dict, prev: dict | None) -> list[str]:
    """Список изменений относительно предыдущей успешной проверки."""
    if cur["color"] in ("timeout", "error"):
        return ["⏱ Нет ответа от @%s — сравнение невозможно" % config.SVETOFOR_BOT]
    if prev is None:
        return ["🆕 Первая проверка"]
    changes: list[str] = []
    if cur["color"] != prev["color"]:
        changes.append(f"🔄 Цвет изменился: {color_label(prev['color'])} → {color_label(cur['color'])}")
    if cur["blacklisted"] != prev["blacklisted"] and cur["blacklisted"] is not None:
        if cur["blacklisted"] == 1:
            changes.append("🛑 Появилась запись в чёрных списках ЦБ")
        elif prev["blacklisted"] == 1:
            changes.append("✅ Компания исключена из чёрных списков")
    if not changes and (cur.get("raw_response") or "").strip() != (prev.get("raw_response") or "").strip():
        changes.append("📝 Текст ответа изменился (цвет и статус ЦБ прежние)")
    return changes or ["Нет изменений"]


def display_name(item: dict) -> str:
    return item.get("company_name") or item.get("name") or f"ИНН {item['inn']}"


def company_block(item: dict) -> str:
    """item: inn, name, color, blacklisted, raw_response, changes, company_name."""
    emoji = COLOR_META.get(item["color"], COLOR_META["unknown"])[0]
    lines = []
    if item["blacklisted"] == 1:
        lines.append(STOP_BANNER)
    lines.append(f"{emoji} <b>{escape(display_name(item))}</b>")
    lines.append(f"ИНН: <code>{item['inn']}</code>")
    lines.append(f"Светофор ЗСК: {color_label(item['color'])}")
    lines.append(f"Чёрные списки ЦБ (115/550/764-П): {blacklist_label(item['blacklisted'])}")
    lines.append("Изменения: " + "; ".join(escape(c) for c in item["changes"]))
    raw = (item.get("raw_response") or "").strip()
    if raw:
        lines.append(f"<blockquote expandable>{escape(raw[:1500])}</blockquote>")
    elif item.get("error") and item["error"] != "timeout":
        lines.append(f"<i>Ошибка: {escape(item['error'][:200])}</i>")
    return "\n".join(lines)


def header(count: int, trigger: str) -> str:
    now = datetime.now(config.MSK).strftime("%d.%m.%Y %H:%M")
    title = "📊 ЕЖЕДНЕВНЫЙ ОТЧЁТ МОНИТОРИНГА" if trigger == "scheduled" else "📊 ОТЧЁТ МОНИТОРИНГА (ручная проверка)"
    return f"<b>{title}</b>\n📅 {now} (МСК)\n✅ Проверено компаний: {count}"


def blacklist_alert(item: dict) -> str:
    raw = escape((item.get("raw_response") or "").strip()[:3000])
    return (
        "🛑 <b>ВНИМАНИЕ!!!</b>\n🛑 <b>ВНИМАНИЕ!!!</b>\n\n"
        f"Компания <b>{escape(display_name(item).upper())}</b>\n"
        f"ИНН: <code>{item['inn']}</code>\n"
        "<b>НАЙДЕНА В ЧЁРНЫХ СПИСКАХ ЦБ (отказы по 115-ФЗ / 550-П)!</b>\n\n"
        f"{raw}"
    )


def color_change_alert(item: dict, prev_color: str) -> str:
    return (
        "⚡ <b>ИЗМЕНЕНИЕ СТАТУСА!</b>\n"
        f"Компания: <b>{escape(display_name(item))}</b>\n"
        f"ИНН: <code>{item['inn']}</code>\n"
        f"Было: {color_label(prev_color)} → Стало: {color_label(item['color'])}"
    )


def needs_attention(item: dict) -> bool:
    return (
        item["blacklisted"] == 1
        or item["color"] == "red"
        or item.get("color_changed", False)
        or item.get("blacklist_changed", False)
    )


def summary(items: list[dict]) -> str:
    counts = {k: 0 for k in COLOR_META}
    for it in items:
        counts[it["color"] if it["color"] in counts else "unknown"] += 1
    attention = [it for it in items if needs_attention(it)]
    lines = [
        "<b>📋 СВОДКА:</b>",
        f"🟢 Зелёных: {counts['green']}",
        f"🟡 Жёлтых: {counts['yellow']}",
        f"🔴 Красных: {counts['red']}",
    ]
    if counts["unknown"]:
        lines.append(f"⚪ Цвет не определён: {counts['unknown']}")
    no_answer = counts["timeout"] + counts["error"]
    if no_answer:
        lines.append(f"⏱ Без ответа / ошибка: {no_answer}")
    lines.append(f"⚠️ Требуют внимания: {len(attention)}")
    blacklisted = sum(1 for it in items if it["blacklisted"] == 1)
    if blacklisted:
        lines.append(f"🛑 <b>В чёрных списках ЦБ: {blacklisted}</b>")
    if attention:
        lines.append("")
        for it in attention:
            mark = "🛑" if it["blacklisted"] == 1 else COLOR_META.get(it["color"], COLOR_META["unknown"])[0]
            lines.append(f"{mark} {escape(display_name(it))} — <code>{it['inn']}</code>")
    return "\n".join(lines)


# ---------- Компактная карточка разовой проверки ----------
import re as _re

_HIST_SPLIT = _re.compile(r"⌛|\bистория\b", _re.IGNORECASE)


def _risk_section(raw: str) -> list[str]:
    """Строки текущего состояния ЗСК: «Уровень риска…» и «Главный риск…» (без истории)."""
    current = _HIST_SPLIT.split(raw, maxsplit=1)[0]
    out = []
    for line in current.splitlines():
        s = line.strip()
        if _re.match(r"(уровень риска|главный риск)", s, _re.IGNORECASE):
            out.append(s)
    return out


def _lists_section(item: dict) -> list[str]:
    raw = item.get("raw_response") or ""
    low = raw.lower()
    lines = []
    refusals = len(_re.findall(r"код отказа", low))
    if refusals:
        dates = _re.findall(r"дата отказа:\s*(\d{2}\.\d{2}\.\d{4})", raw, _re.IGNORECASE)
        last = max(dates, key=lambda d: d.split(".")[::-1]) if dates else None
        lines.append(f"⛔️ <b>115/550:</b> найдено отказов: {refusals}" + (f" (последний {last})" if last else ""))
    elif item.get("blacklisted") == 1:
        lines.append("⛔️ <b>Чёрные списки ЦБ:</b> НАЙДЕНА")
    elif item.get("blacklisted") == 0:
        lines.append("✅ <b>Чёрные списки ЦБ (115/550/764-П):</b> не найдена")
    else:
        lines.append("❔ <b>Чёрные списки ЦБ:</b> не удалось определить")
    for line in raw.splitlines():
        s = line.strip()
        if s.startswith("‼") or "аффилир" in s.lower():
            lines.append(escape(s))
            break
    return lines


def single_card(item: dict, in_list: bool) -> str:
    """Короткая карточка в формате @Sveto4rus_bot: ИНН и название, уровень риска, информация по спискам."""
    lines = []
    if item.get("blacklisted") == 1:
        lines.append(STOP_BANNER)
    lines.append(f"<b>Запрос:</b> <code>{item['inn']}</code>")
    name = item.get("company_name") or item.get("name")
    if name:
        lines.append(f"<b>Актуальное название компании:</b> {escape(name)}")
    raw = item.get("raw_response") or ""
    if item["color"] in ("timeout", "error"):
        lines.append("")
        lines.append(f"{color_label(item['color'])}" + (f": {escape(item['error'][:200])}" if item.get("error") and item["error"] != "timeout" else ""))
        return "\n".join(lines)
    lines.append("")
    lines.append("🚦 <b>ЗСК:</b>")
    lines.append("<b>Текущее состояние</b>")
    risk = _risk_section(raw)
    if risk:
        for r in risk:
            label, _, rest = r.partition(":")
            lines.append(f"<b>{escape(label)}:</b>{escape(rest)}")
    else:
        lines.append(f"<b>Уровень риска:</b> {color_label(item['color'])}")
    lines.append("")
    lines.extend(_lists_section(item))
    changes = [c for c in item.get("changes", []) if c not in ("Нет изменений",)]
    if changes:
        lines.append("")
        lines.append("🔄 " + "; ".join(escape(c) for c in changes))
    lines.append("")
    lines.append("📌 Компания в списке мониторинга" if in_list
                 else f"ℹ️ Не в списке мониторинга. Добавить: <code>/add {item['inn']}</code>")
    return "\n".join(lines)


def details_messages(check: dict) -> list[str]:
    raw = (check.get("raw_response") or "Подробный ответ не сохранён.").strip()
    head = f"📄 <b>Подробнее</b> — ИНН <code>{check['inn']}</code>, проверка {to_msk(check.get('checked_at'))} МСК\n\n"
    body = escape(raw)
    out, size = [], 3800
    while body:
        out.append(body[:size])
        body = body[size:]
    out[0] = head + out[0]
    return out
