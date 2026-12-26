"""Смена по прогнозу: нагрузка измеряется, а не берётся из воздуха (№34).

Границы, которые здесь стерегутся:

  * нагрузку не измерить — расписание не строится вовсе, и сказано почему;
  * «сколько человек нужно» считается от измеренного предела, а не от нормы;
  * нехватка людей названа прямо, а не спрятана делением поровну;
  * час, где клиентов почти не бывает, в смену не ставится;
  * экран называет это прогнозом, который ломают праздник и реклама.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import shift_plan as sp

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_928_777
OLYA = 7_928_101
BOT_ID = 7_928_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_прогноз_это_среднее_по_неделям():
    cells = {(0, 10): {"dialogs": 80, "orders": 0, "money": {}},
             (0, 11): {"dialogs": 8, "orders": 0, "money": {}}}
    out = sp.forecast(cells, weeks=8)
    assert out[(0, 10)] == 10.0 and out[(0, 11)] == 1.0


def test_без_измеренной_нагрузки_расписание_не_строится():
    assert sp.plan({(0, 10): 10.0}, None, 3) == []
    text = sp.plan_text([], None, 3)
    assert "не из чего считать" in text
    assert "из воздуха я не возьму" in text


def test_людей_считают_от_измеренного_предела():
    assert sp.people_needed(10.0, 5.0) == 2
    assert sp.people_needed(11.0, 5.0) == 3, "остаток — это ещё человек"
    assert sp.people_needed(0.4, 5.0) == 0, "пустой час в смену не ставим"
    assert sp.people_needed(10.0, 0) == 0


def test_нехватка_людей_названа_прямо():
    rows = sp.plan({(0, 10): 20.0, (0, 11): 5.0}, 5.0, team=2)
    need = {r["hour"]: r for r in rows}
    assert need[10]["need"] == 4 and need[10]["short"] == 2
    assert need[11]["need"] == 1 and need[11]["short"] == 0
    text = sp.plan_text(rows, 5.0, team=2)
    assert "не хватает 2" in text
    assert "спрятать нехватку" in text
    assert "прогноз по прошлым неделям" in text
    assert "ничего не назначает само" in text


def test_соседние_часы_сливаются_в_отрезок():
    rows = sp.plan({(0, 10): 5.0, (0, 11): 5.0, (0, 12): 5.0, (0, 18): 5.0}, 5.0,
                   team=5)
    text = sp.plan_text(rows, 5.0, team=5)
    assert "10:00–13:00 — 1 чел." in text
    assert "18:00 — 1 чел." in text


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "shift_plan_handler.router" in main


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
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM sales_team WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


def test_нагрузка_меряется_по_настоящим_диалогам(pool):
    _run(_clean(pool))
    assert _run(sp.measured_capacity(pool, OWNER)) is None, (
        "ни одного закреплённого диалога — нагрузка неизвестна")
    _run(pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active)"
        " VALUES($1,$2,$3,'sp_bot',TRUE) ON CONFLICT (bot_id) DO NOTHING",
        BOT_ID, OWNER, f"1:sp-test-{BOT_ID}"))
    persona = _run(pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active,"
        " tz_offset) VALUES($1,$2,'Пекарня','UAH',TRUE,0) RETURNING id",
        OWNER, BOT_ID))
    chat = 7_928_000
    for i in range(6):
        chat += 1
        _run(pool.execute(
            "INSERT INTO bot_sales_dialogs(owner_id, bot_id, persona_id,"
            " customer_chat_id, assigned_user_id, created_at, last_at)"
            " VALUES($1,$2,$3,$4,$5, NOW() - INTERVAL '2 days',"
            " date_trunc('hour', NOW() - INTERVAL '2 days') + INTERVAL '10 minutes')",
            OWNER, BOT_ID, persona, chat, OLYA))
    assert _run(sp.measured_capacity(pool, OWNER)) == 6.0, (
        "шесть диалогов за один час — это измеренный предел")
    data = _run(sp.report(pool, OWNER))
    assert data["capacity"] == 6.0
    assert sp.digest_text(data)
