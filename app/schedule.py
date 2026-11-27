"""Расписание автопроверок: несколько времён в сутки, дни недели, пауза. Хранится в таблице settings."""
import re
from datetime import datetime, timedelta

from app import config, db

DAY_NAMES = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
DAY_ALIASES = {
    "пн": 0, "пон": 0, "понедельник": 0, "mon": 0,
    "вт": 1, "вто": 1, "вторник": 1, "tue": 1,
    "ср": 2, "сре": 2, "среда": 2, "wed": 2,
    "чт": 3, "чет": 3, "четверг": 3, "thu": 3,
    "пт": 4, "пят": 4, "пятница": 4, "fri": 4,
    "сб": 5, "суб": 5, "суббота": 5, "sat": 5,
    "вс": 6, "вос": 6, "воскресенье": 6, "sun": 6,
}
ALL_DAYS = list(range(7))
WEEKDAYS = list(range(5))
# Слот считается пропущенным, если с его времени прошло больше этого (чтобы /settime не запускал проверку задним числом).
GRACE = timedelta(minutes=60)

TIME_RE = re.compile(r"\b(\d{1,2})[:.](\d{2})\b")


def parse_times(text: str) -> list[str] | None:
    found = TIME_RE.findall(text or "")
    if not found:
        return None
    out = []
    for h, m in found:
        if int(h) > 23 or int(m) > 59:
            return None
        out.append(f"{int(h):02d}:{m}")
    return sorted(set(out))


def parse_days(text: str) -> list[int] | None:
    t = (text or "").strip().lower()
    if not t:
        return None
    if t in ("ежедневно", "каждый день", "все", "daily", "все дни"):
        return ALL_DAYS
    if t in ("будни", "рабочие", "по будням", "weekdays", "рабочие дни"):
        return WEEKDAYS
    if t in ("выходные", "weekend"):
        return [5, 6]
    days: set[int] = set()
    for token in re.split(r"[,\s;]+", t):
        if not token:
            continue
        if "-" in token:
            a, _, b = token.partition("-")
            if a in DAY_ALIASES and b in DAY_ALIASES:
                i, j = DAY_ALIASES[a], DAY_ALIASES[b]
                rng = range(i, j + 1) if i <= j else list(range(i, 7)) + list(range(0, j + 1))
                days.update(rng)
                continue
            return None
        if token not in DAY_ALIASES:
            return None
        days.add(DAY_ALIASES[token])
    return sorted(days) or None


def days_label(days: list[int]) -> str:
    if days == ALL_DAYS:
        return "ежедневно"
    if days == WEEKDAYS:
        return "по будням (пн–пт)"
    if days == [5, 6]:
        return "по выходным (сб, вс)"
    return ", ".join(DAY_NAMES[d] for d in days)


def get_schedule() -> dict:
    """Синхронно (вызывать через db.run)."""
    times_raw = db.get_setting("check_times", "") or db.get_setting("check_time", "") or config.DEFAULT_CHECK_TIME
    times = parse_times(times_raw) or ["09:00"]
    days_raw = db.get_setting("check_days", "")
    days = [int(x) for x in days_raw.split(",") if x.strip().isdigit()] if days_raw else ALL_DAYS
    enabled = db.get_setting("auto_enabled", "1") != "0"
    return {"times": times, "days": days or ALL_DAYS, "enabled": enabled}


def set_times(times: list[str]) -> None:
    db.set_setting("check_times", ",".join(times))


def set_days(days: list[int]) -> None:
    db.set_setting("check_days", ",".join(str(d) for d in days))


def set_enabled(flag: bool) -> None:
    db.set_setting("auto_enabled", "1" if flag else "0")


def schedule_text(s: dict) -> str:
    state = "включена ✅" if s["enabled"] else "на паузе ⏸"
    nxt = next_run(s)
    return (
        f"⏰ Время: {', '.join(s['times'])} МСК\n"
        f"📅 Дни: {days_label(s['days'])}\n"
        f"⚙️ Автопроверка: {state}"
        + (f"\n➡️ Следующая: {nxt}" if nxt and s["enabled"] else "")
    )


def next_run(s: dict, now: datetime | None = None) -> str | None:
    now = now or datetime.now(config.MSK)
    for add in range(8):
        day = (now + timedelta(days=add)).date()
        if day.weekday() not in s["days"]:
            continue
        for t in s["times"]:
            hh, mm = (int(x) for x in t.split(":"))
            dt = datetime(day.year, day.month, day.day, hh, mm, tzinfo=config.MSK)
            if dt > now:
                return f"{DAY_NAMES[dt.weekday()]} {dt.strftime('%d.%m %H:%M')}"
    return None


def due_slot(s: dict, now: datetime) -> str | None:
    """Последний наступивший сегодня слот (в пределах GRACE) в виде 'YYYY-MM-DD HH:MM' или None."""
    if not s["enabled"] or now.weekday() not in s["days"]:
        return None
    best = None
    for t in s["times"]:
        hh, mm = (int(x) for x in t.split(":"))
        dt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if dt <= now and now - dt <= GRACE:
            best = dt
    return best.strftime("%Y-%m-%d %H:%M") if best else None
