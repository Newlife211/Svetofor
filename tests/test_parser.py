from app.parser import parse_inn_list, parse_response
from app import reporter

GREEN = ("✅ ИНН: 782615636316 ИП Арсеньев Александр Геннадьевич\n"
         "В черных списках ЦБ, ЗСК, 115 и 764-П (экс 550п, 639п) не найдено!")


def test_green_response():
    r = parse_response(GREEN, "782615636316")
    assert r == {"color": "green", "blacklisted": 0,
                 "company_name": "ИП Арсеньев Александр Геннадьевич"}


def test_blacklisted_response():
    txt = "🔴 ИНН: 7716947797 ООО Аксиома\nВ черных списках ЦБ найдено!"
    r = parse_response(txt, "7716947797")
    assert r["color"] == "red" and r["blacklisted"] == 1 and r["company_name"] == "ООО Аксиома"


def test_mixed_found():
    txt = "🟡 ИНН: 7716947797 ООО А\nВ списке 764-П найдена. В списках ЗСК не найдено."
    r = parse_response(txt, "7716947797")
    assert r["color"] == "yellow" and r["blacklisted"] == 1


def test_inn_list_formats():
    text = ("11. ООО «Аксиома»\nИНН 7716947797\n🟡 Желтый с типологией\n\n"
            "ИП (Уважаемые предприниматели)\n1. ИП Арсеньев А.Г.\nИНН 782615636316\n🟢 Зеленый\n"
            "9724148833 ООО Цумада\n7734454730")
    assert parse_inn_list(text) == [
        ("7716947797", "ООО «Аксиома»"),
        ("782615636316", "ИП Арсеньев А.Г"),
        ("9724148833", "ООО Цумада"),
        ("7734454730", None),
    ]


def test_changes():
    prev = {"color": "green", "blacklisted": 0, "raw_response": "a"}
    cur = {"color": "yellow", "blacklisted": 1, "raw_response": "b"}
    ch = reporter.compute_changes(cur, prev)
    assert any("Цвет изменился" in c for c in ch) and any("чёрных списках" in c for c in ch)
    assert reporter.compute_changes(prev, dict(prev)) == ["Нет изменений"]
    assert reporter.compute_changes(prev, None) == ["🆕 Первая проверка"]


NEW_FMT = """Запрос: 9707039383
Актуальное название компании: ООО ПРОПЕРСОНАЛ

🚦 ЗСК:
Текущее состояние
Уровень риска: 🟢 1 – компания находится в ЗЕЛЕНОЙ зоне

Запрос: 9707039383

⛔️ 115/550:
🔸 ИНН: 9707039383
Код отказа: 08 - Отказано в проведении операции клиента
Дата отказа: 22.10.2026

‼️ По компаниям, аффилированным с ООО ПРОПЕРСОНАЛ ИНН 9707039383 обнаружены риски."""


def test_new_format_color_from_risk_line():
    from app.parser import parse_response
    r = parse_response(NEW_FMT, "9707039383")
    assert r["color"] == "green"
    assert r["blacklisted"] == 1
    assert r["company_name"] == "ООО ПРОПЕРСОНАЛ"


def test_new_format_yellow_clean():
    from app.parser import parse_response
    t = "Запрос: 1234567890\nАктуальное название компании: ООО Х\n\nУровень риска: 🟡 1 – компания находится в ЖЕЛТОЙ зоне"
    r = parse_response(t, "1234567890")
    assert r["color"] == "yellow" and r["blacklisted"] == 0


def test_history_ignored():
    from app.parser import parse_response
    t = ("Запрос: 1234567890\nАктуальное название компании: ООО Х\n🚦 ЗСК:\nТекущее состояние\n"
         "Уровень риска: 🟡 1 – ЖЕЛТОЙ зоне\n\n⌛️ История\nУровень риска: 🔴 КРАСНОЙ зоне")
    assert parse_response(t, "1234567890")["color"] == "yellow"
