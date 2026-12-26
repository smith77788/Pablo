"""Подарок без адреса (services/sales_gift)."""
from services import sales_gift as sg


def test_подарок_узнаётся():
    assert sg.is_gift("это в подарок маме")
    assert sg.is_gift("Сюрприз для друга")
    assert not sg.is_gift("доставка завтра")


def test_дарителю_ссылка_для_получателя():
    t = sg.buyer_note("warm_bot", "abc123")
    assert "t.me/warm_bot?start=gift_abc123" in t and "Получатель сам укажет адрес" in t


def test_получателю_не_раскрываем_подарок():
    assert "сюрприз" in sg.RECIPIENT_HELLO and "адрес" in sg.RECIPIENT_HELLO


# ── Весь путь подарка на настоящей базе ──────────────────────────────────────

import os  # noqa: E402

import pytest  # noqa: E402

pg = pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


@pg
def test_подарок_ждёт_минимальной_суммы_и_снимает_товар_со_склада(monkeypatch):
    """Адрес получателя подтверждает заказ сам, минуя разговор: порог суммы должен
    быть набран до ссылки, а склад обязан узнать о подтверждении."""
    from services import bot_api, bot_sales_persona as bsp
    from tests.test_sales_cart import BOT, OWN, _shop
    sent = []

    async def _send(http, token, chat_id, text, **kw):
        sent.append((chat_id, text))
        return {"ok": True}
    monkeypatch.setattr(bot_api, "send_message", _send)

    async def body(pool, p, say, order):
        await bsp.add_product(pool, p["id"], OWN, "Кола", price_cents=10000, stock_qty=5)
        await bsp.add_delivery(pool, p["id"], OWN, "Курьер", price_cents=0)
        r = await say("закажу колу в подарок, +79001234567")
        assert "gift_" not in r["reply"], "минимальная сумма ещё не набрана"
        r = await say("ещё две колы, это подарок")
        assert "?start=gift_" in r["reply"], r["reply"]
        ref = r["reply"].split("?start=")[1].split()[0]
        assert await sg.claim(pool, BOT, 8, ref) == sg.RECIPIENT_HELLO

        async def left():
            return await pool.fetchval("SELECT stock_qty FROM bot_sales_products WHERE persona_id=$1", p["id"])
        assert await left() == 5
        assert await sg.on_message(pool, None, "t", BOT, 8, "Москва, ул. Мира, дом 10, кв. 5, вечером")
        o = await order()
        assert o["status"] == "confirmed" and o["items"] == {"Кола": 3}
        assert await left() == 2
        assert any(chat == 7 for chat, _ in sent), "даритель узнал"
    _shop(monkeypatch, body, min_order_total=20000, order_fields=["телефон", "адрес"])


def test_подсказка_о_подарке_при_вопросе_адреса():
    assert "подарок" in sg.HINT and "получатель" in sg.HINT
    assert sg.is_gift("подарок")
