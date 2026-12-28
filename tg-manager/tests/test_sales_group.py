"""«Вместе дешевле» (services/sales_group): цена падает от друзей.

Сверяется то, за что отвечает механика: дешевле потолка владельца не бывает,
один человек цену дважды не снизит, последнее место достаётся одному, заказ
каждому ровно один, а в чужие чаты не уходит ничьё имя.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from urllib.parse import unquote

import pytest

from services import bot_sales_persona as bsp
from services import sales_autopilot, sales_cart, sales_group as sg

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pg = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
OWN, BOT, MAIN = 990_778_001, 990_778_101, "main-token"


def _g(**kw):
    return {"id": 1, "token": "0123456789ab", "price_cents": 100000, "max_percent": 20, "size": 5, "members": 1,
            "currency": "RUB", "status": "open", "product_name": "Кофе <b>", "product_id": 3, "seller": "Лавка",
            "creator_chat_id": 7, "bot_username": "shop_bot", "tz_offset": 3,
            "closes_at": datetime(2026, 12, 25, 11, 0, tzinfo=timezone.utc), **kw}


def test_цена_падает_с_каждым_и_не_ниже_потолка():
    prices = [sg.price_at(100000, 20, 5, n) for n in range(1, 8)]
    assert prices == [100000, 95000, 90000, 85000, 80000, 80000, 80000]
    for price in (1, 99, 777, 12345, 999999):
        for pct in (1, 33, 90):
            row = [sg.price_at(price, pct, 7, n) for n in range(1, 8)]
            assert row == sorted(row, reverse=True) and row[-1] * 100 >= price * (100 - pct)


def test_настройки_не_выходят_за_границы():
    assert sg.terms({"group_buy_percent": 500, "group_buy_size": 1, "group_buy_hours": 9999}) == {
        "percent": 90, "size": 2, "hours": 168}
    assert sg.terms({"discount_max_percent": 15})["percent"] == 15
    assert not sg.enabled({"is_active": True, "group_buy_enabled": True}), "без скидки падать нечему"


def test_карточка_без_имён_и_с_экранированием():
    text = sg.card_text(_g(members=3))
    assert "900.00 RUB" in text and "3 из 5" in text and "Кофе &lt;b&gt;" in text
    assert "25.12 14:00 (UTC+3)" in text
    assert "5 человек" in sg.card_text(_g(members=5, status="won"))
    assert "g-0123456789ab-9" in unquote(sg.share_url(_g(), 9))


def test_ссылка_разбирается_строго():
    assert sg.parse_ref("0123456789ab-42") == ("0123456789ab", 42)
    assert sg.parse_ref("0123456789ab") == ("0123456789ab", 0)
    assert sg.parse_ref("'; drop--------") is None


def test_промокод_не_ложится_поверх_цены_компании():
    line = sg.order_line(_g(), 80000)
    t = sales_cart.totals([line, {"name": "Торт", "qty": 1, "price_cents": 10000}], {}, promo={"percent": 50})
    assert t["discount"] == 5000
    keep = {"name": "Кофе <b>", "qty": 1, "price_cents": 100000}
    assert sales_cart.merge([line], [{**keep, "_keep": True}])[0] == [line], "«беру кофе» — это он же"
    assert [i["qty"] for i in sales_cart.merge([line], [{**keep, "qty": 3}])[0]] == [1, 2]
    assert sales_cart.below_minimum([line], {"min_order_total": 10**9}) == 0


def test_переключатель_говорит_чего_не_хватает():
    p = {"group_buy_enabled": True, "bot_id": 1, "discount_max_percent": 0, "group_buy_percent": 0}
    assert "скидку" in sales_autopilot.switch_view("group", [p], True)["note"]
    assert sales_autopilot.switch_view("group", [{**p, "group_buy_percent": 20}], True)["works"]


def _shop(monkeypatch, body, **persona):
    import asyncpg

    from services import bot_api, sales_desk
    sent, edits = [], []

    async def _call(http, token, method, **kw):
        (edits if method == "editMessageText" else sent).append({"token": token, "method": method, **kw})
        return {"ok": True, "result": {"message_id": 1}}

    async def _silent(persona, messages):
        return "Хорошо!", {"providers": ["x"], "provider": "x", "model": "m", "errors": [], "latency_ms": 1}
    monkeypatch.setattr(bot_api, "_call", _call)
    monkeypatch.setattr(sales_desk, "_main_token", lambda: MAIN)
    from services import ai_gateway as local_gateway
    monkeypatch.setattr(local_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(bsp, "_run_completion", _silent)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=5)

        async def clean():
            for t in ("sales_groups", "bot_sales_orders", "bot_sales_dialogs", "bot_sales_personas",
                      "contact_opt_out"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWN)
            for t in ("referrals", "bot_users"):
                await pool.execute(f"DELETE FROM {t} WHERE bot_id=$1", BOT)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT)
        try:
            from services import contact_opt_out
            await contact_opt_out.is_opted_out(pool, OWN, "1")
            await clean()
            await pool.execute("INSERT INTO managed_bots(token, bot_id, username, added_by, is_active) "
                               "VALUES('t-group', $1, 'shop_bot', $2, TRUE)", BOT, OWN)
            p = await bsp.create_persona(pool, OWN, "Ника", currency="RUB", group_buy_enabled=True,
                                         **{"group_buy_percent": 20, "group_buy_size": 3, **persona})
            await bsp.assign_to_bot(pool, p["id"], OWN, BOT)
            prod = await bsp.add_product(pool, p["id"], OWN, "Кофе", price_cents=100000, stock_qty=10)

            async def press(chat, data):
                await sg.on_button(pool, None, "t-group", BOT, {"id": chat, "first_name": f"Имя{chat}"}, data)
            await body(pool, p, prod, press, sent, edits)
            await clean()
        finally:
            await pool.close()
    asyncio.new_event_loop().run_until_complete(go())


async def _group(pool):
    r = await pool.fetchrow("SELECT id, token FROM sales_groups WHERE owner_id=$1 ORDER BY id DESC LIMIT 1", OWN)
    return await sg.by_id(pool, r["id"])


@pg
def test_компания_от_кнопки_до_подтверждённых_заказов(monkeypatch):
    async def body(pool, p, prod, press, sent, edits):
        rows = await sg.offer_rows(pool, BOT, "сколько стоит кофе?")
        assert "800.00 RUB" in rows[0][0]["text"]
        await press(7, rows[0][0]["callback_data"])
        await press(7, rows[0][0]["callback_data"])
        assert await pool.fetchval("SELECT COUNT(*) FROM sales_groups WHERE owner_id=$1", OWN) == 1
        g = await _group(pool)
        first = await sg.member_of(pool, g["id"], 7)
        await sg.remember_card(pool, g["id"], "inline-1")

        # Открыть ссылку — ещё не вступить; пришедший записан за тем, кто позвал.
        assert await sg.on_start(pool, None, "t-group", BOT, 8, f"g-{g['token']}-{first['id']}", {"first_name": "Оля"})
        assert (await _group(pool))["members"] == 1
        assert await pool.fetchval("SELECT referrer_user_id FROM referrals WHERE bot_id=$1 AND referred_user_id=8",
                                   BOT) == 7
        join = sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        await press(8, join)
        await press(8, join)
        g = await _group(pool)
        assert g["members"] == 2 and sg.group_price(g) == 90000
        assert "900.00 RUB" in edits[-1]["text"] and edits[-1]["token"] == MAIN and "Имя" not in edits[-1]["text"]
        assert any(s["chat_id"] == 7 and "присоединились" in s["text"] for s in sent), "первый узнал, что цена упала"

        await press(9, join)
        g = await _group(pool)
        assert g["status"] == "won" and g["settled_at"]
        orders = await pool.fetch("SELECT customer_chat_id, total_cents, status FROM bot_sales_orders "
                                  "WHERE owner_id=$1", OWN)
        assert sorted(o["customer_chat_id"] for o in orders) == [7, 8, 9]
        assert {(o["total_cents"], o["status"]) for o in orders} == {(80000, "new")}
        assert "Компания собралась" in edits[-1]["text"]
        assert any(s["token"] == MAIN and s["chat_id"] == OWN and "Новых людей по приглашениям: 1" in s["text"]
                   for s in sent), "владелец узнал итог"
        await sg.settle(pool, None, g["id"])
        await sg.run_sweep(pool, None)
        assert await pool.fetchval("SELECT COUNT(*) FROM bot_sales_orders WHERE owner_id=$1", OWN) == 3

        # Дальше ведёт обычный продавец: телефон, адрес не нужен — заказ принят по цене компании.
        r = await bsp.handle_incoming(pool, BOT, OWN, 8, "беру кофе, +79001234567", name="Оля")
        assert r["order_confirmed"] and "Итого: 800.00 RUB" in r["reply"], r["reply"]
        assert await pool.fetchval("SELECT stock_qty FROM bot_sales_products WHERE id=$1", prod["id"]) == 9
        assert await sg.stats(pool, OWN) == {"groups": 1, "people": 3, "fresh": 1}
    _shop(monkeypatch, body)


@pg
def test_последнее_место_одному_и_срок(monkeypatch):
    async def body(pool, p, prod, press, sent, edits):
        g = (await sg.create(pool, BOT, 7, prod["id"]))["group"]
        await sg.join(pool, BOT, 8, g["token"])
        res = await asyncio.gather(*(sg.join(pool, BOT, c, g["token"]) for c in (20, 21, 22)))
        assert sum(1 for r in res if r.get("new")) == 1 and (await _group(pool))["members"] == 3

        # Один до конца срока — скидки нет, заказа нет, и об этом сказано.
        solo = (await sg.create(pool, BOT, 50, prod["id"]))["group"]
        await pool.execute("UPDATE sales_groups SET closes_at=now() - INTERVAL '1 minute' WHERE id=$1", solo["id"])
        assert "error" in await sg.join(pool, BOT, 51, solo["token"]), "после срока не войти"
        await sg.run_sweep(pool, None)
        assert (await sg.by_id(pool, solo["id"]))["status"] == "expired"
        assert not await pool.fetchval("SELECT 1 FROM bot_sales_orders WHERE owner_id=$1 AND customer_chat_id=50", OWN)
        assert any(s["chat_id"] == 50 and "цена обычная" in s["text"] for s in sent)
    _shop(monkeypatch, body)


@pg
def test_закрыть_раньше_может_только_создатель_и_стоп_уважается(monkeypatch):
    async def body(pool, p, prod, press, sent, edits):
        from services import contact_opt_out
        g = (await sg.create(pool, BOT, 7, prod["id"]))["group"]
        await press(7, f"gb:now:{g['token']}")
        assert (await _group(pool))["status"] == "open", "одному закрывать нечего"
        await contact_opt_out.add(pool, OWN, "7", reason="стоп", source="unsubscribe")
        await press(8, f"gb:join:{g['token']}-0")
        assert not any(s["chat_id"] == 7 for s in sent if "присоединились" in s.get("text", ""))
        await press(8, f"gb:now:{g['token']}")
        assert (await _group(pool))["status"] == "open"
        await press(7, f"gb:now:{g['token']}")
        assert (await _group(pool))["status"] == "won"
        assert {r["total_cents"] for r in await pool.fetch(
            "SELECT total_cents FROM bot_sales_orders WHERE owner_id=$1", OWN)} == {90000}
    _shop(monkeypatch, body)


@pg
def test_живая_карточка_только_открытой_компании(monkeypatch):
    async def body(pool, p, prod, press, sent, edits):
        from bot.handlers import sales_group_card
        g = (await sg.create(pool, BOT, 7, prod["id"]))["group"]
        cards = await sales_group_card.results(pool, f"g-{g['token']}-1", "main_bot")
        assert cards[0].reply_markup.inline_keyboard[0][0].url == f"https://t.me/shop_bot?start=g-{g['token']}-1"
        await pool.execute("UPDATE sales_groups SET status='expired' WHERE id=$1", g["id"])
        assert await sales_group_card.results(pool, f"g-{g['token']}-1", "main_bot") == []
        await bsp.update_persona(pool, p["id"], OWN, group_buy_enabled=False)
        assert await sg.offer_rows(pool, BOT, "кофе") == [] and "error" in await sg.create(pool, BOT, 9, prod["id"])
    _shop(monkeypatch, body)


@pg
def test_числа_механики_меняются_рядом_с_переключателем(monkeypatch):
    async def body(pool, p, prod, press, sent, edits):
        d = await sales_autopilot.set_field(pool, OWN, "group_buy_size", "7")
        row = next(s for s in d["switches"] if s["key"] == "group")
        assert {f["k"]: f["value"] for f in row["fields"]}["group_buy_size"] == 7
        for field, value in (("group_buy_size", 1), ("group_buy_percent", "много"), ("is_active", 0)):
            with pytest.raises(ValueError):
                await sales_autopilot.set_field(pool, OWN, field, value)
    _shop(monkeypatch, body)
