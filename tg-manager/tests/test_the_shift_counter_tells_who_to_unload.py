"""Счётчик нагрузки смены: перекос видно заранее (изобретение №24).

Человек, который взял вдвое больше остальных и ни разу не отошёл, ошибётся
раньше других. Границы, которые здесь стерегутся:

  * «без перерыва» считается ПО АКТИВНОСТИ в диалогах, и экран так и говорит:
    табеля рабочего времени у нас нет, выдавать одно за другое нельзя;
  * подсказка «кого разгрузить» появляется только при реальном перекосе;
    при одном человеке или ровной смене подсказки нет вовсе;
  * экран только читает: ничего не переназначает.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
from datetime import datetime, timedelta, timezone

import pytest

from services import shift_load as sl

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_917_777
MATE_A = 7_917_101
MATE_B = 7_917_102
BOT_ID = 7_917_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def _marks(*minutes_ago: int) -> list:
    now = datetime.now(timezone.utc)
    return [now - timedelta(minutes=m) for m in minutes_ago]


def test_перерыв_разрывает_отрезок():
    # Две метки через 10 минут — это 10 минут работы подряд.
    assert sl.stretch_minutes(_marks(10, 0)) == 10
    # Промежуток больше перерыва делит смену: подряд — только длинный кусок.
    long_stretch = sl.stretch_minutes(_marks(600, 580, 560, 120, 90, 60))
    assert long_stretch == 60, f"после перерыва счёт начинается заново: {long_stretch}"
    assert sl.stretch_minutes(_marks(600, 540)) == 0, (
        "между метками час — это перерыв, а не работа подряд")
    assert sl.stretch_minutes([]) == 0
    assert sl.stretch_minutes(_marks(5)) == 0, "по одной метке о «подряд» сказать нечего"


def test_подсказка_только_при_реальном_перекосе():
    ровно = [{"user_id": MATE_A, "dialogs": 8, "hard": 1, "stretch_min": 0},
             {"user_id": MATE_B, "dialogs": 7, "hard": 0, "stretch_min": 0}]
    assert sl.overloaded(ровно) == [], "ровная смена подсказки не требует"
    перекос = [{"user_id": MATE_A, "dialogs": 12, "hard": 3, "stretch_min": 0},
               {"user_id": MATE_B, "dialogs": 2, "hard": 0, "stretch_min": 0}]
    assert sl.overloaded(перекос) == [MATE_A], (
        "среднее по всей смене человек тянет вверх сам — сравнивать надо с остальными")
    мало = [{"user_id": MATE_A, "dialogs": 4, "hard": 0, "stretch_min": 0},
            {"user_id": MATE_B, "dialogs": 1, "hard": 0, "stretch_min": 0}]
    assert sl.overloaded(мало) == [], "на четырёх диалогах перекоса ещё нет"
    один = [{"user_id": MATE_A, "dialogs": 30, "hard": 9, "stretch_min": 0}]
    assert sl.overloaded(один) == [], "одного человека разгружать некем"


def test_экран_не_выдаёт_активность_за_табель():
    rows = [{"user_id": MATE_A, "dialogs": 12, "hard": 3, "stretch_min": 300},
            {"user_id": MATE_B, "dialogs": 2, "hard": 0, "stretch_min": 10}]
    text = sl.text(rows, {MATE_A: "<b>Оля</b>", MATE_B: "Пётр"})
    assert "по активности" in text.lower(), "нельзя выдавать активность за рабочее время"
    assert "Табеля у нас нет" in text
    assert "<b>Оля</b>" not in text, "имена обязаны экранироваться"
    assert "подряд 5 ч 00 мин" in text
    assert "Стоит разгрузить" in text
    assert "переназначать сам я ничего не буду" in text.lower()
    assert "ни за кем не закреплено" in sl.text([])


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "shift_load_handler.router" in main
    handler = (ROOT / "bot" / "handlers" / "shift_load.py").read_text(encoding="utf-8")
    assert 'Command("shift")' in handler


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
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


async def _seed(p):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,$3,'sl_bot',TRUE) ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE",
        BOT_ID, OWNER, f"1:sl-test-{BOT_ID}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active) "
        "VALUES($1,$2,'Пекарня','UAH',TRUE) RETURNING id", OWNER, BOT_ID)
    now = datetime.now(timezone.utc)
    chat = 7_917_000
    for i in range(7):                       # у первого — семь диалогов, два тяжёлых
        chat += 1
        await p.execute(
            "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id,"
            " stage, prefs, handed_off, handed_off_at, assigned_user_id, msg_count, last_at)"
            " VALUES($1,$2,$3,$4,'consult',$5::jsonb,TRUE,now(),$6,1,$7)",
            BOT_ID, chat, OWNER, persona,
            '{"hard": true}' if i < 2 else '{}', MATE_A, now - timedelta(minutes=10 * i))
    for i in range(2):
        chat += 1
        await p.execute(
            "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id,"
            " stage, prefs, handed_off, handed_off_at, assigned_user_id, msg_count, last_at)"
            " VALUES($1,$2,$3,$4,'consult','{}'::jsonb,TRUE,now(),$5,1,$6)",
            BOT_ID, chat, OWNER, persona, MATE_B, now - timedelta(minutes=5 * i))
    # Позавчерашний диалог в сутки не входит.
    chat += 1
    await p.execute(
        "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id,"
        " stage, prefs, handed_off, handed_off_at, assigned_user_id, msg_count, last_at)"
        " VALUES($1,$2,$3,$4,'consult','{\"hard\": true}'::jsonb,TRUE,now(),$5,1,$6)",
        BOT_ID, chat, OWNER, persona, MATE_B, now - timedelta(days=3))
    return int(persona)


def test_нагрузка_считается_по_людям_за_сутки(pool):
    _run(_seed(pool))
    rows = _run(sl.rows(pool, OWNER))
    by = {r["user_id"]: r for r in rows}
    assert by[MATE_A]["dialogs"] == 7 and by[MATE_A]["hard"] == 2
    assert by[MATE_B]["dialogs"] == 2, "позавчерашний диалог в сутки не входит"
    assert by[MATE_B]["hard"] == 0
    assert by[MATE_A]["stretch_min"] == 60, (
        f"семь меток по десять минут — час подряд: {by[MATE_A]['stretch_min']}")
    assert sl.overloaded(rows) == [MATE_A]


def test_экран_ничего_не_меняет(pool):
    _run(_seed(pool))
    before = _run(pool.fetch(
        "SELECT customer_chat_id, assigned_user_id, prefs FROM bot_sales_dialogs"
        " WHERE owner_id=$1 ORDER BY customer_chat_id", OWNER))
    rows = _run(sl.rows(pool, OWNER))
    sl.text(rows, _run(sl.names_of(pool, OWNER, [r["user_id"] for r in rows])))
    after = _run(pool.fetch(
        "SELECT customer_chat_id, assigned_user_id, prefs FROM bot_sales_dialogs"
        " WHERE owner_id=$1 ORDER BY customer_chat_id", OWNER))
    assert [dict(r) for r in before] == [dict(r) for r in after], (
        "счётчик обязан только читать")
