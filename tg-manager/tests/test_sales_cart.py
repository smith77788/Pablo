"""Корзина продавца: количество, варианты, скидка, доставка, склад, отмена.

Каждый случай здесь — ошибка, которая стоила бы владельцу денег: телефон в
роли количества, потерянная скидка, проданный дважды последний товар.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

from services import bot_sales_persona as bsp
from services import sales_cart as sc
from services import sales_orders as so

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pg = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

MENU = [
    {"name": "Пицца Маргарита", "price_cents": 50000,
     "variants": [{"name": "30 см", "price_cents": 50000}, {"name": "40 см", "price_cents": 80000}]},
    {"name": "Кола", "price_cents": 10000},
    {"name": "Чай", "price_cents": 100, "unit": "г"},
]


def _lines(text):
    return [(i["name"], i["qty"], i["price_cents"]) for i in bsp.match_order_items(text, MENU)[0]]


@pytest.mark.parametrize("text,want", [
    ("закажу маргариту 89001234567", [("Пицца Маргарита", 1, 50000)]),
    ("закажу маргариту, +79001234567", [("Пицца Маргарита", 1, 50000)]),
    ("закажу маргариту 8 900 123 45 67", [("Пицца Маргарита", 1, 50000)]),
    ("кола 250 мл", [("Кола", 1, 10000)]),
    ("маргариту за 500 рублей", [("Пицца Маргарита", 1, 50000)]),
    ("маргариту на 19:30", [("Пицца Маргарита", 1, 50000)]),
    ("маргариту и 3 колы", [("Пицца Маргарита", 1, 50000), ("Кола", 3, 10000)]),
    ("2 большие маргариты", [("Пицца Маргарита", 2, 50000)]),
    ("маргарита x3", [("Пицца Маргарита", 3, 50000)]),
    ("кола 3 шт", [("Кола", 3, 10000)]),
    ("чай 50 г", [("Чай", 50, 100)]),
])
def test_количество_это_только_количество(text, want):
    assert _lines(text) == want


def test_вариант_считается_по_своей_цене():
    assert _lines("2 маргариты 40 см") == [("Пицца Маргарита (40 см)", 2, 80000)]
    acts = bsp.validate_actions({"заказ": [{"товар": "Пицца Маргарита", "вариант": "40 см", "кол": 1}]}, MENU)
    assert acts["items"][0]["price_cents"] == 80000 and acts["items"][0]["product"] == "Пицца Маргарита"


def test_название_внутри_чужого_слова_не_товар():
    assert _lines("закажу случайно маргариту") == [("Пицца Маргарита", 1, 50000)]


def test_убрать_и_не_надо():
    assert _lines("не надо колу, закажу маргариту") == [("Пицца Маргарита", 1, 50000)]
    assert _lines("маргариту без колы") == [("Пицца Маргарита", 1, 50000)]
    cart = [{"name": "Кола", "qty": 3, "price_cents": 10000}]
    drop = [x for x in sc.parse("уберите одну колу", MENU) if x["remove"]]
    assert sc.remove(cart, drop)[0]["qty"] == 2
    assert sc.remove(cart, [x for x in sc.parse("уберите колу", MENU) if x["remove"]]) == []


def test_ещё_прибавляет_а_простое_упоминание_не_сбрасывает():
    cart = [{"name": "Кола", "qty": 3, "price_cents": 10000}]
    assert sc.merge(cart, bsp.match_order_items("ещё две колы", MENU)[0])[0][0]["qty"] == 5
    assert sc.merge(cart, bsp.match_order_items("колу на Мира 10", MENU)[0])[0][0]["qty"] == 3
    assert sc.merge(cart, bsp.match_order_items("4 колы", MENU)[0])[0][0]["qty"] == 4


@pytest.mark.parametrize("text,want", [
    ("отмените заказ", True), ("отмените, пожалуйста, мой заказ", True), ("заказ не нужен", True),
    ("не отменяйте заказ", False), ("можно отменить заказ?", False),
    ("если отменю заказ, деньги вернут", False)])
def test_отмена(text, want):
    assert sc.wants_cancel(text) is want


def test_заберу_и_не_беру_это_не_заказ():
    for t in ("уберу", "заберу сам", "не беру"):
        assert not bsp.detect_actions(t, {})["order_intent"], t
    assert bsp.detect_actions("беру две", {})["order_intent"]


def test_сумма_скидка_порог_и_доставка():
    items = [{"name": "Кола", "qty": 10, "price_cents": 10000}]
    promo, ship = {"percent": 10, "min_total_cents": 50000}, {"name": "Курьер", "price_cents": 30000}
    assert sc.totals(items, {}, promo=promo, delivery=ship) == {
        "goods": 100000, "discount": 10000, "wallet": 0, "delivery": 30000, "total": 120000}
    assert sc.totals(items, {"free_delivery_threshold": 90000}, promo=promo, delivery=ship)["delivery"] == 0
    assert sc.totals(items[:0] + [{**items[0], "qty": 4}], {}, promo=promo)["discount"] == 0


def test_не_продаём_больше_чем_есть():
    items, notes = sc.fit_stock([{"name": "Кола", "qty": 5}], [{"name": "Кола", "stock_qty": 2}])
    assert items[0]["qty"] == 2 and "только 2" in notes[0]
    assert sc.fit_stock([{"name": "Кола", "qty": 5}], [{"name": "Кола", "stock_qty": 0}],
                        {"Кола": 5})[1] == [], "своё, уже снятое со склада, заказ держит"


def test_способ_доставки():
    ways = [{"name": "Курьер", "price_cents": 30000}, {"name": "Самовывоз", "price_cents": 0}]
    assert sc.choose_delivery(ways, "давайте курьером", {})["name"] == "Курьер"
    assert sc.choose_delivery(ways, "я сам заберу", {})["name"] == "Самовывоз"
    assert sc.choose_delivery(ways, "хорошо", {}) is None
    assert sc.choose_delivery(ways, "хорошо", {sc.DELIVERY_KEY: {"name": "Курьер"}})["name"] == "Курьер"


# ── Весь ход на настоящей базе ───────────────────────────────────────────────
OWN, BOT = 990_777_001, 990_777_101


def _shop(monkeypatch, body, **persona):
    import asyncpg

    async def _silent(persona, messages):
        return "Хорошо!", {"providers": ["x"], "provider": "x", "model": "m",
                           "errors": [], "latency_ms": 1}
    from services import ai_gateway as local_gateway
    monkeypatch.setattr(local_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(bsp, "_run_completion", _silent)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def clean():
            for t in ("bot_sales_orders", "bot_sales_dialogs", "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWN)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT)
        try:
            with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                   "schema_v540_sales_cart.sql"), encoding="utf-8") as f:
                await pool.execute(f.read())
            await clean()
            await pool.execute("INSERT INTO managed_bots(token, bot_id, username, added_by, is_active) "
                               "VALUES('t-cart', $1, 'cart_bot', $2, TRUE)", BOT, OWN)
            p = await bsp.create_persona(pool, OWN, "Ника", currency="RUB", **persona)
            await bsp.assign_to_bot(pool, p["id"], OWN, BOT)

            async def say(text, chat=7):
                return await bsp.handle_incoming(pool, BOT, OWN, chat, text, name="Ира")

            async def order(chat=7):
                r = await pool.fetchrow("SELECT * FROM bot_sales_orders WHERE bot_id=$1 AND "
                                        "customer_chat_id=$2 ORDER BY id DESC LIMIT 1", BOT, chat)
                d = dict(r)
                d["items"] = {i["name"]: i["qty"] for i in json.loads(d["items"])}
                return d
            await body(pool, p, say, order)
            await clean()
        finally:
            await pool.close()
    asyncio.new_event_loop().run_until_complete(go())


@pg
def test_скидка_переживает_новый_товар_и_склад_следует_за_заказом(monkeypatch):
    async def body(pool, p, say, order):
        await bsp.add_product(pool, p["id"], OWN, "Кола", price_cents=10000, stock_qty=5)
        await bsp.add_product(pool, p["id"], OWN, "Торт", price_cents=100000)
        await bsp.add_promo(pool, p["id"], OWN, "OSEN10", 10)
        await say("закажу торт, промокод OSEN10")
        assert (await order())["total_cents"] == 90000
        await say("ещё две колы")
        o = await order()
        assert o["items"] == {"Торт": 1, "Кола": 2}
        assert (o["total_cents"], o["discount_cents"]) == (108000, 12000), "скидка на весь заказ"

        async def left():
            return await pool.fetchval("SELECT stock_qty FROM bot_sales_products WHERE persona_id=$1 "
                                       "AND name='Кола'", p["id"])
        assert await left() == 5, "черновик товар не держит"
        r = await say("+79001234567")
        assert r["order_confirmed"] and "Итого: 1080.00 RUB" in r["reply"]
        assert await left() == 3
        r = await say("уберите одну колу")
        assert r["order_changed"] and not r["order_confirmed"] and "Кола ×1" in r["order_summary"]
        assert await left() == 4
        r = await say("отмените заказ")
        assert r["order_cancelled"] and (await order())["status"] == "cancelled"
        assert await left() == 5
    _shop(monkeypatch, body)


@pg
def test_минимум_доставка_и_оплаченный_заказ(monkeypatch):
    async def body(pool, p, say, order):
        await bsp.add_product(pool, p["id"], OWN, "Кола", price_cents=10000)
        await bsp.add_delivery(pool, p["id"], OWN, "Курьер", price_cents=30000)
        await bsp.add_delivery(pool, p["id"], OWN, "Самовывоз")
        r = await say("закажу колу, заберу самовывозом, +79001234567")
        assert not r["order_confirmed"] and "не хватает 100.00 RUB" in r["reply"]
        r = await say("ещё одну колу")
        assert r["order_confirmed"], "самовывозу адрес не нужен"
        assert (await order())["total_cents"] == 20000
        # Оплаченный заказ закрыт: новый товар — новый заказ.
        first = (await order())["id"]
        await pool.execute("UPDATE bot_sales_orders SET paid_at=now() WHERE id=$1", first)
        await say("закажу 3 колы")
        o = await order()
        assert o["id"] != first and o["items"] == {"Кола": 3} and o["status"] == "new"
        assert json.loads(await pool.fetchval("SELECT items FROM bot_sales_orders WHERE id=$1",
                                              first))[0]["qty"] == 2
        # Способ не выбран: спросили один раз, платная доставка — в сумме.
        await say("закажу 5 кол, Мира 10", chat=8)
        await pool.execute("UPDATE bot_sales_orders SET contact='{\"address\": \"Мира 10\"}' "
                           "WHERE bot_id=$1 AND customer_chat_id=8", BOT)
        r = await say("+79001234568", chat=8)
        assert "Как удобнее получить заказ?" in r["reply"] and not r["order_confirmed"]
        r = await say("курьером", chat=8)
        assert r["order_confirmed"] and (await order(8))["total_cents"] == 50000 + 30000
    _shop(monkeypatch, body, min_order_total=20000)


@pg
def test_лимит_сообщений_не_теряет_короткие_реплики(monkeypatch):
    bsp._client_msgs.clear()

    async def body(pool, p, say, order):
        assert (await say("Привет"))["reply"]
        assert (await say("сколько стоит кола?"))["reply"], "вторая реплика подряд — не флуд"
        r = await say("ау")
        assert r["throttled"]
        hist = json.loads(await pool.fetchval(
            "SELECT history FROM bot_sales_dialogs WHERE bot_id=$1 AND customer_chat_id=7", BOT))
        assert hist[-1] == {"role": "user", "content": "ау"}, "сверх лимита — но в истории"
    _shop(monkeypatch, body, rate_limit_per_min=2)


@pg
def test_дожим_не_пишет_тем_кто_купил(monkeypatch):
    async def body(pool, p, say, order):
        await bsp.add_product(pool, p["id"], OWN, "Кола", price_cents=10000)
        await say("закажу колу +79001234567", chat=7)
        await say("просто смотрю", chat=8)
        await pool.execute("UPDATE bot_sales_dialogs SET last_at=now() - interval '3 hours' "
                           "WHERE bot_id=$1", BOT)
        mine = [d for d in await bsp.list_followup_due(pool) if d["bot_id"] == BOT]
        assert [d["customer_chat_id"] for d in mine] == [8]
        assert await bsp.mark_followup_sent(pool, mine[0]["dialog_id"])
        assert not await bsp.mark_followup_sent(pool, mine[0]["dialog_id"]), "второй раз не занять"
    _shop(monkeypatch, body, followup_enabled=True, followup_message="Помочь с выбором?",
          followup_delay_min=60)


@pg
def test_заказ_с_аккаунта_сообщает_клиенту_о_статусе(monkeypatch):
    from services import bot_api, sales_desk
    sent = []

    async def _call(http, token, method, **kw):
        sent.append((token, kw))
        return {"ok": True}

    async def _route(pool, owner, acc):
        return {"connection_id": f"c{acc}"}
    monkeypatch.setattr(bot_api, "_call", _call)
    monkeypatch.setattr(sales_desk, "account_reply_route", _route)
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "main")

    async def body(pool, p, say, order):
        o = {"id": 5, "bot_id": -77, "owner_id": OWN, "customer_chat_id": 9, "status": "shipping"}
        assert await so.notify_customer(pool, None, o)
        assert sent[0][0] == "main" and sent[0][1]["business_connection_id"] == "c77"
    _shop(monkeypatch, body)


@pg
def test_чек_и_голосовое_доходят_до_человека_а_клиент_слышит_ответ(monkeypatch):
    from services import bot_api, sales_desk, sales_media
    replies, staff = [], []

    async def _send(http, token, chat, text, **kw):
        replies.append(text)
        return True, None

    async def _staff(pool, http, **kw):
        staff.append(kw)
        return 1

    async def _copy(*a):
        return True
    monkeypatch.setattr(bot_api, "send_message", _send)
    monkeypatch.setattr(sales_desk, "notify_staff", _staff)
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "main")
    monkeypatch.setattr(sales_media, "_copy_to", _copy)

    async def body(pool, p, say, order):
        async def got(chat=7, **m):
            msg = {"chat": {"type": "private"}, "from": {"id": chat}, **m}
            return await sales_media.intake(pool, None, "t", BOT, OWN, chat, msg, {})
        await bsp.add_product(pool, p["id"], OWN, "Кола", price_cents=10000)
        await say("закажу колу +79001234567")
        photo = [{"file_id": "a", "file_size": 1}]
        assert await got(photo=photo) == ""
        assert "проверку оплаты" in replies[-1] and "чек по заказу" in staff[-1]["summary"]
        await got(photo=photo)
        assert len(replies) == 1 and len(staff) == 2, "альбом: файлы все, ответ один"
        await got(voice={"file_id": "v"})
        assert "Сообщил коллеге" in replies[-1] and "не расслышал" not in replies[-1]
        assert await got(contact={"phone_number": "79001112233", "user_id": 7}) == "Мой телефон: +79001112233"
        assert await got(contact={"phone_number": "79001112233", "user_id": 99}) == "", "чужая визитка"
    _shop(monkeypatch, body)
