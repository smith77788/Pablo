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


def test_формат_снимка_по_байтам():
    assert sp.sniff(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert sp.sniff(b"\x89PNG\r\n\x1a\nrest") == "image/png"
    assert sp.sniff(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert sp.sniff(b"<html>") == "" and sp.sniff(b"") == ""


def test_загруженное_фото_уходит_файлом():
    up = {"id": 9, "name": "Маргарита", "price_cents": 900, "is_active": True,
          "attributes": {"photo": "upload"}}
    out = sp.pick([up], "маргарита есть?", "Маргарита есть.")
    assert out == [{"caption": "Маргарита", "product_id": 9}]


def test_загрузка_проверяет_формат_размер_и_владельца():
    import asyncio

    class Conn:
        def __init__(self, own):
            self.own, self.saved = own, []

        def transaction(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def fetchval(self, q, *a):
            assert "owner_id=$2" in q
            return a[0] if self.own else None

        async def execute(self, q, *a):
            self.saved.append(a)

    class Pool:
        def __init__(self, own):
            self.conn = Conn(own)

        def acquire(self):
            return self.conn

    run = asyncio.new_event_loop().run_until_complete
    jpg = b"\xff\xd8\xff" + b"0" * 10
    assert run(sp.save_upload(Pool(True), 9, 7, b"GIF89a")) .startswith("Нужен снимок")
    assert run(sp.save_upload(Pool(True), 9, 7, b"\xff\xd8\xff" + b"0" * sp.MAX_UPLOAD)) == "Фото больше 5 МБ"
    p = Pool(False)
    assert run(sp.save_upload(p, 9, 8, jpg)) == "Товар не найден" and p.conn.saved == []
    p = Pool(True)
    assert run(sp.save_upload(p, 9, 7, jpg)) == "" and p.conn.saved[0][2] == "image/jpeg"
