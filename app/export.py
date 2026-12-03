"""Выгрузка отчётов по проверкам в Excel (.xlsx) и CSV."""
import csv
import io
from datetime import datetime

from app import config, db, reporter
from app.parser import extract_details

COLOR_FILL = {"green": "C6EFCE", "yellow": "FFEB9C", "red": "FFC7CE", "unknown": "EDEDED",
              "timeout": "DDEBF7", "error": "F4B084"}
SOURCE_LABEL = {"scheduled": "по расписанию", "manual": "вручную", "single": "разовая", "app": "Mini App"}

COLUMNS = [
    ("№", 5), ("ИНН", 14), ("Название", 38), ("Светофор ЗСК", 16), ("Чёрные списки ЦБ", 20),
    ("Отказов 115/550", 10), ("Уровень риска", 40), ("Главный риск", 34), ("Изменения", 42),
    ("Проверено (МСК)", 17), ("Источник", 14), ("Ответ @%s" % config.SVETOFOR_BOT, 80),
]


def _plain(text: str) -> str:
    """Убрать HTML-разметку из строк изменений."""
    return text.replace("<b>", "").replace("</b>", "")


def bl_text(v: int | None) -> str:
    return {1: "НАЙДЕНА", 0: "не найдена"}.get(v, "не определено")


def build_rows(checks: list[dict], names: dict[str, str | None] | None = None,
               with_changes: bool = True) -> list[dict]:
    """Дополнить проверки названием, деталями и изменениями к предыдущей успешной проверке."""
    names = names if names is not None else db.company_names()
    rows = []
    for ch in checks:
        det = extract_details(ch.get("raw_response") or "")
        changes = []
        if with_changes:
            prev = db.get_previous_successful(ch["inn"], ch["id"])
            changes = [c for c in reporter.compute_changes(ch, prev) if c != "Нет изменений"]
        rows.append({
            **ch,
            "name": ch.get("company_name") or names.get(ch["inn"]) or "",
            "color_text": reporter.COLOR_META.get(ch["color"], reporter.COLOR_META["unknown"])[1],
            "bl_text": bl_text(ch["blacklisted"]),
            "refusals": det["refusals_count"],
            "risk_level": det["risk_level"] or "",
            "main_risk": det["main_risk"] or "",
            "changes": changes,
            "checked_msk": reporter.to_msk(ch["checked_at"]),
            "source_text": SOURCE_LABEL.get(ch.get("source") or "", ch.get("source") or ""),
        })
    return rows


def _row_values(i: int, r: dict) -> list:
    return [i, r["inn"], r["name"], r["color_text"], r["bl_text"], r["refusals"], r["risk_level"],
            r["main_risk"], "; ".join(_plain(c) for c in r["changes"]) or "Нет изменений",
            r["checked_msk"], r["source_text"], (r.get("raw_response") or "").strip()]


def to_csv(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow([c for c, _ in COLUMNS])
    for i, r in enumerate(rows, 1):
        w.writerow(_row_values(i, r))
    return ("﻿" + buf.getvalue()).encode("utf-8")  # BOM — чтобы Excel открыл кириллицу


def to_xlsx(rows: list[dict], title: str, subtitle: str = "") -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    # --- Сводка ---
    ws = wb.active
    ws.title = "Сводка"
    counts = {k: 0 for k in reporter.COLOR_META}
    for r in rows:
        counts[r["color"] if r["color"] in counts else "unknown"] += 1
    blacklisted = sum(1 for r in rows if r["blacklisted"] == 1)
    changed = sum(1 for r in rows if r["changes"] and not r["changes"][0].startswith(("🆕", "⏱")))
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = subtitle or f"Сформирован {datetime.now(config.MSK).strftime('%d.%m.%Y %H:%M')} МСК"
    ws["A2"].font = Font(color="666666")
    summary = [
        ("Проверок в отчёте", len(rows), None),
        ("Зелёных", counts["green"], "green"),
        ("Жёлтых", counts["yellow"], "yellow"),
        ("Красных", counts["red"], "red"),
        ("Цвет не определён", counts["unknown"], "unknown"),
        ("Без ответа / ошибка", counts["timeout"] + counts["error"], "timeout"),
        ("В чёрных списках ЦБ", blacklisted, "red" if blacklisted else None),
        ("С изменениями", changed, None),
    ]
    for idx, (label, value, color) in enumerate(summary, start=4):
        ws.cell(idx, 1, label)
        c = ws.cell(idx, 2, value)
        c.font = Font(bold=True)
        if color:
            ws.cell(idx, 1).fill = PatternFill("solid", fgColor=COLOR_FILL[color])
    ws.column_dimensions["A"].width = 26
    ws.column_dimensions["B"].width = 12

    # --- Детально ---
    ws2 = wb.create_sheet("Проверки")
    thin = Side(style="thin", color="D0D0D0")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for col, (name, width) in enumerate(COLUMNS, 1):
        c = ws2.cell(1, col, name)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="305496")
        c.alignment = Alignment(vertical="center", wrap_text=True)
        c.border = border
        ws2.column_dimensions[get_column_letter(col)].width = width
    for i, r in enumerate(rows, 1):
        vals = _row_values(i, r)
        vals[-1] = vals[-1][:32000]  # ограничение ячейки Excel
        for col, v in enumerate(vals, 1):
            c = ws2.cell(i + 1, col, v)
            c.alignment = Alignment(vertical="top", wrap_text=col in (3, 7, 8, 9, 12))
            c.border = border
        ws2.cell(i + 1, 2).number_format = "@"
        ws2.cell(i + 1, 4).fill = PatternFill("solid", fgColor=COLOR_FILL.get(r["color"], "EDEDED"))
        if r["blacklisted"] == 1:
            ws2.cell(i + 1, 5).fill = PatternFill("solid", fgColor=COLOR_FILL["red"])
            ws2.cell(i + 1, 5).font = Font(bold=True, color="9C0006")
        ws2.row_dimensions[i + 1].height = 60
    ws2.freeze_panes = "C2"
    ws2.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{len(rows) + 1}"

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
