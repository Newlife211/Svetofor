from datetime import datetime
from app import config, schedule
from app.bot_handlers import TRIGGER_RE

def test_parse_times():
    assert schedule.parse_times("9:00 15.30 09:00") == ["09:00", "15:30"]
    assert schedule.parse_times("25:00") is None
    assert schedule.parse_times("") is None

def test_parse_days():
    assert schedule.parse_days("будни") == [0, 1, 2, 3, 4]
    assert schedule.parse_days("пн ср пт") == [0, 2, 4]
    assert schedule.parse_days("пт-пн") == [0, 4, 5, 6]
    assert schedule.parse_days("ежедневно") == list(range(7))
    assert schedule.parse_days("abc") is None

def test_due_slot():
    s = {"times": ["09:00", "15:00"], "days": [0, 1, 2, 3, 4], "enabled": True}
    fri = datetime(2026, 10, 30, 9, 4, tzinfo=config.MSK)
    assert schedule.due_slot(s, fri) == "2026-10-30 09:00"
    assert schedule.due_slot(s, fri.replace(hour=8)) is None
    assert schedule.due_slot(s, fri.replace(hour=12)) is None  # за пределами окна
    assert schedule.due_slot(s, fri.replace(hour=15, minute=20)) == "2026-10-30 15:00"
    sat = datetime(2026, 10, 31, 9, 4, tzinfo=config.MSK)
    assert schedule.due_slot(s, sat) is None
    assert schedule.due_slot({**s, "enabled": False}, fri) is None

def test_triggers():
    m = TRIGGER_RE.match("Проверка"); assert m and not m.group(2)
    m = TRIGGER_RE.match("проверить 7716947797"); assert m.group(2) == "7716947797"
    assert TRIGGER_RE.match("Проверить всё!")
    assert not TRIGGER_RE.match("надо бы проверка")
