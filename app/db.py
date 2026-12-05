"""Модели БД (PostgreSQL через SQLAlchemy) и функции доступа к данным."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import (
    Boolean, DateTime, Integer, String, Text, create_engine, select, update, func, text,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from app import config

logger = logging.getLogger("db")


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Company(Base):
    __tablename__ = "companies"
    inn: Mapped[str] = mapped_column(String(12), primary_key=True)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, server_default=func.now())
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    added_by: Mapped[str | None] = mapped_column(Text, nullable=True)


class Check(Base):
    __tablename__ = "checks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    inn: Mapped[str] = mapped_column(String(12), index=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, server_default=func.now())
    raw_response: Mapped[str | None] = mapped_column(Text, nullable=True)
    color: Mapped[str] = mapped_column(String(16))  # green/yellow/red/unknown/timeout/error
    blacklisted: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 0/1/None
    company_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)  # manual/scheduled/single/app/api:<key_id>
    run_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)


class Run(Base):
    """Один прогон проверки всего списка (ручной или плановый)."""
    __tablename__ = "runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, server_default=func.now(), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    trigger: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32), default="running", server_default=text("'running'"))
    total: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    checked: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    attention: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    blacklisted: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    started_by: Mapped[str | None] = mapped_column(Text, nullable=True)


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    prefix: Mapped[str] = mapped_column(String(16))
    daily_limit: Mapped[int] = mapped_column(Integer, default=50, server_default=text("50"))
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


SUCCESS_COLORS = ("green", "yellow", "red", "unknown")

_engine = None


def get_engine():
    global _engine
    if _engine is None:
        if not config.DATABASE_URL:
            raise RuntimeError("DATABASE_URL не задан")
        _engine = create_engine(config.DATABASE_URL, pool_size=3, max_overflow=2, pool_pre_ping=True)
    return _engine


async def run(fn, *args, **kwargs):
    """Выполнить синхронную функцию БД в отдельном потоке."""
    return await asyncio.to_thread(fn, *args, **kwargs)


# ---------- companies ----------

def add_company(inn: str, name: str | None, added_by: str | None) -> str:
    with Session(get_engine()) as s, s.begin():
        c = s.get(Company, inn)
        if c is None:
            s.add(Company(inn=inn, name=name, added_by=added_by, active=True))
            return "added"
        status = "exists" if c.active else "reactivated"
        c.active = True
        if name:
            c.name = name
        return status


def remove_company(inn: str) -> bool:
    with Session(get_engine()) as s, s.begin():
        c = s.get(Company, inn)
        if c is None or not c.active:
            return False
        c.active = False
        return True


def get_company(inn: str) -> dict | None:
    with Session(get_engine()) as s:
        c = s.get(Company, inn)
        return _company_dict(c) if c else None


def update_company_name_if_empty(inn: str, name: str | None) -> None:
    if not name:
        return
    with Session(get_engine()) as s, s.begin():
        c = s.get(Company, inn)
        if c and not c.name:
            c.name = name


def _company_dict(c: Company) -> dict:
    return {"inn": c.inn, "name": c.name, "added_at": c.added_at, "active": bool(c.active), "added_by": c.added_by}


def list_companies(active_only: bool = True) -> list[dict]:
    with Session(get_engine()) as s:
        q = select(Company).order_by(Company.added_at, Company.inn)
        if active_only:
            q = q.where(Company.active.is_(True))
        companies = [_company_dict(c) for c in s.scalars(q)]
        if not companies:
            return companies
        # Последняя проверка каждой компании одним запросом (вместо N запросов)
        last_ids = (
            select(func.max(Check.id))
            .where(Check.inn.in_([c["inn"] for c in companies]))
            .group_by(Check.inn)
        )
        last = {ch.inn: _check_dict(ch) for ch in s.scalars(select(Check).where(Check.id.in_(last_ids)))}
        for c in companies:
            c["last_check"] = last.get(c["inn"])
        return companies


def rename_company(inn: str, name: str | None) -> bool:
    with Session(get_engine()) as s, s.begin():
        c = s.get(Company, inn)
        if c is None:
            return False
        c.name = (name or "").strip() or None
        return True


# ---------- checks ----------

def _check_dict(ch: Check) -> dict:
    return {
        "id": ch.id, "inn": ch.inn, "checked_at": ch.checked_at, "raw_response": ch.raw_response,
        "color": ch.color, "blacklisted": ch.blacklisted, "company_name": ch.company_name,
        "source": ch.source, "run_id": ch.run_id,
    }


def get_last_successful_check(inn: str) -> dict | None:
    with Session(get_engine()) as s:
        ch = s.scalars(
            select(Check).where(Check.inn == inn, Check.color.in_(SUCCESS_COLORS))
            .order_by(Check.id.desc()).limit(1)
        ).first()
        return _check_dict(ch) if ch else None


def save_check(inn: str, raw_response: str | None, color: str, blacklisted: int | None,
               company_name: str | None, source: str | None = None, run_id: int | None = None) -> dict:
    with Session(get_engine()) as s, s.begin():
        ch = Check(inn=inn, raw_response=raw_response, color=color, blacklisted=blacklisted,
                   company_name=company_name, checked_at=utcnow(), source=source, run_id=run_id)
        s.add(ch)
        s.flush()
        if run_id is not None:
            s.execute(update(Run).where(Run.id == run_id).values(checked=Run.checked + 1))
        return _check_dict(ch)


def get_previous_successful(inn: str, before_id: int) -> dict | None:
    """Последняя успешная проверка компании до проверки before_id (для сравнения в отчётах)."""
    with Session(get_engine()) as s:
        ch = s.scalars(
            select(Check).where(Check.inn == inn, Check.id < before_id, Check.color.in_(SUCCESS_COLORS))
            .order_by(Check.id.desc()).limit(1)
        ).first()
        return _check_dict(ch) if ch else None


def checks_between(since: datetime, until: datetime, inn: str | None = None) -> list[dict]:
    """Все проверки за период (UTC, naive), старые сначала."""
    with Session(get_engine()) as s:
        q = select(Check).where(Check.checked_at >= since, Check.checked_at < until)
        if inn:
            q = q.where(Check.inn == inn)
        return [_check_dict(c) for c in s.scalars(q.order_by(Check.id))]


def checks_of_run(run_id: int) -> list[dict]:
    with Session(get_engine()) as s:
        return [_check_dict(c) for c in s.scalars(select(Check).where(Check.run_id == run_id).order_by(Check.id))]


def company_names() -> dict[str, str | None]:
    with Session(get_engine()) as s:
        return {c.inn: c.name for c in s.scalars(select(Company))}


# ---------- runs ----------

def _run_dict(r: Run) -> dict:
    return {"id": r.id, "started_at": r.started_at, "finished_at": r.finished_at, "trigger": r.trigger,
            "status": r.status, "total": r.total, "checked": r.checked, "attention": r.attention,
            "blacklisted": r.blacklisted, "started_by": r.started_by}


def create_run(trigger: str, total: int, started_by: str | None = None) -> dict:
    with Session(get_engine()) as s, s.begin():
        r = Run(trigger=trigger, total=total, started_by=started_by, started_at=utcnow(), status="running")
        s.add(r)
        s.flush()
        return _run_dict(r)


def finish_run(run_id: int, status: str, attention: int = 0, blacklisted: int = 0) -> None:
    with Session(get_engine()) as s, s.begin():
        r = s.get(Run, run_id)
        if r:
            r.status, r.finished_at, r.attention, r.blacklisted = status, utcnow(), attention, blacklisted


def get_run(run_id: int) -> dict | None:
    with Session(get_engine()) as s:
        r = s.get(Run, run_id)
        return _run_dict(r) if r else None


def list_runs(limit: int = 30, offset: int = 0) -> list[dict]:
    with Session(get_engine()) as s:
        q = select(Run).order_by(Run.id.desc()).limit(limit).offset(offset)
        return [_run_dict(r) for r in s.scalars(q)]


def current_run() -> dict | None:
    with Session(get_engine()) as s:
        r = s.scalars(select(Run).where(Run.status == "running").order_by(Run.id.desc()).limit(1)).first()
        return _run_dict(r) if r else None


def close_stale_runs(minutes: int = 90) -> None:
    """Пометить зависшие прогоны (например, после перезапуска сервиса) как прерванные."""
    edge = utcnow() - timedelta(minutes=minutes)
    with Session(get_engine()) as s, s.begin():
        s.execute(update(Run).where(Run.status == "running", Run.started_at < edge)
                  .values(status="interrupted", finished_at=utcnow()))


def get_history(inn: str, limit: int = 10) -> list[dict]:
    with Session(get_engine()) as s:
        rows = s.scalars(select(Check).where(Check.inn == inn).order_by(Check.id.desc()).limit(limit))
        return [_check_dict(r) for r in rows]


# ---------- settings / locks ----------

def get_setting(key: str, default: str = "") -> str:
    with Session(get_engine()) as s:
        st = s.get(Setting, key)
        return st.value if st and st.value is not None else default


def set_setting(key: str, value: str) -> None:
    with Session(get_engine()) as s, s.begin():
        stmt = pg_insert(Setting).values(key=key, value=value)
        s.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value}))


def _ensure_setting(s: Session, key: str) -> None:
    s.execute(pg_insert(Setting).values(key=key, value="").on_conflict_do_nothing(index_elements=["key"]))


def try_acquire_run_lock(stale_minutes: int = 90) -> bool:
    """Атомарно занять блокировку проверки (чтобы не было двух проверок одновременно)."""
    now = utcnow()
    stale = (now - timedelta(minutes=stale_minutes)).isoformat()
    with Session(get_engine()) as s, s.begin():
        _ensure_setting(s, "running_since")
        res = s.execute(
            update(Setting)
            .where(Setting.key == "running_since")
            .where((Setting.value == "") | (Setting.value < stale))
            .values(value=now.isoformat())
        )
        return res.rowcount == 1


def release_run_lock() -> None:
    set_setting("running_since", "")


def is_running() -> bool:
    val = get_setting("running_since", "")
    if not val:
        return False
    try:
        return datetime.fromisoformat(val) > utcnow() - timedelta(minutes=90)
    except ValueError:
        return False


def claim_daily_run(today: str) -> bool:
    """Атомарно отметить, что ежедневная проверка за сегодня запущена."""
    with Session(get_engine()) as s, s.begin():
        _ensure_setting(s, "last_auto_run_date")
        res = s.execute(
            update(Setting)
            .where(Setting.key == "last_auto_run_date", Setting.value != today)
            .values(value=today)
        )
        return res.rowcount == 1


def claim_slot(slot: str) -> bool:
    """Атомарно отметить запуск слота расписания ('YYYY-MM-DD HH:MM'); False, если уже запускался."""
    with Session(get_engine()) as s, s.begin():
        _ensure_setting(s, "last_run_slot")
        res = s.execute(
            update(Setting)
            .where(Setting.key == "last_run_slot", Setting.value < slot)
            .values(value=slot)
        )
        return res.rowcount == 1


def get_check(check_id: int) -> dict | None:
    with Session(get_engine()) as s:
        ch = s.get(Check, check_id)
        return _check_dict(ch) if ch else None


def list_checks(limit: int = 30, offset: int = 0, query: str = "") -> list[dict]:
    """Все проверки, новые сначала. query — часть ИНН или названия компании."""
    with Session(get_engine()) as s:
        q = select(Check, Company.name).outerjoin(Company, Company.inn == Check.inn)
        query = (query or "").strip()
        if query:
            if query.isdigit():
                q = q.where(Check.inn.startswith(query))
            else:
                like = f"%{query}%"
                q = q.where(Check.company_name.ilike(like) | Company.name.ilike(like))
        q = q.order_by(Check.id.desc()).limit(limit).offset(offset)
        out = []
        for ch, own_name in s.execute(q):
            d = _check_dict(ch)
            d["name"] = ch.company_name or own_name
            out.append(d)
        return out


# ---------- API-ключи внешних сервисов ----------
import hashlib as _hashlib
import secrets as _secrets


def _hash_key(key: str) -> str:
    return _hashlib.sha256(key.encode()).hexdigest()


def _key_dict(k: ApiKey) -> dict:
    return {"id": k.id, "name": k.name, "prefix": k.prefix, "daily_limit": k.daily_limit,
            "active": k.active, "created_at": k.created_at, "last_used_at": k.last_used_at}


def create_api_key(name: str, daily_limit: int = 50) -> tuple[dict, str]:
    """Создать ключ. Возвращает (данные, ключ в открытом виде — показывается один раз)."""
    raw = "sv_" + _secrets.token_urlsafe(32)
    with Session(get_engine()) as s, s.begin():
        k = ApiKey(name=name, key_hash=_hash_key(raw), prefix=raw[:10], daily_limit=daily_limit,
                   created_at=utcnow())
        s.add(k)
        s.flush()
        return _key_dict(k), raw


def list_api_keys() -> list[dict]:
    with Session(get_engine()) as s:
        return [_key_dict(k) for k in s.scalars(select(ApiKey).order_by(ApiKey.id))]


def revoke_api_key(key_id: int) -> bool:
    with Session(get_engine()) as s, s.begin():
        k = s.get(ApiKey, key_id)
        if not k or not k.active:
            return False
        k.active = False
        return True


def verify_api_key(raw: str) -> dict | None:
    with Session(get_engine()) as s, s.begin():
        k = s.scalars(select(ApiKey).where(ApiKey.key_hash == _hash_key(raw), ApiKey.active.is_(True))).first()
        if not k:
            return None
        k.last_used_at = utcnow()
        return _key_dict(k)


def count_checks_since(since: datetime, source: str | None = None) -> int:
    """Число реальных запросов к @Sveto4rus_bot (успешных или с ответом) с момента since (UTC)."""
    with Session(get_engine()) as s:
        q = select(func.count(Check.id)).where(Check.checked_at >= since, Check.color != "error")
        if source:
            q = q.where(Check.source == source)
        return int(s.scalar(q) or 0)
