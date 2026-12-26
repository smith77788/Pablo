"""Карта потерь по часам: считает только свои числа (изобретение №33).

Границы, которые здесь стерегутся:

  * час, по которому мало данных, не оценивается вовсе и так и помечен;
  * мерило — верхняя треть часов, а не один удачный час;
  * потеря названа оценкой «если бы покупали как в лучшие часы», а не
    обещанием денег;
  * чеки складываются по валютам;
  * при нехватке данных карта прямо говорит, что считать не из чего, и
    ничего не выдумывает;
  * время считается в часовом поясе владельца.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import pathlib

import pytest

from services import hour_map as hm

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_927_777
BOT_ID = 7_927_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def _cells(spec):
    out = {}
    for (dow, hour, dialogs, orders, cents) in spec:
        out[(dow, hour)] = {"dialogs": dialogs, "orders": orders,
                            "money": {"UAH": cents} if cents else {}}
    return out


def test_час_без_данных_не_оценивается():
    rows = hm.hours(_cells([(0, 10, 20, 10, 100000), (0, 20, 3, 0, 0)]))
    thin = [r for r in rows if r["hour"] == 20][0]
    assert thin["enough"] is False and thin["share"] is None, (
        "по трём диалогам вывода не делают")
    rich = [r for r in rows if r["hour"] == 10][0]
    assert rich["enough"] is True and abs(rich["share"] - 0.5) < 1e-9


def test_мерило_это_верхняя_треть_а_не_один_удачный_час():
    rows = hm.hours(_cells([(0, 9, 10, 9, 90000), (0, 10, 10, 5, 50000),
                            (0, 11, 10, 5, 50000), (0, 12, 10, 1, 10000)]))
    best = hm.good_share(rows)
    assert best is not None and abs(best - 0.9) < 1e-9
    assert hm.good_share(hm.hours(_cells([(0, 9, 10, 9, 90000)]))) is None, (
        "двух часов мало, чтобы называть час лучшим")


def test_потеря_названа_оценкой_и_считается_в_одной_валюте():
    cells = _cells([(0, 9, 10, 9, 90000), (0, 10, 10, 5, 50000),
                    (0, 11, 10, 5, 50000), (0, 12, 20, 2, 20000)])
    rows = hm.hours(cells)
    checks = hm.average_check(cells)
    assert set(checks) == {"UAH"}
    top = hm.losses(rows, hm.good_share(rows), checks)
    assert top and top[0]["hour"] == 12
    assert top[0]["currency"] == "UAH" and top[0]["cents"] > 0
    text = hm.map_text(rows, hm.good_share(rows), checks, top)
    assert "оценка по вашим же числам" in text
    assert "Не обещание денег" in text or "не обещание денег" in text
    assert "упущено примерно" in text


def test_чеки_разных_валют_не_смешиваются():
    cells = {(0, 9): {"dialogs": 10, "orders": 2, "money": {"UAH": 20000}},
             (0, 10): {"dialogs": 10, "orders": 2, "money": {"USD": 10000}}}
    checks = hm.average_check(cells)
    assert checks == {"UAH": 10000, "USD": 5000}, (
        "чек — деньги на заказы той же валюты, а не на часы")


def test_мало_данных_карта_так_и_говорит():
    rows = hm.hours(_cells([(0, 9, 10, 2, 20000)]))
    text = hm.map_text(rows, hm.good_share(rows), {}, [])
    assert "Данных пока мало" in text and "Ничего не выдумываю" in text
    assert "считать не из чего" in hm.map_text([], None, {}, [])


def test_час_считается_в_поясе_владельца():
    at = dt.datetime(2026, 12, 21, 23, 30, tzinfo=dt.timezone.utc)   # понедельник
    assert hm._slot(at, 0) == (0, 23)
    assert hm._slot(at, 3) == (1, 2), "у владельца с +3 это уже вторник"


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "hour_map_handler.router" in main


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
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


def test_карта_строится_на_настоящих_диалогах_и_заказах(pool):
    _run(_clean(pool))
    _run(pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active)"
        " VALUES($1,$2,$3,'hm_bot',TRUE) ON CONFLICT (bot_id) DO NOTHING",
        BOT_ID, OWNER, f"1:hm-test-{BOT_ID}"))
    persona = _run(pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active,"
        " tz_offset) VALUES($1,$2,'Пекарня','UAH',TRUE,0) RETURNING id",
        OWNER, BOT_ID))
    base = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)
    good = base.replace(hour=12, minute=0)
    noon = base.replace(hour=13, minute=0)
    other = base.replace(hour=14, minute=0)
    bad = base.replace(hour=22, minute=0)
    chat = 7_927_000
    for moment, dialogs, orders in ((good, 12, 9), (noon, 12, 8), (other, 12, 8),
                                    (bad, 12, 1)):
        for i in range(dialogs):
            chat += 1
            _run(pool.execute(
                "INSERT INTO bot_sales_dialogs(owner_id, bot_id, persona_id,"
                " customer_chat_id, created_at, last_at)"
                " VALUES($1,$2,$3,$4,$5,$5)", OWNER, BOT_ID, persona, chat, moment))
        for i in range(orders):
            _run(pool.execute(
                "INSERT INTO bot_sales_orders(owner_id, bot_id, persona_id,"
                " customer_chat_id, total_cents, currency, status, created_at)"
                " VALUES($1,$2,$3,$4,50000,'UAH','done',$5)",
                OWNER, BOT_ID, persona, chat, moment))
    data = _run(hm.report(pool, OWNER))
    hours = {(r["dow"], r["hour"]): r for r in data["rows"]}
    assert hours[(good.weekday(), 12)]["dialogs"] == 12
    assert hours[(good.weekday(), 12)]["orders"] == 9
    assert hours[(bad.weekday(), 22)]["orders"] == 1
    assert data["checks"].get("UAH") == 50000, "средний чек по своей валюте"
    text = hm.digest_text(data)
    assert "22:00" in text and "оценка по вашим же числам" in text
