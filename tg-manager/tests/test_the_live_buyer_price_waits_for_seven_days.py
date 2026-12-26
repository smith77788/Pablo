"""Цена живого покупателя: доля оставшихся ждёт семь дней (изобретение №39).

Границы, которые здесь стерегутся:

  * «остался» считается только среди тех, кому уже есть семь дней; пришедшие
    вчера в долю не идут, и экран это говорит;
  * человек принадлежит ссылке, по которой пришёл впервые;
  * цена живого покупателя считается только с расходом, названным владельцем;
  * нет покупателей — цена не выдумывается, а названа неизвестной;
  * суммы складываются по валютам.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import live_buyer as lb

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_930_777
BOT_ID = 7_930_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_доля_оставшихся_ждёт_семь_дней():
    assert lb.stayed_share(3, 10) == 0.3
    assert lb.stayed_share(0, 0) is None, "никому нет семи дней — доли нет"
    assert lb.stayed_share(5, 0) is None


def test_цена_покупателя_только_с_расходом():
    assert lb.cost_per_buyer(300000, 3) == 100000
    assert lb.cost_per_buyer(0, 3) is None, "расхода не называли — цены нет"
    assert lb.cost_per_buyer(300000, 0) is None, "покупателей нет — делить не на что"


def test_расход_словами_разбирается_или_не_разбирается():
    assert lb.parse_spend("1500 грн") == (150000, "UAH")
    assert lb.parse_spend("1 500,50 ₴") == (150050, "UAH")
    assert lb.parse_spend("300 $") == (30000, "USD")
    assert lb.parse_spend("дорого") is None, "непонятое не достраиваем"


def test_экран_говорит_про_рано_и_про_невыдуманное():
    early = [{"link_id": 1, "name": "Канал", "came": 10, "settled": 0, "stayed": 0,
              "wrote": 2, "buyers": 0, "money": {}, "spent_cents": 0,
              "spent_currency": "", "per_buyer": None, "share": None}]
    text = lb.report_text(early)
    assert "ещё рано считать" in text
    assert "расход по этой ссылке вы не называли" in text
    paid = [{**early[0], "settled": 10, "stayed": 4, "share": 0.4,
             "buyers": 0, "spent_cents": 300000, "spent_currency": "UAH"}]
    assert "цена живого покупателя" in lb.report_text(paid)
    assert "делить не на что" in lb.report_text(paid)
    assert "никто не приходил" in lb.report_text([])


def test_имена_ссылок_ведут_к_своим_номерам():
    rows = [{"link_id": 7, "name": "Канал Оли"}, {"link_id": 8, "name": ""}]
    assert lb.links_of(rows) == {"канал оли": 7}


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "live_buyer_handler.router" in main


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
    await p.execute("DELETE FROM bot_users WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM bot_deep_links WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM platform_settings WHERE key=$1",
                    lb.SPEND_KEY % OWNER)


def test_цепочка_считается_по_настоящим_переходам(pool):
    _run(_clean(pool))
    _run(pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active)"
        " VALUES($1,$2,$3,'lb_bot',TRUE) ON CONFLICT (bot_id) DO NOTHING",
        BOT_ID, OWNER, f"1:lb-test-{BOT_ID}"))
    persona = _run(pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active)"
        " VALUES($1,$2,'Пекарня','UAH',TRUE) RETURNING id", OWNER, BOT_ID))
    link = _run(pool.fetchval(
        "INSERT INTO bot_deep_links(bot_id, name, start_param)"
        " VALUES($1,'Канал Оли','olya') RETURNING id", BOT_ID))
    old = "NOW() - INTERVAL '20 days'"
    fresh = "NOW() - INTERVAL '1 day'"
    users = [(7_930_001, old, False), (7_930_002, old, True),
             (7_930_003, fresh, False)]
    for uid, when, blocked in users:
        _run(pool.execute(
            f"INSERT INTO deep_link_visits(link_id, user_id, visited_at)"
            f" VALUES($1,$2,{when})", link, uid))
        _run(pool.execute(
            f"INSERT INTO bot_users(bot_id, user_id, first_seen, last_seen,"
            f" is_blocked) VALUES($1,$2,{when},{when},$3)", BOT_ID, uid, blocked))
    _run(pool.execute(
        "INSERT INTO bot_sales_dialogs(owner_id, bot_id, persona_id,"
        " customer_chat_id, msg_count, last_at) VALUES($1,$2,$3,$4,4,NOW())",
        OWNER, BOT_ID, persona, 7_930_001))
    _run(pool.execute(
        "INSERT INTO bot_sales_orders(owner_id, bot_id, persona_id,"
        " customer_chat_id, total_cents, currency, status, created_at)"
        " VALUES($1,$2,$3,$4,120000,'UAH','done',NOW())",
        OWNER, BOT_ID, persona, 7_930_001))
    rows = _run(lb.report(pool, OWNER))
    assert len(rows) == 1
    row = rows[0]
    assert row["came"] == 3
    assert row["settled"] == 2, "вчерашний в долю не идёт"
    assert row["stayed"] == 1, "заблокировавший бота не остался"
    assert row["wrote"] == 1 and row["buyers"] == 1
    assert row["money"] == {"UAH": 120000}
    assert row["per_buyer"] is None, "расхода ещё не называли"
    _run(lb.set_spend(pool, OWNER, int(link), 300000, "UAH"))
    row = _run(lb.report(pool, OWNER))[0]
    assert row["per_buyer"] == 300000, "один покупатель за 3000 грн"
    assert "живой покупатель обошёлся" in lb.report_text([row])
