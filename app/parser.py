"""Разбор ответов @Sveto4rus_bot и списков ИНН из сообщений администраторов."""
import re

INN_RE = re.compile(r"(?<!\d)(\d{12}|\d{10})(?!\d)")

RED_MARKERS = ("🔴", "❌", "⛔", "🚫", "красн")
YELLOW_MARKERS = ("🟡", "⚠️", "⚠", "🟠", "желт", "жёлт")
GREEN_MARKERS = ("✅", "🟢", "✔️", "зелен", "зелён")


def _detect_color(fragment: str) -> str | None:
    low = fragment.lower()
    for color, markers in (("red", RED_MARKERS), ("yellow", YELLOW_MARKERS), ("green", GREEN_MARKERS)):
        if any(m in low for m in markers):
            return color
    return None


RISK_LINE_RE = re.compile(r"уровень\s+риска[^\n]*", re.IGNORECASE)


def detect_color(text: str) -> str:
    if not text:
        return "unknown"
    # Новый формат: цвет светофора — строго из строки «Уровень риска: 🟢 1 – ... в ЗЕЛЕНОЙ зоне» (блок ЗСК).
    # Значки ⛔ из блока 115/550 к светофору не относятся.
    all_risk = RISK_LINE_RE.findall(text)
    current = re.split(r"⌛|\bистория\b", text, maxsplit=1, flags=re.IGNORECASE)[0]
    risk_lines = RISK_LINE_RE.findall(current)
    if all_risk and not risk_lines:
        return "green"  # в ЗСК только история (компания удалена из списка) — сейчас рисков нет
    if risk_lines:
        for line in risk_lines:
            c = _detect_color(line)
            if c:
                return c
        return "unknown"
    stripped = text.strip()
    # Приоритет — эмодзи в начале ответа (как "✅ ИНН: ...")
    head = stripped[:4]
    for color, markers in (("red", RED_MARKERS), ("yellow", YELLOW_MARKERS), ("green", GREEN_MARKERS)):
        if any(head.startswith(m) for m in markers):
            return color
    first_line = stripped.splitlines()[0] if stripped else ""
    return _detect_color(first_line) or _detect_color(stripped) or "unknown"


def detect_blacklisted(text: str) -> int | None:
    """0 — не найден в списках, 1 — найден, None — не удалось определить."""
    if not text:
        return None
    low = text.lower().replace("ё", "е")
    # Новый формат: записи об отказах по 115-ФЗ / 550-П / 639-П / 764-П («Код отказа: ...»)
    if "код отказа" in low or "дата отказа" in low:
        return 1
    if "актуальное название компании" in low and "найден" not in low:
        return 0  # новый формат: блок 115/550 выводится только при наличии отказов
    found_positive = False
    found_negative = False
    for m in re.finditer(r"найден", low):
        before = low[max(0, m.start() - 6):m.start()]
        if re.search(r"(^|[^а-я])не\s*$", before):
            found_negative = True
        else:
            found_positive = True
    if found_positive:
        return 1
    if found_negative:
        return 0
    return None


def extract_company_name(text: str, inn: str) -> str | None:
    if not text:
        return None
    m = re.search(r"актуальное\s+название\s+компании:\s*([^\n]+)", text, flags=re.IGNORECASE)
    if m and m.group(1).strip():
        return m.group(1).strip()[:200]
    flat = " ".join(text.split())
    m = re.search(
        rf"ИНН[:\s]*{re.escape(inn)}\s*[,.:;-]?\s*(.*?)\s*(?:В\s+ч[её]рных\s+списках|В\s+списках|$)",
        flat, flags=re.IGNORECASE,
    )
    if not m:
        return None
    name = m.group(1).strip(" ,.;:-–—")
    if not name or len(name) > 200:
        return None
    return name


def parse_response(text: str, inn: str) -> dict:
    return {
        "color": detect_color(text),
        "blacklisted": detect_blacklisted(text),
        "company_name": extract_company_name(text, inn),
    }


_STATUS_LINE_RE = re.compile(r"^[\s🟢🟡🔴🟠⚪✅❌⚠️]*\s*(зел|жел|жёл|крас)", re.IGNORECASE)


def parse_inn_list(text: str) -> list[tuple[str, str | None]]:
    """Разобрать текст со списком компаний.

    Поддерживает форматы:
      7716947797 ООО Аксиома
      ООО «Аксиома» / ИНН 7716947797  (название на строке перед ИНН)
    """
    result: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    pending_name: str | None = None
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = INN_RE.search(line)
        if m:
            inn = m.group(1)
            rest = (line[:m.start()] + " " + line[m.end():])
            rest = re.sub(r"ИНН[:\s]*", " ", rest, flags=re.IGNORECASE)
            rest = re.sub(r"^\s*\d+[.)]\s*", "", rest.strip())
            rest = rest.strip(" ,.;:-–—\t")
            name = rest or pending_name
            pending_name = None
            if inn not in seen:
                seen.add(inn)
                result.append((inn, name or None))
        else:
            if _STATUS_LINE_RE.match(line):
                continue
            cleaned = re.sub(r"^\s*\d+[.)]\s*", "", line).strip(" ,.;:-–—")
            pending_name = cleaned or None
    return result


def extract_details(text: str) -> dict:
    """Структурированные данные из ответа @Sveto4rus_bot (для внешнего API)."""
    text = text or ""
    current = re.split(r"⌛|\bистория\b", text, maxsplit=1, flags=re.IGNORECASE)[0]
    risk_level = main_risk = None
    for line in current.splitlines():
        s = line.strip()
        m = re.match(r"уровень риска:\s*(.+)", s, re.IGNORECASE)
        if m and risk_level is None:
            risk_level = m.group(1).strip()
        m = re.match(r"главный риск:\s*(.+)", s, re.IGNORECASE)
        if m and main_risk is None:
            main_risk = m.group(1).strip()
    refusals = []
    for block in re.split(r"🔸", text)[1:]:
        code = re.search(r"код отказа:\s*([^\n]+)", block, re.IGNORECASE)
        if not code:
            continue
        date = re.search(r"дата отказа:\s*([\d.]+)", block, re.IGNORECASE)
        added = re.search(r"добавлен\s*([\d.]+)", block, re.IGNORECASE)
        reason = re.search(r"код причины отказа:\s*([^\n]+)", block, re.IGNORECASE)
        org = re.search(r"организация:\s*([^\n]+)", block, re.IGNORECASE)
        refusals.append({
            "code": code.group(1).strip(),
            "date": date.group(1) if date else None,
            "added": added.group(1) if added else None,
            "reason_code": reason.group(1).strip() if reason else None,
            "organization": org.group(1).strip() if org else None,
        })
    affiliates = next((l.strip() for l in text.splitlines() if "аффилир" in l.lower()), None)
    return {"risk_level": risk_level, "main_risk": main_risk, "refusals": refusals,
            "refusals_count": len(refusals), "affiliates_warning": affiliates}
