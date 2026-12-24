"""Фото товара в ответе менеджера продаж (services/sales_photos)."""
from services import sales_photos as sp

PIZZA = {"name": "Маргарита", "price_cents": 900, "is_active": True,
         "attributes": {"photo": "https://cdn.example.com/m.jpg"}}
TIRAMISU = {"name": "Тирамису", "price_cents": 500, "is_active": True,
            "attributes": '{"photo": "https://cdn.example.com/t.jpg"}'}
NOPHOTO = {"name": "Капучино", "price_cents": 300, "is_active": True, "attributes": {}}


def test_ссылка_только_https():
    assert sp.clean_url("https://a.b/c.jpg") == "https://a.b/c.jpg"
    for bad in ("http://a.b/c.jpg", "javascript:alert(1)", "https://", "https://a b/c", "x" * 600):
        assert sp.clean_url(bad) == ""


def test_фото_только_по_товару_о_котором_спросил_клиент():
    prods = [PIZZA, TIRAMISU, NOPHOTO]
    out = sp.pick(prods, "сколько стоит маргарита?", "Маргарита — 9 USD, ещё есть Тирамису.",
                  lambda p: f"{p['price_cents'] // 100} USD")
    assert out == [{"url": "https://cdn.example.com/m.jpg", "caption": "Маргарита — 9 USD"}]


def test_без_фото_и_без_вопроса_ничего():
    assert sp.pick([NOPHOTO], "капучино есть?", "Капучино есть.") == []
    assert sp.pick([PIZZA], "привет", "Маргарита — наш хит.") == []
    assert sp.pick([PIZZA], "", "Маргарита") == []


def test_не_больше_двух_фото_за_ход():
    many = [dict(PIZZA, name=f"Пицца {n}") for n in ("Альфа", "Бета", "Гамма")]
    out = sp.pick(many, "альфа бета гамма", "Альфа, Бета и Гамма есть")
    assert len(out) == 2
