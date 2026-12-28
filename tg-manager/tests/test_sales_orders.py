"""Заказ продавца: все поля до подтверждения и статусы для клиента."""
import asyncio
import json
import os

import pytest

from services import sales_orders as so

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_поля_заказа():
    assert so.field_key("Телефон") == "phone" and so.field_key("ФИО") == "name"
    assert so.field_key("Адрес доставки") == "address"
    assert so.field_key("Время доставки") == "время доставки"
    p = {"order_fields": ["Имя", "Телефон", "Адрес доставки"]}
    assert so.required_fields(p, []) == ["Имя", "Телефон"], "без доставки адрес не нужен"
    assert so.required_fields(p, [{"name": "Самовывоз"}]) == ["Имя", "Телефон"]
    assert so.required_fields(p, [{"name": "Курьер"}]) == ["Имя", "Телефон", "Адрес доставки"]
    assert so.required_fields({"order_fields": '["Имя"]'}, []) == ["Телефон", "Имя"], \
        "без телефона владелец не свяжется"
    assert so.required_fields({}, [{"name": "Курьер"}]) == so.DEFAULT_FIELDS


def test_недостающее_и_имя_из_telegram():
    f = ["Имя", "Телефон", "Адрес доставки"]
    assert so.missing(f, {"phone": "+7900"}, tg_name="Иван") == ["Адрес доставки"]
    assert so.missing(f, {"phone": "+7900"}, tg_name="") == ["Имя", "Адрес доставки"]
    assert so.missing(f, {"phone": "+7", "address": "Ленина 5", "name": "Ира"}) == []
    assert so.ask_text(["Адрес доставки"]) == \
        "Чтобы оформить заказ, напишите, пожалуйста: адрес доставки."


def test_модель_уже_спросила():
    assert so.already_asks("Подскажите адрес доставки?", ["Адрес доставки"])
    assert so.already_asks("Как вас зовут?", ["Имя"])
    assert not so.already_asks("Отлично, записала!", ["Адрес доставки"])


def test_ответ_клиента_ложится_в_ожидаемое_поле():
    c = {so.AWAIT_KEY: "Адрес доставки", "phone": "+7"}
    assert so.take_answer(c, "ул. Ленина, 5") and c["address"] == "ул. Ленина, 5"
    assert so.AWAIT_KEY not in c
    c = {so.AWAIT_KEY: "Адрес доставки"}
    assert not so.take_answer(c, "а доставка платная?"), "вопрос — не ответ"
    assert not so.take_answer({so.AWAIT_KEY: "Телефон"}, "8900"), "телефон проверяет разбор номера"
    assert not so.take_answer({}, "ул. Ленина")


def test_данные_из_блока_модели():
    f = ["Имя", "Телефон", "Адрес доставки"]
    acts = {"данные": {"Имя": "Ира", "Адрес доставки": "Мира 1", "Телефон": "+1",
                       "Пароль": "x"}}
    assert so.from_model(acts, f) == {"name": "Ира", "address": "Мира 1"}
    assert so.from_model({"данные": "мусор"}, f) == {}


def test_сводка_и_статусы():
    s = so.summary([{"name": "Пицца", "qty": 2}], 2500, "USD",
                   {"phone": "+7", "address": "Мира 1", "_awaiting": "x", "время": "к 7"},
                   "Иван", lambda c, cur: f"{c / 100:.2f} {cur}")
    assert s == "Пицца ×2 — 25.00 USD\nТелефон: +7\nИмя: Иван\nАдрес: Мира 1\nВремя: к 7"
    assert so.status_message("shipping", 5) == "🚚 Ваш заказ №5 в пути."
    assert so.status_message("confirmed", 5) is None
    with pytest.raises(ValueError):
        _run(so.set_status(None, None, 1, 1, "paid"))


def test_кнопки_статуса_у_заказа():
    from services import sales_desk
    kb = sales_desk.markup(1, 2, "order", 77)["inline_keyboard"]
    assert len(kb) == 3 and [b["callback_data"] for b in kb[1]] == [
        "sord:st:77:shipping", "sord:st:77:done", "sord:st:77:cancelled"]
    # Третий ряд — счёт файлом (services/crm_invoice).
    assert [b["callback_data"] for b in kb[2]] == ["sord:inv:77:"]
    assert len(sales_desk.markup(1, 2, "handoff", 77)["inline_keyboard"]) == 1
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    h = open(os.path.join(root, "bot", "handlers", "sales_desk.py"), encoding="utf-8").read()
    assert 'SalesOrderCb.filter(F.action == "st")' in h
    api = open(os.path.join(root, "services", "mini_app_sales.py"), encoding="utf-8").read()
    assert "sales_orders.notify_customer(" in api


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_заказ_собирается_и_статус_доходит_до_клиента(monkeypatch):
    import asyncpg
    from services import bot_api
    from services import bot_sales_persona as bsp

    OWN, BOT, MATE, STRANGER = 990_555_001, 990_555_101, 990_555_002, 990_555_003
    replies = iter([
        "Принято! Куда доставить?",
        'Записала <действие>{"данные": {"Адрес доставки": "пр. Мира, 10"}}</действие>',
    ])

    async def _fake(persona, messages):
        return next(replies), {"providers": ["x"], "provider": "x", "model": "m",
                               "errors": [], "latency_ms": 1}
    from services import ai_gateway as local_gateway
    monkeypatch.setattr(local_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(bsp, "_run_completion", _fake)
    sent = []

    async def _call(http, token, method, **kw):
        sent.append((token, method, kw))
        return {"ok": True, "result": {"message_id": 1}}
    monkeypatch.setattr(bot_api, "_call", _call)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def _cl():
            for t in ("bot_sales_orders", "bot_sales_dialogs", "bot_sales_delivery",
                      "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWN)
            await pool.execute("DELETE FROM sales_team WHERE owner_id=$1", OWN)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT)
        try:
            await _cl()
            await pool.execute("INSERT INTO managed_bots(token, bot_id, username, added_by) "
                               "VALUES('t-so-1', $1, 'pizza_bot', $2)", BOT, OWN)
            await pool.execute("INSERT INTO sales_team(owner_id, user_id, role) "
                               "VALUES($1, $2, 'manager')", OWN, MATE)
            p = await bsp.create_persona(pool, OWN, "Ника")
            await bsp.add_delivery(pool, p["id"], OWN, "Курьер", price_cents=0)
            await bsp.assign_to_bot(pool, p["id"], OWN, BOT)
            r = await bsp.handle_incoming(pool, BOT, OWN, 41, "хочу заказать, тел +79001234567",
                                          name="Ира")
            assert r["order_id"] and not r["order_confirmed"]
            assert r["reply"] == "Принято! Куда доставить?", "модель уже спросила — не дублируем"
            r = await bsp.handle_incoming(pool, BOT, OWN, 41, "на Мира 10", name="Ира")
            assert r["order_confirmed"], "адрес из блока модели или из ответа клиента"
            o = (await bsp.list_orders(pool, OWN, bot_id=BOT))[0]
            contact = o["contact"] if isinstance(o["contact"], dict) else json.loads(o["contact"])
            assert o["status"] == "confirmed" and contact["phone"] == "+79001234567"
            assert contact["address"] in ("пр. Мира, 10", "на Мира 10")
            assert "_awaiting" not in contact

            assert await so.set_status(pool, None, STRANGER, o["id"], "shipping") is None
            done = await so.set_status(pool, None, MATE, o["id"], "shipping")
            assert done["status"] == "shipping" and done["customer_notified"]
            tok, method, kw = sent[-1]
            assert tok == "t-so-1" and kw["chat_id"] == 41 and "в пути" in kw["text"]
            d = await bsp.get_or_create_dialog(pool, BOT, 41, OWN, p["id"])
            hist = d["history"] if isinstance(d["history"], list) else json.loads(d["history"])
            assert hist[-1] == {"role": "assistant", "content": kw["text"]}
            n = len(sent)
            await so.set_status(pool, None, OWN, o["id"], "shipping")
            assert len(sent) == n, "тот же статус — клиенту не пишем второй раз"
        finally:
            await _cl()
            await pool.close()
    _run(go())
