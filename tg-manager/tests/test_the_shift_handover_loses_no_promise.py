"""Передача смены: обещания не теряются на стыке (изобретение №25).

Уходящий помнит, что обещал уточнить срок, приходящий об этом не знает, и
клиент ждёт до завтра. Границы, которые здесь стерегутся:

  * список строится ИЗ ДАННЫХ: ждёт ли клиент, видно по истории диалога, а
    заказ — по статусу. Выдуманных «обещаний» в списке нет;
  * в списке только СВОИ диалоги человека, чужие не показываются;
  * передача ничего не переназначает;
  * пустой список так и называется пустым — это тоже ответ.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import shift_handover as ho

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_918_777
MATE_A = 7_918_101
MATE_B = 7_918_102
BOT_ID = 7_918_900
CLIENT = 7_918_001
OTHER_CLIENT = 7_918_002
ANSWERED = 7_918_003
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_пустая_смена_так_и_называется():
    assert "ничего не повисло" in ho.leaving_text([], [])
    assert "ничего не числится" in ho.arriving_text([], [])


def test_в_сводке_видно_чего_ждут():
    dialogs = [{"chat_id": CLIENT, "said": "<b>так когда</b> привезёте?"}]
    orders = [{"id": 42, "total_cents": 250000, "currency": "UAH", "status": "confirmed"}]
    leaving = ho.leaving_text(dialogs, orders)
    assert "осталось: 2" in leaving
    assert "<b>так когда</b>" not in leaving, "слова клиента обязаны экранироваться"
    assert "заказ №42" in leaving and "2500.00 UAH" in leaving
    assert "ничего не переназначаю" in leaving.lower()
    arriving = ho.arriving_text(dialogs, orders)
    assert "За вами: 2" in arriving
    assert "за кем они закреплены" in arriving


def test_дверь_заведена_в_проде():
    team = (ROOT / "bot" / "handlers" / "sales_team.py").read_text(encoding="utf-8")
    assert "shift_handover" in team, "переключатель смены не зовёт передачу"
    api = (ROOT / "services" / "mini_app_sales_desk.py").read_text(encoding="utf-8")
    assert "shift_handover" in api, "в мини-аппе смена сдаётся молча"


# --- живой Postgres --------------------------------------------------------

@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=2)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    yield p
    _run(_clean(p))
    _run(p.close())


async def _clean(p):
    await p.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_orders WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM sales_team WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


async def _dialog(p, persona, chat, uid, history):
    await p.execute(
        "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id,"
        " stage, history, handed_off, handed_off_at, assigned_user_id, msg_count, last_at)"
        " VALUES($1,$2,$3,$4,'consult',$5::jsonb,TRUE,now(),$6,2,now())",
        BOT_ID, chat, OWNER, persona, history, uid)


async def _seed(p):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,$3,'ho_bot',TRUE) ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE",
        BOT_ID, OWNER, f"1:ho-test-{BOT_ID}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active) "
        "VALUES($1,$2,'Пекарня','UAH',TRUE) RETURNING id", OWNER, BOT_ID)
    await p.execute(
        "INSERT INTO sales_team(owner_id, user_id, role) VALUES($1,$2,'operator')"
        " ON CONFLICT DO NOTHING", OWNER, MATE_A)
    waiting = '[{"role": "user", "content": "так когда привезёте?"}]'
    answered = ('[{"role": "user", "content": "когда?"},'
                ' {"role": "assistant", "content": "завтра"}]')
    await _dialog(p, persona, CLIENT, MATE_A, waiting)
    await _dialog(p, persona, ANSWERED, MATE_A, answered)
    await _dialog(p, persona, OTHER_CLIENT, MATE_B, waiting)
    await p.execute(
        "INSERT INTO bot_sales_orders(owner_id, bot_id, persona_id, customer_chat_id,"
        " total_cents, currency, status) VALUES($1,$2,$3,$4,250000,'UAH','confirmed')",
        OWNER, BOT_ID, persona, CLIENT)
    await p.execute(
        "INSERT INTO bot_sales_orders(owner_id, bot_id, persona_id, customer_chat_id,"
        " total_cents, currency, status) VALUES($1,$2,$3,$4,10000,'UAH','done')",
        OWNER, BOT_ID, persona, ANSWERED)
    return int(persona)


def test_в_сводке_только_свои_и_только_ждущие(pool):
    _run(_seed(pool))
    dialogs = _run(ho.waiting_dialogs(pool, OWNER, MATE_A))
    chats = [d["chat_id"] for d in dialogs]
    assert chats == [CLIENT], f"отвеченный и чужой диалоги в сводку не идут: {chats}"
    assert dialogs[0]["said"] == "так когда привезёте?"
    orders = _run(ho.open_orders(pool, OWNER, MATE_A))
    assert [int(o["id"]) for o in orders] and all(
        o["status"] == "confirmed" for o in orders), "выполненный заказ не висит"
    assert len(orders) == 1


def test_передача_ничего_не_меняет(pool):
    _run(_seed(pool))
    before = _run(pool.fetch(
        "SELECT customer_chat_id, assigned_user_id, handed_off FROM bot_sales_dialogs"
        " WHERE owner_id=$1 ORDER BY customer_chat_id", OWNER))
    text = _run(ho.handover_text(pool, MATE_A, leaving=True))
    assert "осталось" in text
    after = _run(pool.fetch(
        "SELECT customer_chat_id, assigned_user_id, handed_off FROM bot_sales_dialogs"
        " WHERE owner_id=$1 ORDER BY customer_chat_id", OWNER))
    assert [dict(r) for r in before] == [dict(r) for r in after], (
        "передача смены обязана только читать")


def test_сводка_уходит_человеку(pool):
    _run(_seed(pool))
    box: list = []

    class _Bot:
        """Главный бот: собираем, что ушло бы человеку при смене."""

        sent = box

        async def send_message(self, chat_id, text, **kw):
            box.append({"chat_id": int(chat_id), "text": text})

    assert _run(ho.notify(pool, _Bot(), MATE_A, leaving=True)) is True
    assert box and box[0]["chat_id"] == MATE_A
    assert str(CLIENT) in box[0]["text"]
    assert _run(ho.notify(pool, None, MATE_A, leaving=True)) is False, (
        "без бота сводка не отправляется, но смену это не ломает")
