"""Цена ошибки ИИ: считается только пойманное (изобретение №37).

Границы, которые здесь стерегутся:

  * цена ошибки в цене — разница с ближайшей ценой прайса; без прайса цена
    не считается вовсе;
  * цена лишней скидки — процент сверх лимита от своего среднего чека;
  * суммы складываются по валютам;
  * экран говорит, что это предотвращённые деньги, а не потеря, и что про
    непойманные ошибки здесь не сказано ничего;
  * дежурная фраза в денежную сумму не входит и названа отдельно.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import ai_cost as ac

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_929_777
BOT_ID = 7_929_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_цена_ошибки_в_цене_это_разница_с_прайсом():
    assert ac.price_gap(70000, [50000, 90000]) == 20000
    assert ac.price_gap(50000, [50000]) == 0
    assert ac.price_gap(70000, []) is None, "без прайса цену ошибки не выдумываем"
    assert ac.price_gap(0, [50000]) is None
    assert ac.named_cents("70000, 120000") == [70000, 120000]


def test_цена_лишней_скидки_считается_от_своего_чека():
    assert ac.discount_cost(30, 10, 100000) == 20000
    assert ac.discount_cost(10, 10, 100000) is None, "в лимите — не ошибка"
    assert ac.discount_cost(30, 10, 0) is None, "нет чека — нет оценки"
    assert ac.named_percents("30%, 45%") == [30, 45]
    assert ac.named_percents("нет процентов") == []


def test_суммы_складываются_по_валютам():
    rows = [{"cost": 1000, "currency": "UAH"}, {"cost": 2000, "currency": "UAH"},
            {"cost": 500, "currency": "USD"}, {"cost": None, "currency": ""}]
    assert ac.totals(rows) == {"UAH": 3000, "USD": 500}


def test_экран_говорит_о_предотвращённом_и_о_непойманном():
    rows = [{"kind": "price", "detail": "70000", "cost": 20000, "currency": "UAH",
             "fixed": "ответ переписан, клиент получил цену из прайса", "at": None}]
    text = ac.screen_text(rows, ac.totals(rows), stock=3)
    assert "не стоили" in text and "остались у вас" in text
    assert "дежурную фразу" in text and "в сумму выше не входит" in text
    assert "только <b>пойманные</b> ошибки" in text
    assert "считать это не берусь" in text
    empty = ac.screen_text([], {}, 0)
    assert "ни одного ответа" in empty


def test_без_прайса_и_заказов_деньги_не_выдумываются():
    rows = [{"kind": "price", "detail": "70000", "cost": None, "currency": "",
             "fixed": "ответ переписан", "at": None}]
    text = ac.screen_text(rows, {}, 0)
    assert "Посчитать в деньгах нечем" in text and "Ничего не выдумываю" in text


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "ai_cost_handler.router" in main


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
    await p.execute("DELETE FROM ai_reply_log WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_products WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_orders WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


def test_пойманные_ошибки_пересчитаны_в_деньги(pool):
    _run(_clean(pool))
    _run(pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active)"
        " VALUES($1,$2,$3,'ac_bot',TRUE) ON CONFLICT (bot_id) DO NOTHING",
        BOT_ID, OWNER, f"1:ac-test-{BOT_ID}"))
    persona = _run(pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active,"
        " discount_max_percent) VALUES($1,$2,'Пекарня','UAH',TRUE,10) RETURNING id",
        OWNER, BOT_ID))
    _run(pool.execute(
        "INSERT INTO bot_sales_products(owner_id, persona_id, name, price_cents,"
        " currency, is_active) VALUES($1,$2,'Торт',50000,'UAH',TRUE)",
        OWNER, persona))
    _run(pool.execute(
        "INSERT INTO bot_sales_orders(owner_id, bot_id, persona_id,"
        " customer_chat_id, total_cents, currency, status)"
        " VALUES($1,$2,$3,1,100000,'UAH','done')", OWNER, BOT_ID, persona))
    for guard, detail in (("price", "70000"), ("discount", "30%")):
        _run(pool.execute(
            "INSERT INTO ai_reply_log(owner_id, source, user_text, reply, guard,"
            " guard_detail) VALUES($1,'bot_sales','сколько?','ответ',$2,$3)",
            OWNER, guard, detail))
    rows = _run(ac.mistakes(pool, OWNER))
    by_kind = {r["kind"]: r for r in rows}
    assert by_kind["price"]["cost"] == 20000, (
        f"70000 против прайса 50000 — это 20000: {by_kind['price']}")
    assert by_kind["discount"]["cost"] == 20000, (
        f"30% при лимите 10% от чека 100000: {by_kind['discount']}")
    assert ac.totals(rows) == {"UAH": 40000}
    assert "переписан" in by_kind["price"]["fixed"]
