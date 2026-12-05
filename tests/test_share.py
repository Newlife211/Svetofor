from datetime import datetime

from app import share

CHECK = {
    "id": 42, "inn": "6230087857", "checked_at": datetime(2026, 12, 5, 8, 19),
    "color": "yellow", "blacklisted": 1, "company_name": "ООО ПРОФИТ 62", "source": "app", "run_id": None,
    "raw_response": "Запрос: 6230087857\nУровень риска: 🟡 1 – компания находится в ЖЕЛТОЙ зоне\n"
                    "Главный риск: 8.01 Подозрительные операции\n⛔️ 115/550:\n"
                    "🔸 ИНН: 6230087857\nКод отказа: 08 - Отказано\nДата отказа: 22.11.2026\n"
                    "🔸 ИНН: 6230087857\nКод отказа: 08 - Отказано\nДата отказа: 02.10.2026\n<script>x</script>",
}


def test_token_roundtrip(monkeypatch):
    store = {}
    monkeypatch.setattr(share.db, "get_setting", lambda k, d="": store.get(k, d))
    monkeypatch.setattr(share.db, "set_setting", lambda k, v: store.__setitem__(k, v))
    tok = share.make_token(42)
    assert share.parse_token(tok) == 42
    assert share.parse_token("43-" + tok.split("-", 1)[1]) is None
    assert share.parse_token("garbage") is None
    store["share_secret"] = "other"  # смена секрета отзывает все ссылки
    assert share.parse_token(tok) is None


def test_share_text_has_report_and_service_links():
    text = share.share_text(CHECK, "https://x/r/42-abc", "https://t.me/svetofor_bot")
    assert "ООО ПРОФИТ 62 (ИНН 6230087857)" in text
    assert "🟡 Жёлтый" in text and "⛔ НАЙДЕНА (отказов: 2)" in text
    assert "https://x/r/42-abc" in text and "https://t.me/svetofor_bot" in text


def test_page_escapes_and_links_service():
    html = share.render_page(CHECK, "https://t.me/svetofor_bot")
    assert "<script>x</script>" not in html and "&lt;script&gt;" in html
    assert 'href="https://t.me/svetofor_bot"' in html
    assert "noindex" in html and "ВНИМАНИЕ!" in html and "22.11.2026" in html
