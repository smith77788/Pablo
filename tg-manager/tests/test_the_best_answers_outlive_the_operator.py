"""Лучшие ответы: знание остаётся, когда оператор уходит (изобретение №26).

Ответы, после которых клиент купил, становятся образцами для менеджера. Это
легко превратить в самообман, поэтому здесь стерегутся границы:

  * экран прямо говорит, что это СОВПАДЕНИЕ, а не доказательство;
  * в образцы пара попадает только решением владельца;
  * из текста вычищается всё, что указывает на человека: телефоны, почты,
    ссылки, ники;
  * болтовня («ок», «спасибо») в образцы не идёт;
  * один и тот же вопрос — один образец;
  * чужой диалог не добавить даже по точному id.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import best_answers as ba

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_920_777
OTHER = 7_920_778
MATE = 7_920_101
BOT_ID = 7_920_900
CLIENT = 7_920_001
NOBUY = 7_920_002
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_пара_берётся_последней_перед_заказом():
    hist = [{"role": "user", "content": "а дорого"},
            {"role": "assistant", "content": "дешевле нет, но есть рассрочка"},
            {"role": "user", "content": "ладно, беру"}]
    q, a = ba.last_pair(hist)
    assert q == "а дорого" and a == "дешевле нет, но есть рассрочка"
    assert ba.last_pair([{"role": "user", "content": "привет"}]) == ("", "")
    assert ba.last_pair('[{"role": "user", "content": "дорого?"},'
                        ' {"role": "assistant", "content": "нет, это честная цена"}]') == (
        "дорого?", "нет, это честная цена"), "asyncpg отдаёт jsonb строкой"
    assert ba.last_pair(None) == ("", "")


def test_болтовня_в_образцы_не_идёт():
    assert not ba.worth_it("ок", "ага")
    assert not ba.worth_it("спасибо", "пожалуйста")
    assert ba.worth_it("а почему у вас дороже, чем в соседнем магазине?",
                       "мы везём напрямую и меняем брак без спора")


def test_из_образца_вычищается_человек():
    cleaned = ba.clean("звоните на +380671234567 или пишите ivan@mail.com, вот @ivan")
    assert "380671234567" not in cleaned and "ivan@mail.com" not in cleaned
    assert "@ivan" not in cleaned


def test_экран_не_выдаёт_совпадение_за_доказательство():
    pairs = [{"dialog_id": 1, "user_id": MATE, "question": "<b>дорого</b>",
              "answer": "цена честная", "total_cents": 250000, "currency": "UAH"}]
    text = ba.screen_text(pairs)
    assert "совпадение, а не доказательство" in text.lower()
    assert "<b>дорого</b>" not in text, "слова клиента обязаны экранироваться"
    assert "2500.00 UAH" in text
    assert "решаете вы" in text.lower()
    assert "нечего показать" in ba.screen_text([])


def test_кнопка_разбирается_строго():
    assert ba.parse_cb("ba:add:42") == 42
    assert ba.parse_cb("ba:drop:42") is None
    assert ba.parse_cb("qr:add:42") is None
    assert ba.parse_cb("ba:add:xx") is None


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "best_answers_handler.router" in main
    handler = (ROOT / "bot" / "handlers" / "best_answers.py").read_text(encoding="utf-8")
    assert 'Command("best")' in handler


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
    for owner in (OWNER, OTHER):
        await p.execute("DELETE FROM bot_sales_examples WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM bot_sales_orders WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", owner)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


_WON = ('[{"role": "user", "content": "а почему у вас дороже соседнего магазина?"},'
        ' {"role": "assistant", "content": "мы везём напрямую и меняем брак без спора"},'
        ' {"role": "user", "content": "ладно, беру"}]')
_LOST = ('[{"role": "user", "content": "а есть ли скидка для постоянных клиентов?"},'
         ' {"role": "assistant", "content": "скидку решает владелец, спрошу"}]')


async def _seed(p):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,$3,'ba_bot',TRUE) ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE",
        BOT_ID, OWNER, f"1:ba-test-{BOT_ID}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active) "
        "VALUES($1,$2,'Пекарня','UAH',TRUE) RETURNING id", OWNER, BOT_ID)
    for chat, hist in ((CLIENT, _WON), (NOBUY, _LOST)):
        await p.execute(
            "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id,"
            " stage, history, msg_count, handed_off, handed_off_at, assigned_user_id)"
            " VALUES($1,$2,$3,$4,'order',$5::jsonb,4,TRUE,now(),$6)",
            BOT_ID, chat, OWNER, persona, hist, MATE)
    await p.execute(
        "INSERT INTO bot_sales_orders(owner_id, bot_id, persona_id, customer_chat_id,"
        " total_cents, currency, status) VALUES($1,$2,$3,$4,250000,'UAH','confirmed')",
        OWNER, BOT_ID, persona, CLIENT)
    return int(persona)


def test_в_лучшие_попадают_только_доведённые_до_заказа(pool):
    _run(_seed(pool))
    pairs = _run(ba.winning_pairs(pool, OWNER))
    assert len(pairs) == 1, f"диалог без заказа в лучшие не идёт: {pairs}"
    assert "везём напрямую" in pairs[0]["answer"]
    assert int(pairs[0]["user_id"]) == MATE
    assert _run(ba.winning_pairs(pool, OTHER)) == [], "чужие пары не видны"


def test_в_образцы_только_решением_владельца(pool):
    persona = _run(_seed(pool))
    pairs = _run(ba.winning_pairs(pool, OWNER))
    # Сам обход ничего не писал: образцов до нажатия нет.
    assert _run(pool.fetchval(
        "SELECT count(*) FROM bot_sales_examples WHERE persona_id=$1", persona)) == 0
    assert _run(ba.promote(pool, OTHER, pairs[0])) is False, "чужую персону не трогаем"
    assert _run(ba.promote(pool, OWNER, pairs[0])) is True
    assert _run(pool.fetchval(
        "SELECT count(*) FROM bot_sales_examples WHERE persona_id=$1", persona)) == 1
    assert _run(ba.promote(pool, OWNER, pairs[0])) is False, (
        "один и тот же вопрос — один образец")


def test_чужой_диалог_не_добавить_по_id(pool):
    _run(_seed(pool))
    did = int(_run(pool.fetchval(
        "SELECT id FROM bot_sales_dialogs WHERE owner_id=$1 AND customer_chat_id=$2",
        OWNER, CLIENT)))
    assert _run(ba.pair_of(pool, OWNER, did)) is not None
    assert _run(ba.pair_of(pool, OTHER, did)) is None
