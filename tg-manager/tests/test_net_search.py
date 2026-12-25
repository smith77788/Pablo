"""Покупки из любого чата (services/net_search)."""
from services import net_search as ns


def test_запрос_разбирается():
    q = ns.parse("@infragram_bot ищу пуховик до 5 000 Киев")
    assert q["max_price"] == 5000
    assert q["words"] == ["пуховик", "киев"]


def test_без_цены_и_мусора():
    q = ns.parse("@bot подскажите кто продаёт свечи ручной работы")
    assert q["max_price"] is None
    assert "свечи" in q["words"] and "подскажите" not in q["words"]


def test_основа_слова():
    assert ns.stem("пуховики").startswith("пухов")
    assert "пуховик".startswith(ns.stem("пуховики"))


def test_ответ_с_кнопками_к_менеджеру():
    items = [{"id": 7, "name": "Пуховик зимний", "price_cents": 450000, "currency": "UAH",
              "shop": "Тёплый дом", "bot_username": "warm_bot", "city": "Киев"}]
    text, rows = ns.render({"words": ["пуховик"], "max_price": 5000}, items, "infragram_bot")
    assert "Пуховик зимний" in text and "Тёплый дом" in text
    assert rows[0][0]["url"] == "https://t.me/warm_bot?start=net7"


def test_пусто_зовёт_продавцов():
    text, rows = ns.render({"words": ["единорог"], "max_price": None}, [], "infragram_bot")
    assert rows == [] and "start=seller" in text


def test_имя_товара_экранируется():
    items = [{"id": 1, "name": "<script>", "price_cents": 100, "currency": "USD",
              "shop": "S", "bot_username": "b", "city": ""}]
    text, _ = ns.render({"words": ["x"], "max_price": None}, items, "m")
    assert "<script>" not in text


def test_сравнение_по_цене_с_разницей_и_проверенностью():
    q = ns.parse("@bot сравни пуховик")
    assert ns.wants_compare("@bot сравни пуховик") and q["words"] == ["пуховик"]
    items = [{"id": 1, "owner_id": 10, "name": "Пуховик А", "price_cents": 500000,
              "currency": "UAH", "shop": "Дом", "city": "Киев"},
             {"id": 2, "owner_id": 20, "name": "Пуховик Б", "price_cents": 400000,
              "currency": "UAH", "shop": "Склад", "city": ""}]
    t = ns.compare_text(q, items, {20: 37})
    assert t.index("Пуховик Б") < t.index("Пуховик А")
    assert "дешевле всех" in t and "+25%" in t
    assert "✅ 37 выполненных заказов" in t and "история не открыта" in t


def test_без_сравни_обычный_поиск():
    assert not ns.wants_compare("@bot пуховик до 5000")
