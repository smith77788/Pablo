"""Журнал доступа к клиенту: открытие оставляет след (изобретение №31).

Границы, которые здесь стерегутся:

  * запись ставит сама ручка, отдавшая клиента, — обойти её мимо кода нельзя;
  * сотрудник узнаёт о правиле, и ровно один раз;
  * в журнале нет текста переписки, только кто, когда и какой клиент;
  * «смотрел много, не работал» названо сигналом и поводом спросить, а не
    выводом о человеке;
  * свои собственные открытия владельца в сигнал не идут;
  * журнал ничего не закрывает и не ломает работу, если запись не легла.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import client_access_log as cal

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_925_777
OLYA = 7_925_101
PETR = 7_925_102
BOT_ID = 7_925_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def _rows(actor, n, worked=0, what=cal.VIEW):
    out = []
    for i in range(n):
        out.append({"actor": actor, "client": f"c{i}", "what": what, "why": "",
                    "at": None})
    for i in range(worked):
        out.append({"actor": actor, "client": f"c{i}", "what": cal.REPLY,
                    "why": "", "at": None})
    return out


def test_счёт_по_людям_считает_клиентов_а_не_нажатия():
    rows = _rows(OLYA, 3, worked=2) + _rows(OLYA, 3)   # те же клиенты второй раз
    stats = cal.by_actor(rows, OWNER)
    assert len(stats) == 1
    assert stats[0]["opened"] == 3, "один клиент — один раз, сколько ни открывай"
    assert stats[0]["worked"] == 2


def test_много_открытий_без_работы_это_сигнал_а_не_приговор():
    stats = cal.by_actor(_rows(OLYA, 12) + _rows(PETR, 12, worked=10), OWNER)
    ask = cal.worth_asking(stats)
    assert [r["actor"] for r in ask] == [OLYA], (
        "работавший с клиентами в сигнал не идёт")
    assert cal.worth_asking(cal.by_actor(_rows(OLYA, 5), OWNER)) == [], (
        "пяти открытий мало для любого вывода")
    text = cal.screen_text(_rows(OLYA, 12), stats, {OLYA: "Оля"}, OWNER)
    assert "Стоит спросить" in text and "а не вывод о нём" in text


def test_свои_открытия_владельца_в_сигнал_не_идут():
    stats = cal.by_actor(_rows(OWNER, 30), OWNER)
    assert stats[0]["own"] is True
    assert cal.worth_asking(stats) == [], "владелец смотрит своих клиентов"
    assert "вы" in cal.screen_text(_rows(OWNER, 30), stats, {}, OWNER)


def test_в_журнале_нет_текста_переписки():
    src = (ROOT / "services" / "client_access_log.py").read_text(encoding="utf-8")
    assert "history" not in src, "переписка в журнал попадать не должна"
    text = cal.screen_text(_rows(OLYA, 1), cal.by_actor(_rows(OLYA, 1), OWNER),
                           {OLYA: "Оля"}, OWNER)
    assert "Текста переписки в журнале нет" in text
    assert "никому ничего не закрывает" in text


def test_запись_ставят_сами_ручки():
    desk = (ROOT / "services" / "mini_app_sales_desk.py").read_text(encoding="utf-8")
    assert "client_access_log" in desk and "_cal.TAKE" in desk and "_cal.REPLY" in desk
    crm = (ROOT / "services" / "mini_app_crm.py").read_text(encoding="utf-8")
    assert "client_access_log" in crm and "_cal.VIEW" in crm, (
        "открытие переписки обязано записываться там, где её отдают")
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "client_access_handler.router" in main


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
    await p.execute("DELETE FROM activity_log WHERE owner_id=$1 AND event_type=$2",
                    OWNER, cal.EVENT)
    await p.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM platform_settings WHERE key=ANY($1::text[])",
                    [cal.TOLD_KEY % OLYA, cal.TOLD_KEY % PETR])


def test_открытие_ложится_в_журнал_и_читается(pool):
    _run(_clean(pool))
    _run(pool.execute(
        "INSERT INTO bot_sales_dialogs(owner_id, bot_id, customer_chat_id, last_at)"
        " VALUES($1,$2,$3,NOW())", OWNER, BOT_ID, 7_925_001))
    assert _run(cal.record_by_ids(pool, OLYA, BOT_ID, 7_925_001, cal.TAKE)) is True
    assert _run(cal.record_by_ids(pool, OLYA, BOT_ID, 7_925_999)) is False, (
        "чужого диалога нет — записи нет")
    rows = _run(cal.entries(pool, OWNER))
    assert len(rows) == 1 and rows[0]["actor"] == OLYA
    assert rows[0]["what"] == cal.TAKE and rows[0]["client"] == "7925001"
    assert rows[0]["at"] is not None


def test_о_правиле_говорят_один_раз(pool):
    _run(_clean(pool))
    first = _run(cal.notice_once(pool, PETR))
    assert first and "записываются" in first
    assert _run(cal.notice_once(pool, PETR)) is None, (
        "второй раз о правиле не напоминаем")


def test_неудачная_запись_не_ломает_работу(pool):
    class _Broken:
        async def execute(self, *a, **kw):
            raise RuntimeError("журнал недоступен")

    assert _run(cal.record(_Broken(), owner_id=OWNER, actor_id=OLYA,
                           client=1, what=cal.VIEW)) is False, (
        "запись не легла — это False, а не исключение в работу")
