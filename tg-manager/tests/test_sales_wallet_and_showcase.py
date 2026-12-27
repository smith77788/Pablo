"""Кошелёк скидок и товар-ссылка (services/sales_wallet, services/sales_showcase).

Сверяется то, что стоит владельцу денег: доля только с выполненного заказа
нового человека, баланс не больше разрешённой части и не тратится дважды, отмена
возвращает всё, а карточка в чужом чате не продаёт снятый товар.
"""
from __future__ import annotations

import os

import pytest

from services import bot_sales_persona as bsp
from services import sales_cart as sc
from services import sales_orders as so
from services import sales_showcase as show
from services import sales_wallet as sw
from tests.test_sales_group import BOT, MAIN, OWN, _shop

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pg = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
ON = {"wallet_enabled": True, "wallet_percent": 10, "wallet_max_percent": 30}


def test_баланс_закрывает_только_разрешённую_часть():
    items = [{"name": "Торт", "qty": 1, "price_cents": 100000}]
    t = sc.totals(items, ON, promo={"percent": 10}, wallet=50000)
    assert (t["wallet"], t["discount"], t["total"]) == (27000, 37000, 63000), "30% от 900, а не от 1000"
    assert sc.totals(items, ON, wallet=1500)["total"] == 98500
    assert sc.totals(items, {**ON, "wallet_enabled": False}, wallet=50000)["total"] == 100000
    assert sc.totals([{**items[0], "group": 1}], ON, wallet=50000)["wallet"] == 0
    text = sc.receipt(1, items, t, None, "RUB", bsp.format_price)
    assert "Скидка: −100.00 RUB" in text and "С вашего баланса: −270.00 RUB" in text


def test_вопрос_о_балансе_не_путается_с_разговором():
    assert all(sw.asks(t) for t in ("Мой баланс?", "/balance", "моя ссылка", "как пригласить друга"))
    assert not any(sw.asks(t) for t in ("баланс вкуса хороший?", "дайте ссылку на товар", "закажу кофе"))


def test_рекомендация_говорит_о_выгоде():
    assert "начислят скидку" in sw.share_text("Кофе", "Лавка", True)
    assert "скидку" not in sw.share_text("Кофе", "Лавка", False)


def test_ссылка_товара_разбирается_строго():
    assert show.parse_ref("15-77") == (15, 77) and show.parse_ref("15") == (15, 0)
    assert show.parse_ref("²-1") is None and show.parse_ref("abc") is None


async def _done(pool, http, oid, status="done"):
    o = await bsp.update_order(pool, oid, OWN, status=status)
    await so.notify_customer(pool, http, o)


@pg
def test_друг_купил_доля_пришла_и_потратилась_сама(monkeypatch):
    async def body(pool, p, prod, press, sent, edits):
        async def bal(chat=7):
            return await sw.balance(pool, BOT, chat, "RUB")

        async def buy(chat, text="закажу кофе, +79001234567"):
            r = await bsp.handle_incoming(pool, BOT, OWN, chat, text, name="Ира")
            assert r["order_confirmed"], r["reply"]
            return r
        await pool.execute("INSERT INTO bot_users(bot_id, user_id) VALUES($1, 7) ON CONFLICT DO NOTHING", BOT)
        # Друг 8 открыл товар по ссылке клиента 7 и нажал «Заказать».
        # Тот же товар, найденный поиском в чатах: ссылка net<товар> открывает ту же карточку.
        from services import auto_responder
        assert await auto_responder._crm_start(pool, None, "t", BOT, {"added_by": OWN}, 8, f"net{prod['id']}")
        assert sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"sp:buy:{prod['id']}"
        assert await show.on_start(pool, None, "t", BOT, 8, f"p-{prod['id']}-7")
        assert sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"sp:buy:{prod['id']}"
        await show.on_button(pool, None, "t", BOT, {"id": 8, "first_name": "Оля"}, f"sp:buy:{prod['id']}")
        assert "телефон" in sent[-1]["text"]
        r = await bsp.handle_incoming(pool, BOT, OWN, 8, "+79001234567", name="Оля")
        assert r["order_confirmed"] and "Итого: 1000.00 RUB" in r["reply"]
        assert await bal() == 0, "подтверждён — ещё не куплен"
        await _done(pool, None, r["order_id"])
        await _done(pool, None, r["order_id"])
        assert await bal() == 10000
        told = [s for s in sent if s["chat_id"] == 7 and "Ваш друг сделал заказ" in s["text"]]
        assert len(told) == 1 and "Оля" not in told[0]["text"]
        thanks = [s for s in sent if s["chat_id"] == 8 and "расскажите друзьям" in s["text"]]
        assert "t.me/share/url" in thanks[0]["reply_markup"]["inline_keyboard"][0][0]["url"]

        # Баланс сам уменьшил заказ позвавшего, а отмена его вернула.
        r = await buy(7)
        assert "С вашего баланса: −100.00 RUB" in r["reply"] and "Итого: 900.00 RUB" in r["reply"]
        assert await bal() == 0
        await bsp.update_order(pool, r["order_id"], OWN, status="cancelled")
        assert await bal() == 10000
        answer = await bsp.handle_incoming(pool, BOT, OWN, 7, "мой баланс")
        assert "100.00 RUB" in answer["reply"] and "?start=ref7" in answer["reply"]

        # Прежний покупатель по ссылке ничего не приносит.
        old = await buy(9)
        await show.on_start(pool, None, "t", BOT, 9, f"p-{prod['id']}-7")
        await _done(pool, None, old["order_id"])
        assert await bal() == 10000
        assert "заказов от друзей 1" in await sw.stats_line(pool, OWN)
    _shop(monkeypatch, body, **ON)


@pg
def test_живая_карточка_следит_за_ценой_и_остатком(monkeypatch):
    async def body(pool, p, prod, press, sent, edits):
        card = await show.inline_article(pool, f"p-{prod['id']}-7")
        assert "1000.00 RUB" in card["text"] and card["buttons"][0][0]["url"].endswith(f"start=p-{prod['id']}-7")
        await show.remember_card(pool, await show.product(pool, prod["id"]), 7, "inline-p")
        assert await show.run_sweep(pool, None) == 0, "ничего не изменилось — не трогаем"
        await bsp.update_product(pool, prod["id"], OWN, price_cents=80000, stock_qty=2)
        assert await show.run_sweep(pool, None) == 1
        assert edits[-1]["token"] == MAIN and "800.00 RUB" in edits[-1]["text"] and "Осталось: 2" in edits[-1]["text"]
        await bsp.update_product(pool, prod["id"], OWN, is_active=False)
        await show.run_sweep(pool, None)
        assert "не продаётся" in edits[-1]["text"] and "Заказать" not in str(edits[-1]["reply_markup"])
        assert await show.inline_article(pool, f"p-{prod['id']}-7") is None
        await show.on_button(pool, None, "t", BOT, {"id": 8}, f"sp:buy:{prod['id']}")
        assert not await pool.fetchval("SELECT 1 FROM bot_sales_orders WHERE owner_id=$1", OWN)
    _shop(monkeypatch, body)


@pg
def test_карточка_в_личке_бота_тоже_живая(monkeypatch):
    """План CRM 4.1: карточку, присланную ботом в личку, бот правит сам при смене цены."""
    async def body(pool, p, prod, press, sent, edits):
        assert await show.on_start(pool, None, "t", BOT, 8, f"p-{prod['id']}")
        row = await pool.fetchrow("SELECT * FROM sales_bot_cards WHERE bot_id=$1 AND chat_id=8", BOT)
        assert row and row["message_id"] == 1 and "1000.00 RUB" in row["shown"]
        assert await show.run_sweep(pool, None) == 0, "ничего не изменилось — не трогаем"
        await bsp.update_product(pool, prod["id"], OWN, price_cents=90000)
        assert await show.run_sweep(pool, None) == 1
        e = edits[-1]
        assert e["token"] == "t-group" and e["chat_id"] == 8 and e["message_id"] == 1
        assert "900.00 RUB" in e["text"] and "sp:buy" in str(e["reply_markup"])
        assert await show.run_sweep(pool, None) == 0
        # Вторая карточка того же товара в том же чате: править будем только её.
        await show.on_start(pool, None, "t", BOT, 8, f"p-{prod['id']}")
        assert await pool.fetchval("SELECT COUNT(*) FROM sales_bot_cards WHERE bot_id=$1 AND chat_id=8", BOT) == 1
    _shop(monkeypatch, body)
