import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

from app import export, webapp

TOKEN = "123456:TEST-token-for-unit-tests-only"


def make_init_data(user: dict, auth_date: int | None = None, token: str = TOKEN) -> str:
    fields = {"auth_date": str(auth_date or int(time.time())), "query_id": "AAE",
              "user": json.dumps(user, separators=(",", ":"), ensure_ascii=False)}
    check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def test_init_data_valid():
    user = webapp.validate_init_data(make_init_data({"id": 42, "first_name": "Иван"}), TOKEN)
    assert user == {"id": 42, "first_name": "Иван"}


def test_init_data_rejects_tampering_and_age():
    data = make_init_data({"id": 42})
    assert webapp.validate_init_data(data.replace("42", "43"), TOKEN) is None
    assert webapp.validate_init_data(data, "999:other-token") is None
    old = make_init_data({"id": 42}, auth_date=int(time.time()) - 2 * 86400)
    assert webapp.validate_init_data(old, TOKEN) is None
    assert webapp.validate_init_data("", TOKEN) is None


def test_export_token_roundtrip(monkeypatch):
    monkeypatch.setattr(webapp.config, "BOT_TOKEN", TOKEN)
    p = webapp.ExportIn(kind="period", fmt="csv", date_from="2026-11-01", date_to="2026-11-30")
    tok = webapp.sign_export(p)
    assert webapp.verify_export(tok) == p
    assert webapp.verify_export(tok[:-1] + ("0" if tok[-1] != "0" else "1")) is None
    assert webapp.verify_export(webapp.sign_export(p, ttl=-1)) is None


def test_csv_export_has_bom_and_columns():
    rows = export.build_rows([{
        "id": 1, "inn": "7716947797", "checked_at": None, "raw_response": "Уровень риска: 🔴 3",
        "color": "red", "blacklisted": 1, "company_name": "ООО Тест", "source": "scheduled", "run_id": 1,
    }], names={}, with_changes=False)
    data = export.to_csv(rows).decode("utf-8")
    assert data.startswith("﻿№;ИНН;Название")
    assert "7716947797;ООО Тест;Красный;НАЙДЕНА" in data
    assert export.to_xlsx(rows, "Тест")[:2] == b"PK"
