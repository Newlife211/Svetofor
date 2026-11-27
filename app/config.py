"""Конфигурация сервиса и настройка логирования."""
import logging
import os
import re
import hashlib
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

MSK = ZoneInfo("Europe/Moscow")


def _clean(value: str | None) -> str:
    if value is None:
        return ""
    value = value.split("#", 1)[0].strip() if " #" in value else value.strip()
    return value


def _is_placeholder(value: str) -> bool:
    return not value or value.lower().startswith("placeholder")


BOT_TOKEN = _clean(os.environ.get("TELEGRAM_BOT_TOKEN"))
API_ID_RAW = _clean(os.environ.get("TELEGRAM_API_ID"))
API_HASH = _clean(os.environ.get("TELEGRAM_API_HASH"))
SESSION_STRING = _clean(os.environ.get("TELEGRAM_SESSION_STRING"))
GROUP_ID_RAW = _clean(os.environ.get("TELEGRAM_GROUP_ID"))
ADMIN_ID_RAW = _clean(os.environ.get("TELEGRAM_ADMIN_ID"))
DEFAULT_CHECK_TIME = _clean(os.environ.get("CHECK_TIME")) or "09:00"
SVETOFOR_BOT = (_clean(os.environ.get("SVETOFOR_BOT")) or "Sveto4rus_bot").lstrip("@")
CRON_API_KEY = _clean(os.environ.get("CRON_API_KEY"))
DATABASE_URL = _clean(os.environ.get("DATABASE_URL"))
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = "postgresql+psycopg2://" + DATABASE_URL[len("postgresql://"):]

RESPONSE_TIMEOUT = int(os.environ.get("SVETOFOR_RESPONSE_TIMEOUT", "30"))
PAUSE_BETWEEN = float(os.environ.get("SVETOFOR_PAUSE_SECONDS", "5"))

BOT_CONFIGURED = not _is_placeholder(BOT_TOKEN) and bool(re.match(r"^\d+:[\w-]{20,}$", BOT_TOKEN))
USER_CLIENT_CONFIGURED = (
    not _is_placeholder(SESSION_STRING)
    and not _is_placeholder(API_HASH)
    and API_ID_RAW.isdigit()
)
API_ID = int(API_ID_RAW) if API_ID_RAW.isdigit() else 0

try:
    GROUP_ID: int | None = int(GROUP_ID_RAW) if not _is_placeholder(GROUP_ID_RAW) else None
except ValueError:
    GROUP_ID = None

ADMIN_IDS: set[int] = set()
if not _is_placeholder(ADMIN_ID_RAW):
    for part in re.split(r"[,\s;]+", ADMIN_ID_RAW):
        if part.lstrip("-").isdigit():
            ADMIN_IDS.add(int(part))

# Секрет для проверки, что вебхук действительно пришёл от Telegram (детерминированный, из токена)
WEBHOOK_SECRET = hashlib.sha256(("svetofor:" + BOT_TOKEN).encode()).hexdigest()[:48]


def setup_logging() -> None:
    root = logging.getLogger()
    if getattr(root, "_svetofor_configured", False):
        return
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root.setLevel(logging.INFO)
    stream = logging.StreamHandler()
    stream.setFormatter(fmt)
    root.addHandler(stream)
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for log_dir in (os.path.join(base, "logs"), "/tmp/logs"):
        try:
            os.makedirs(log_dir, exist_ok=True)
            fh = logging.FileHandler(os.path.join(log_dir, "monitor.log"), encoding="utf-8")
            fh.setFormatter(fmt)
            root.addHandler(fh)
            break
        except OSError:
            continue
    logging.getLogger("pyrogram").setLevel(logging.WARNING)
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    root._svetofor_configured = True  # type: ignore[attr-defined]
