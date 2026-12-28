"""Пульт продаж: заявки бота-продавца доходят до живого человека.

Чистые проверки текста уведомления, кнопок и правил CRM, плюс источниковые
проверки проводки: продавец, автоответчик и релей действительно зовут пульт.
Жизненный цикл на базе — tests/test_sales_desk_postgres.py.
"""
from __future__ import annotations

import os

from services import sales_desk as sd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(*parts: str) -> str:
    return open(os.path.join(ROOT, *parts), encoding="utf-8").read()


def test_текст_уведомления_экранирует_слова_клиента():
    t = sd.build_text("handoff", client="<b>Вася</b>", bot="@shop_bot", chat_id=42,
                      text="верните <a href='x'>деньги</a>")
    assert "<b>Вася</b>" not in t and "&lt;b&gt;Вася" in t
    assert "<a href" not in t and "&lt;a href" in t
    assert "просит живого человека" in t and "ID: 42" in t
    assert "Ответьте на это сообщение" in t
    assert f"{sd.AUTO_RETURN_HOURS} ч" in t, "владелец знает, когда диалог вернётся боту"


def test_текст_заказа_несёт_сводку_и_не_обещает_возврат():
    t = sd.build_text("order", client="@ivan", bot="@shop_bot", chat_id=7,
                      summary="Пицца ×2 — 25.00 USD\nТелефон: +79001234567")
    assert "Новый заказ" in t and "Пицца ×2" in t and "+79001234567" in t
    assert "вернётся сам" not in t, "заказ не передаёт диалог человеку"


def test_кнопки_пульта():
    from bot.callbacks import DealMsgCb, SalesDeskCb
    kb = sd.markup(555, 77, "handoff")["inline_keyboard"][0]
    datas = [b["callback_data"] for b in kb]
    assert DealMsgCb(action="add", b=555, u=77).pack() in datas
    assert SalesDeskCb(action="ret", b=555, u=77).pack() in datas
    kb2 = sd.markup(555, 77, "order")["inline_keyboard"][0]
    assert SalesDeskCb(action="take", b=555, u=77).pack() in [b["callback_data"] for b in kb2]
    for b in kb + kb2:
        assert len(b["callback_data"].encode()) <= 64, "лимит Telegram на callback_data"


def test_подпись_клиента():
    assert sd.who({"username": "ivan"}, 1) == "@ivan"
    assert sd.who({"first_name": "Иван", "last_name": "П"}, 1) == "Иван П"
    assert sd.who({}, 99) == "ID 99"


def test_стадия_сделки_по_заказу():
    assert sd.order_stage(None, False) == "proposal"
    assert sd.order_stage("lead", False) == "proposal"
    assert sd.order_stage("won", False) == "proposal", "новый заказ — новый круг"
    assert sd.order_stage("negotiation", False) is None, "из переговоров назад не откатываем"
    assert sd.order_stage("negotiation", True) == "won"
    assert sd.order_stage(None, True) == "won"


def test_последняя_реплика_клиента():
    h = [{"role": "user", "content": "а"}, {"role": "assistant", "content": "б"},
         {"role": "user", "content": "в"}, {"role": "assistant", "content": "г"}]
    assert sd.last_customer_text(h) == "в"
    assert sd.last_customer_text('[{"role": "user", "content": "x"}]') == "x"
    assert sd.last_customer_text(None) == ""


def test_проводка_продавца_и_автоответчика():
    ar = _src("services", "auto_responder.py")
    assert ar.count("_sdesk.after_persona_turn(") == 2, \
        "и молчаливый ход (диалог у человека), и обычный зовут пульт"
    assert "_sdesk.run_sweep(" in ar, "напоминания и возврат диалога идут в фоне"
    bsp = _src("services", "bot_sales_persona.py")
    assert "record_customer_message(pool, dialog[\"id\"], text)" in bsp, \
        "сообщение клиента при передаче сохраняется"
    assert '"forward_to_staff": True' in bsp
    assert "sales_desk.order_to_crm(pool" in bsp, "оплата двигает сделку"
    relay = _src("bot", "handlers", "relay.py")
    assert "sales_desk.on_staff_reply(" in relay
    assert "message.from_user.id" in relay[relay.index("find_session_by_forwarded_msg"):][:200]


def test_ответ_через_релей_привязан_к_владельцу():
    """Номер сообщения уникален только в одном чате: без владельца в условии
    ответ одного человека уходил клиенту чужого бота."""
    db = _src("database", "repos", "relay.py")
    i = db.index("async def find_session_by_forwarded_msg")
    body = db[i:i + 1500]
    assert "owner_id" in body and "mb.added_by=$2" in body


def test_человек_есть_всегда():
    """Без «оператора» в настройках просьба позвать человека тонула."""
    from services import bot_sales_persona as bsp
    sp = bsp.build_system_prompt({"name": "X"}, [])
    assert "скажи «передаю специалисту»" in sp
