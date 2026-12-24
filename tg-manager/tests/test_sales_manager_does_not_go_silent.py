"""Менеджер продаж не замолкает (живая проверка владельца 24.12.2026).

Клиент на аккаунте: «Ты на связи?» → «Оператор уже спешит к вам в чат» (никого
не позвали), потом «Кунцевская 5» → «Уточните телефон», потом «911» и
«704938385950» — и тишина. Здесь — три дыры, через которые клиент оставался
без ответа, и обещание человека, которое ничего не делало.
"""
from __future__ import annotations

import pathlib

from services import bot_sales_persona as bsp
from services import sales_contact

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def test_лимит_сообщений_считает_только_клиента():
    bsp._client_msgs.clear()
    # Лимит 3 в минуту: три сообщения проходят, четвёртое за ту же минуту — сверх.
    assert [bsp.flooding(1, 2, 3, now=t) for t in (0, 5, 10, 15)] == [False, False, False, True]
    # Через минуту счёт начинается заново.
    assert bsp.flooding(1, 2, 3, now=100) is False
    # Другой клиент — свой счёт.
    assert bsp.flooding(1, 3, 3, now=15) is False
    src = _read("services/bot_sales_persona.py")
    i = src.index("if rlpm > 0 and flooding(")
    body = src[i:i + 600]
    assert "record_customer_message" in body, "придержанное сообщение не пропадает"
    assert 'dialog.get("last_at")' not in src[i - 900:i], "наш ответ не считается за клиента"


def test_короткий_номер_после_вопроса_о_телефоне_переспрашивается():
    assert sales_contact.looks_like_number("911")
    assert sales_contact.looks_like_number("+7 (900)")
    assert not sales_contact.looks_like_number("2")
    assert not sales_contact.looks_like_number("Кунцевская 5")
    asked = {"history": [{"role": "user", "content": "Кунцевская 5"},
                         {"role": "assistant", "content": "Уточните, пожалуйста, ваш номер "
                                                          "телефона, чтобы курьер мог связаться"}]}
    assert bsp.asked_for_phone(asked)
    assert not bsp.asked_for_phone({"history": [{"role": "assistant",
                                                 "content": "Сколько штук?"}]})
    assert not bsp.asked_for_phone({})
    # Длинный мусор ловит и прежняя проверка.
    assert sales_contact.find_phone("704938385950") == (None, True)
    src = _read("services/bot_sales_persona.py")
    assert 'cheap = (sales_contact.BAD_PHONE_NOTE, "template")' in src


def test_оператор_уже_спешит_это_обещание_человека():
    for reply in ("Да, я тут, на связи. Оператор уже спешит к вам в чат, секундочку.",
                  "Передаю специалисту.", "Менеджер сейчас ответит вам здесь."):
        assert sales_contact.promises_handoff(reply), reply
    for reply in ("Уточните, пожалуйста, ваш номер телефона, чтобы курьер мог связаться.",
                  "Менеджер свяжется с вами для подтверждения заказа.",
                  "Доставка курьером по Москве."):
        assert not sales_contact.promises_handoff(reply), reply
    sp = bsp.build_system_prompt({"name": "Аня"}, [])
    assert "не пиши, что оператор уже идёт, спешит или сейчас ответит" in sp
    assert "скажи «передаю специалисту»" in sp


def test_сбой_хода_не_оставляет_клиента_в_пустоте():
    src = _read("services/account_sales.py")
    # Оба пути (слушатель и бизнес-бот): после сбоя — передача человеку.
    assert src.count("await _rescue(pool, bot,") == 2
    i = src.index("async def _rescue(")
    body = src[i:i + 1500]
    assert "_mark_human_took_over" in body and "RESCUE_LINE" in body and "_after_turn" in body
    assert "Менеджер не смог ответить, клиент ждёт вас" in src


def test_после_сбоя_клиенту_строка_а_диалог_у_человека():
    import asyncio
    from services import account_sales

    class Pool:
        def __init__(self):
            self.sql = []

        async def execute(self, q, *a):
            self.sql.append(q)

        async def fetchrow(self, q, *a):
            return None

        async def fetchval(self, q, *a):
            return None

        async def fetch(self, q, *a):
            return []

    pool, sent = Pool(), []

    async def send(line):
        sent.append(line)
        return 1

    asyncio.new_event_loop().run_until_complete(account_sales._rescue(
        pool, None, owner_id=1, account_id=7, customer=42, sender=None, text="911",
        send=send))
    assert sent == [account_sales.RESCUE_LINE]
    assert any("handed_off=TRUE" in q for q in pool.sql), "менеджер замолкает в этом чате"
