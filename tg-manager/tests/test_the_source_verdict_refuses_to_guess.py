"""Вердикт по источнику: отказывается гадать (изобретение №42).

Границы, которые здесь стерегутся:

  * источник моложе суток помечен «рано», а не оценён;
  * людей мало — вердикта нет вовсе, и сказано, сколько нужно;
  * вердикт ставится только когда разница с остальными источниками не похожа
    на случайность; иначе «подождать»;
  * сравнение идёт с остальными источниками того же бизнеса;
  * средняя сумма заказа считается по валютам.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import pathlib

import pytest

from services import source_verdict as sv

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_931_777
BOT_ID = 7_931_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_моложе_суток_не_судим():
    row = {"link_id": 1, "people": 500, "replied": 300, "buyers": 100}
    assert sv.verdict(row, (500, 10, 1), hours=5) == sv.EARLY
    text = sv.report_text([{**row, "name": "Канал", "hours": 5.0,
                            "verdict": sv.EARLY, "average": {}}])
    assert "меньше суток" in text and "сужу через сутки" in text


def test_мало_людей_вердикта_нет():
    row = {"link_id": 1, "people": 10, "replied": 9, "buyers": 8}
    assert sv.verdict(row, (500, 100, 50), hours=48) == sv.THIN
    big = {"link_id": 1, "people": 100, "replied": 50, "buyers": 20}
    assert sv.verdict(big, (5, 1, 0), hours=48) == sv.THIN, (
        "сравнивать не с чем — тоже нет вердикта")
    text = sv.report_text([{**row, "name": "Канал", "hours": 48.0,
                            "verdict": sv.THIN, "average": {}}])
    assert f"нужно хотя бы {sv.MIN_PEOPLE}" in text


def test_вердикт_только_при_неслучайной_разнице():
    good = {"link_id": 1, "people": 200, "replied": 150, "buyers": 60}
    assert sv.verdict(good, (200, 80, 10), hours=48) == sv.GOOD
    bad = {"link_id": 1, "people": 200, "replied": 10, "buyers": 0}
    assert sv.verdict(bad, (200, 150, 60), hours=48) == sv.STOP
    same = {"link_id": 1, "people": 100, "replied": 50, "buyers": 10}
    assert sv.verdict(same, (100, 48, 9), hours=48) == sv.WAIT
    text = sv.report_text([{**same, "name": "Канал", "hours": 48.0,
                            "verdict": sv.WAIT, "average": {}}])
    assert "не больше, чем бывает от случайности" in text


def test_остальные_источники_складываются_без_себя():
    rows = [{"link_id": 1, "people": 10, "replied": 5, "buyers": 1},
            {"link_id": 2, "people": 20, "replied": 10, "buyers": 2},
            {"link_id": 3, "people": 30, "replied": 15, "buyers": 3}]
    assert sv.rest_of(rows, 1) == (50, 25, 5)
    assert sv.rest_of(rows, 99) == (60, 30, 6)


def test_средний_заказ_по_валютам():
    money = {"UAH": {"orders": 2, "cents": 100000},
             "USD": {"orders": 0, "cents": 0}}
    assert sv.average_order(money) == {"UAH": 50000}


def test_экран_говорит_с_чем_сравнивает():
    rows = [{"link_id": 1, "name": "Канал", "people": 200, "replied": 150,
             "buyers": 60, "hours": 48.0, "verdict": sv.GOOD,
             "average": {"UAH": 50000}}]
    text = sv.report_text(rows)
    assert "Доливать" in text and "500 UAH" in text
    assert "вашими же" in text and "не предсказание будущего" in text
    assert "судить не о чем" in sv.report_text([])


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "source_verdict_handler.router" in main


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
    await p.execute("DELETE FROM bot_sales_orders WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_deep_links WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


def test_вердикт_считается_по_настоящим_переходам(pool):
    _run(_clean(pool))
    _run(pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active)"
        " VALUES($1,$2,$3,'sv_bot',TRUE) ON CONFLICT (bot_id) DO NOTHING",
        BOT_ID, OWNER, f"1:sv-test-{BOT_ID}"))
    persona = _run(pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active)"
        " VALUES($1,$2,'Пекарня','UAH',TRUE) RETURNING id", OWNER, BOT_ID))
    good = _run(pool.fetchval(
        "INSERT INTO bot_deep_links(bot_id, name, start_param)"
        " VALUES($1,'Хороший','good') RETURNING id", BOT_ID))
    bad = _run(pool.fetchval(
        "INSERT INTO bot_deep_links(bot_id, name, start_param)"
        " VALUES($1,'Пустой','bad') RETURNING id", BOT_ID))
    uid = 7_931_000
    for link, people, writers, buyers in ((good, 40, 30, 12), (bad, 40, 2, 0)):
        for i in range(people):
            uid += 1
            _run(pool.execute(
                "INSERT INTO deep_link_visits(link_id, user_id, visited_at)"
                " VALUES($1,$2, NOW() - INTERVAL '3 days')", link, uid))
            if i < writers:
                _run(pool.execute(
                    "INSERT INTO bot_sales_dialogs(owner_id, bot_id, persona_id,"
                    " customer_chat_id, msg_count, last_at)"
                    " VALUES($1,$2,$3,$4,3,NOW())", OWNER, BOT_ID, persona, uid))
            if i < buyers:
                _run(pool.execute(
                    "INSERT INTO bot_sales_orders(owner_id, bot_id, persona_id,"
                    " customer_chat_id, total_cents, currency, status, created_at)"
                    " VALUES($1,$2,$3,$4,60000,'UAH','done',NOW())",
                    OWNER, BOT_ID, persona, uid))
    rows = {r["name"]: r for r in _run(sv.report(pool, OWNER))}
    assert rows["Хороший"]["people"] == 40 and rows["Хороший"]["buyers"] == 12
    assert rows["Хороший"]["verdict"] == sv.GOOD
    assert rows["Пустой"]["verdict"] == sv.STOP
    assert rows["Хороший"]["average"] == {"UAH": 60000}
    assert rows["Пустой"]["average"] == {}
    fresh = _run(sv.report(pool, OWNER,
                           now=dt.datetime.now(dt.timezone.utc)
                           - dt.timedelta(days=3)))
    assert {r["verdict"] for r in fresh} == {sv.EARLY}, (
        "в первые сутки после перехода вердикта нет")


def test_диалог_другого_владельца_не_считается_ответом(pool):
    """Старая строка с тем же bot/customer не даёт читать чужой итог."""
    async def scenario():
        owner, foreign_owner = OWNER + 101, OWNER + 102
        bot_id = BOT_ID + 101
        own_customer, stale_customer, silent_customer = 7_932_101, 7_932_102, 7_932_103
        async with pool.acquire() as conn:
            tx = conn.transaction()
            await tx.start()
            try:
                await conn.execute(
                    "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active)"
                    " VALUES($1,$2,$3,'sv_owner_fixture',TRUE)",
                    bot_id, owner, f"1:sv-owner-fixture-{bot_id}")
                link = await conn.fetchval(
                    "INSERT INTO bot_deep_links(bot_id, name, start_param)"
                    " VALUES($1,'Синтетический источник','fixture') RETURNING id", bot_id)
                for uid in (own_customer, stale_customer, silent_customer):
                    await conn.execute(
                        "INSERT INTO deep_link_visits(link_id, user_id, visited_at)"
                        " VALUES($1,$2,NOW()-INTERVAL '3 days')", link, uid)
                await conn.execute(
                    "INSERT INTO bot_sales_dialogs(owner_id,bot_id,customer_chat_id,msg_count)"
                    " VALUES($1,$2,$3,3),($1,$2,$4,0)",
                    owner, bot_id, own_customer, silent_customer)
                # Свои заказы остаются в отчёте, даже если у второго клиента
                # нет своего диалога; чужой заказ не должен менять итог.
                await conn.execute(
                    "INSERT INTO bot_sales_orders(owner_id,bot_id,customer_chat_id,"
                    " total_cents,currency,status)"
                    " VALUES($1,$3,$4,12000,'UAH','done'),"
                    " ($1,$3,$5,4000,'USD','done'),($2,$3,$6,99999,'UAH','done')",
                    owner, foreign_owner, bot_id, own_customer, stale_customer, silent_customer)
                before = (await sv.report(conn, owner))[0]
                assert before["people"] == 3 and before["replied"] == 1
                assert before["buyers"] == 2 and before["average"] == {"UAH": 12000, "USD": 4000}
                # Миграция v204 допускает такую строку: bot/customer уникальны,
                # но owner_id не связан с текущим владельцем бота.
                await conn.execute(
                    "INSERT INTO bot_sales_dialogs(owner_id,bot_id,customer_chat_id,msg_count)"
                    " VALUES($1,$2,$3,9)", foreign_owner, bot_id, stale_customer)
                after = (await sv.report(conn, owner))[0]
                assert after["people"] == before["people"]
                assert after["buyers"] == before["buyers"]
                assert after["average"] == before["average"]
                assert after["replied"] == before["replied"]
                assert after["verdict"] == before["verdict"]
                assert await sv.report(conn, foreign_owner) == []
            finally:
                await tx.rollback()

    _run(scenario())
