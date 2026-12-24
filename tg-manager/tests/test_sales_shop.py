"""Магазин внутри Infragram (services/sales_shop): от @канала до заказа у продавца.

Сверяется путь первого дня: из постов получаются товары с верной ценой, покупатель
заказывает без бота продавца и без ИИ, продавец отвечает из уведомления, канал ведёт
магазин дальше сам, а чужой канал не выдаётся за подтверждённый.
"""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest

from services import sales_catalog as cat
from services import sales_points, sales_shop as sh

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pg = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
OWN, BUYER, OTHER = 990_745_001, 990_745_101, 990_745_102


def _post(n, text, quote=""):
    q = f'<div class="tgme_widget_message_text js-message_reply_text">{quote}</div>' if quote else ""
    return (f'<div class="tgme_widget_message js-widget_message" data-post="cakes/{n}">{q}'
            f'<div class="tgme_widget_message_text js-message_text" dir="auto">{text}</div></div>')


def _page(*posts):
    return ('<meta property="og:title" content="Торты &amp; Ко"><meta property="og:description" content="Печём дома">'
            + "".join(posts))


def _lines(*lines):
    return {"id": 1, "ref": "cakes/1", "lines": list(lines)}


# ── Разбор постов ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("line,cents,cur", [
    ("Цена: 1 500 ₽", 150000, "RUB"), ("1.500 руб.", 150000, "RUB"), ("450р.", 45000, "RUB"),
    ("$25", 2500, "USD"), ("12,50 €", 1250, "EUR"), ("5к руб", 500000, "RUB"), ("цена 990", 99000, ""),
    ("Было 1500 ₽, стало 1200 ₽", 120000, "RUB"), ("250 грн", 25000, "UAH"), ("15 000 тг", 1500000, "KZT"),
])
def test_цена_узнаётся(line, cents, cur):
    assert cat.price_in(line)[:2] == (cents, cur)


@pytest.mark.parametrize("line", [
    "Доставка 300 ₽", "Скидка 500 руб на всё", "Предоплата 1000 ₽", "Звоните 8 900 123 45 67", "Размеры 42-48",
    "Нас уже 1500 подписчиков", "Диаметр 25 см"])
def test_не_цена(line):
    assert cat.price_in(line) is None


def test_пост_с_описанием_один_товар():
    g, = cat.from_post(_lines("🎂 Торт «Медовик»", "Вес 1,5 кг, на 8 человек", "Цена: 1500 ₽", "Доставка 300 ₽", "#торты"))
    assert (g["name"], g["price_cents"], g["sold"]) == ("Торт «Медовик»", 150000, False)
    assert "на 8 человек" in g["description"]


def test_пост_прайс_и_продано():
    rows = cat.from_post(_lines("Наше меню:", "Капучино — 250 ₽", "Латте — 280 ₽ (нет в наличии)", "Размер L + 50 ₽"))
    assert [(r["name"], r["sold"]) for r in rows] == [("Капучино", False), ("Латте", True)]
    assert cat.from_post(_lines("ПРОДАНО!", "Куртка зимняя", "3000 руб"))[0] == {
        "name": "Куртка зимняя", "price_cents": 300000, "currency": "RUB", "description": "ПРОДАНО!",
        "ref": "cakes/1", "sold": True}
    assert cat.from_post(_lines("С праздником, друзья!")) == []


def test_страница_канала():
    body = _page(_post(3, "Эклер<br/>90 ₽", quote="Старый товар 5 ₽"), _post(4, "<b>Эклер</b><br/><s>120 ₽</s> 100 ₽"))
    items = cat.posts(body)
    assert [p["lines"] for p in items] == [["Эклер", "90 ₽"], ["Эклер", "120 ₽ 100 ₽"]] or items[1]["lines"][1].split() == ["100", "₽"]
    assert cat.about(body) == {"title": "Торты & Ко", "about": "Печём дома"}
    goods = cat.collect(items)
    assert [(g["name"], g["price_cents"], g["ref"]) for g in goods] == [("Эклер", 10000, "cakes/4")], "свежий пост главнее"


def test_модель_не_придумывает_цен():
    src = "Торт стоит полторы тысячи, точнее 1500. Эклеры по 90."
    got = cat.confirmed("Торт — 1500\nЭклер — 90\nПирог — 700", src)
    assert [g["name"] for g in got] == ["Торт", "Эклер"]


def test_прайс_текстом():
    assert [(g["name"], g["price_cents"]) for g in cat.from_text("Торт медовик 1500\nЭклер — 90 ₽")] == [
        ("Торт медовик", 150000), ("Эклер", 9000)]


def test_ссылка_на_канал():
    for s in ("@cakes", "https://t.me/cakes", "t.me/s/cakes", "https://t.me/cakes/15?single"):
        assert sh.channel_of(s) == "cakes", s
    assert sh.channel_of("Торт 1500") is None and sh.channel_of("https://example.com/cakes") is None


def test_канал_не_перебивает_владельца():
    def p(i, name, price, active=True, **a):
        return {"id": i, "name": name, "price_cents": price, "is_active": active, "attributes": a}

    def g(name, price, ref, sold=False):
        return {"name": name, "price_cents": price, "ref": ref, "sold": sold, "currency": "", "description": ""}
    have = [p(1, "Торт", 1500, post="c/1", src_price=1500), p(2, "Эклер", 120, post="c/2", src_price=90),
            p(3, "Пирог", 700, active=False, post="c/3", src_price=700),
            p(4, "Кекс", 50, active=False, post="c/4", src_price=50, sold=True)]
    todo = sh.plan_sync(have, [g("Торт", 1700, "c/1"), g("Эклер", 95, "c/2"), g("Пирог", 700, "c/3"),
                               g("Кекс", 50, "c/4"), g("Новинка", 10, "c/5"), g("Старьё", 10, "c/6", sold=True)])
    assert [(x[0]["id"], x[1]) for x in todo["price"]] == [(1, 1700)], "цену, исправленную владельцем, не трогаем"
    assert [x["name"] for x in todo["add"]] == ["Новинка"]
    assert [x[0]["id"] for x in todo["show"]] == [4], "спрятанное владельцем не возвращаем"


# ── Живая база ───────────────────────────────────────────────────────────────

PAGE_1 = _page(_post(1, "Торт «Медовик»<br/>Цена 1500 ₽"), _post(2, "Эклер<br/>90 ₽"), _post(3, "Всем привет!"))


def _run(scenario, monkeypatch, page=PAGE_1):
    from services import bg_tasks, bot_api, sales_desk, sales_group, sales_source
    box = {"page": page, "sent": []}

    async def get(url):
        return ("" if "before=" in url else box["page"]), url

    async def call(http, token, method, **kw):
        box["sent"].append({"token": token, **kw})
        return {"ok": True, "result": {"message_id": 7000 + len(box["sent"])}}

    async def send(http, token, chat_id, text, **kw):
        await call(http, token, "sendMessage", chat_id=chat_id, text=text, **kw)
        return True, None
    monkeypatch.setattr(sales_source, "get", get)
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "main-token")
    monkeypatch.setattr(sales_group, "main_bot_username", lambda: "infra_bot")
    monkeypatch.setattr(bot_api, "_call", call)
    monkeypatch.setattr(bot_api, "send_message", send)
    monkeypatch.setattr(bg_tasks, "spawn", lambda coro, **kw: coro.close())

    async def go():
        import asyncpg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)

        async def clean():
            for t in ("bot_sales_orders", "bot_sales_dialogs", "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWN)
            await pool.execute("DELETE FROM sales_shop_notes WHERE person_id=$1", OWN)
        try:
            await clean()
            await scenario(pool, box)
        finally:
            await clean()
            await pool.close()
    asyncio.run(go())


BUY = {"id": BUYER, "username": "anna", "first_name": "Анна"}


@pg
def test_от_канала_до_заказа_без_бота_и_без_ии(monkeypatch):
    from services import bot_sales_persona as bsp
    from services import sales_desk, sales_orders

    async def boom(*a, **k):
        raise AssertionError("заказ кнопками не должен звать модель")

    async def go(pool, box):
        monkeypatch.setattr(bsp, "generate_reply", boom)
        shop = await sh.from_channel(pool, OWN, "cakes")
        assert shop["title"] == "Торты & Ко" and shop["persona"]["currency"] == "RUB" and not shop["channel_ok"]
        items = await sh.goods(pool, shop)
        assert [(p["name"], p["price_cents"]) for p in items] == [("Эклер", 9000), ("Торт «Медовик»", 150000)]
        text, rows = sh.front(shop, items)
        assert "не подтвердил" in text and f"sh:p:{shop['token']}:{items[0]['id']}" == rows[0][0]["callback"]
        assert f"start=s-{shop['token']}" in sh.ready_text(shop, items)
        first = await sh.buy(pool, shop, BUY, items[1]["id"])
        assert first["ask_phone"] and not first["order_confirmed"]
        res = await sh.say(pool, shop, BUY, "Мой телефон: +79001234567")
        assert res["order_confirmed"] and "1500" in res["reply"].replace(" ", "")
        await sh.after(pool, None, shop, BUY, "", res)
        note = next(m for m in box["sent"] if m["chat_id"] == OWN)
        assert "Новый заказ" in note["text"] and "Торты" in note["text"] and "79001234567" in note["text"]
        # Продавец отвечает на уведомление — ответ уходит покупателю из того же бота.
        mid = await pool.fetchval("SELECT message_id FROM sales_shop_notes WHERE person_id=$1", OWN)
        target = await sh.note_target(pool, OWN, mid)
        assert target["customer_chat_id"] == BUYER and target["owner_id"] == OWN
        assert await sh.note_target(pool, OTHER, mid) is None
        assert await sales_desk.deliver_staff_text(pool, None, None, OWN, target["bot_id"], BUYER, "Испечём к пяти") is None
        assert box["sent"][-1]["chat_id"] == BUYER and box["sent"][-1]["token"] == "main-token"
        # Статус заказа доходит до покупателя, чужой его не меняет.
        assert await sales_orders.set_status(pool, None, OTHER, res["order_id"], "shipping") is None
        assert (await sales_orders.set_status(pool, None, OWN, res["order_id"], "shipping"))["customer_notified"]
        # Повтор: телефон уже известен, остаётся одно нажатие.
        await sales_orders.set_status(pool, None, OWN, res["order_id"], "done")
        await sales_desk.return_to_bot(pool, OWN, shop["bot_id"], BUYER)
        again = await sh.repeat(pool, shop, BUY)
        assert again["ask_confirm"] and "Медовик" in again["reply"]
        assert (await sh.confirm(pool, shop, BUY))["order_confirmed"]
        more = await sh.buy(pool, shop, BUY, items[0]["id"])
        assert more["ask_confirm"] and "79001234567" in more["reply"]
        assert (await sh.orders_text(pool, shop, OTHER))[1] is False
    _run(go, monkeypatch)


@pg
def test_канал_ведёт_магазин_и_подтверждается_ссылкой(monkeypatch):
    async def go(pool, box):
        shop = await sh.from_channel(pool, OWN, "cakes")
        await pool.execute("UPDATE sales_shops SET next_sync_at=now() WHERE persona_id=$1", shop["persona_id"])
        box["page"] = _page(_post(1, "Торт «Медовик»<br/>Цена 1700 ₽"), _post(2, "ПРОДАНО<br/>Эклер<br/>90 ₽"),
                            _post(5, "Пирог<br/>800 ₽"), _post(6, f'<a href="https://t.me/infra_bot?start=s-{shop["token"]}">магазин</a>'))
        assert await sh.run_sweep(pool, None) == 1
        shop = await sh.by_token(pool, shop["token"])
        assert {p["name"]: p["price_cents"] for p in await sh.goods(pool, shop)} == {"Торт «Медовик»": 170000, "Пирог": 80000}
        assert shop["channel_ok"] and "не подтвердил" not in sh.front(shop, [])[0]
        assert any("подтверждён" in m["text"] and m["chat_id"] == OWN for m in box["sent"])
        assert await sh.run_sweep(pool, None) == 0, "следующая проверка не раньше срока"
        assert (await sh.from_channel(pool, OWN, "Cakes"))["token"] == shop["token"], "второго магазина по каналу нет"
    _run(go, monkeypatch)


@pg
def test_прайс_текстом_правка_и_пустой_ввод(monkeypatch):
    from services import ai_gateway

    async def silent(*a, **k):
        return ai_gateway.AiReply()
    monkeypatch.setattr(ai_gateway, "chat", silent)

    async def go(pool, box):
        with pytest.raises(sh.ShopError):
            await sh.from_text(pool, OWN, "просто продаю хорошие вещи всем друзьям", "Лавка")
        assert await sh.of_owner(pool, OWN) == []
        shop = await sh.from_text(pool, OWN, "Мёд 500\nВоск 200", "Лавка")
        res = await sh.add_goods(pool, shop, "Мёд 550\nСвечи 100")
        assert (res["added"], res["updated"]) == (1, 1)
        items = await sh.goods(pool, shop)
        await sh.toggle(pool, shop, items[0]["id"])
        assert len(await sh.goods(pool, shop)) == 2
        assert (await sh.of_owner(pool, OWN))[0]["goods"] == 2
        art = await sh.inline_article(pool, f"shop-{shop['token']}")
        assert art["buttons"][0][0]["url"].endswith(f"start=s-{shop['token']}")
        assert await sh.inline_article(pool, "shop-ffffffffff") is None
        assert sales_points.persona_of(shop["bot_id"]) == shop["persona_id"]
    _run(go, monkeypatch)


@pg
def test_обработчики_витрины(monkeypatch):
    """Ссылка → витрина → карточка → «Заказать» → номер кнопкой: теми же обработчиками, что в бою."""
    from bot.handlers import sales_shop as h

    async def go(pool, box):
        shop = await sh.from_channel(pool, OWN, "cakes")
        out: list = []
        data: dict = {}

        class State:
            async def get_state(self):
                return data.get("_s")

            async def set_state(self, s):
                data["_s"] = s.state

            async def set_data(self, d):
                data.update(d)

            async def get_data(self):
                return data

            async def clear(self):
                data.clear()

        async def answer(text="", **kw):
            out.append((text, kw))
        user = SimpleNamespace(id=BUYER, username="anna", first_name="Анна", last_name=None)
        msg = SimpleNamespace(answer=answer, edit_text=answer, from_user=user, text=None,
                              chat=SimpleNamespace(id=BUYER, type="private"))
        await h.on_open(msg, SimpleNamespace(args=f"s-{shop['token']}"), State(), pool=pool)
        front = out[-1][1]["reply_markup"].inline_keyboard
        assert await pool.fetchval("SELECT opens FROM sales_shops WHERE token=$1", shop["token"]) == 1

        async def press(cb_data):
            await h.on_shop_button(SimpleNamespace(data=cb_data, from_user=user, message=msg, answer=answer), State(), pool=pool)
        await press(front[1][0].callback_data)
        card = [o for o in out if o[1].get("reply_markup")][-1]
        assert card[1]["link_preview_options"].url == "https://t.me/cakes/1", "фото товара берётся из поста"
        await press(card[1]["reply_markup"].inline_keyboard[0][0].callback_data)
        assert out[-1][1]["reply_markup"].keyboard[0][0].request_contact
        assert await h._in_talk(msg, State()) == {"token": shop["token"]}
        msg.text = "+79001234567"

        async def typing(*a):
            return None
        await h.on_talk(msg, SimpleNamespace(send_chat_action=typing), State(), token=shop["token"], pool=pool)
        assert await pool.fetchval("SELECT status FROM bot_sales_orders WHERE owner_id=$1", OWN) == "confirmed"
        data["until"] = 1
        assert await h._in_talk(msg, State()) is False and not data, "срок вышел — бот снова обычный"
    _run(go, monkeypatch)
