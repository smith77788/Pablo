"""Изобретение №38: авторам считают продажи, а ставку не выдумывают.

Границы, которые здесь стерегутся:

  * ставки нет — выплата не считается вовсе, ни нулём, ни «примерно»;
  * ставку словами владельца разбираем, а невнятную не принимаем;
  * считаются только подтверждённые продажи пришедших по ссылке;
  * суммы по валютам; ставка в другой валюте не пересчитывается курсом;
  * автор без продаж виден, а не прячется;
  * экран ничего не начисляет и не списывает.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import pathlib

import pytest

from services import author_payouts as ap

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 38_380_001
BOT_ID = 38_389_000
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_без_ставки_выплата_не_считается():
    assert ap.payout_of(None, 3, 300000, "UAH") is None
    said = ap.report_text([{"name": "Канал А", "param": "a", "people": 40, "orders": 3,
                            "money": {"UAH": 300000}}], None)
    assert "ставка не задана, сумму не считаю" in said
    assert "к выплате: 0" not in said, "ноль вместо неизвестного не ставим"


def test_ставку_словами_разбираем_а_невнятную_не_принимаем():
    assert ap.parse_rate("10%") == {"kind": "percent", "value": 10.0}
    assert ap.parse_rate("50 UAH") == {"kind": "fixed", "value": 50.0, "currency": "UAH"}
    for bad in ("щедро", "много", "0%", "120%", "-5 UAH", "50"):
        assert ap.parse_rate(bad) is None, f"принято невнятное: {bad}"


def test_процент_и_сумма_считаются_по_своему():
    pct = ap.payout_of({"kind": "percent", "value": 10}, 3, 300000, "UAH")
    assert pct == 30000
    fixed = ap.payout_of({"kind": "fixed", "value": 50, "currency": "UAH"}, 3, 300000, "UAH")
    assert fixed == 15000, "сумма за каждую продажу, а не за всё сразу"


def test_ставка_в_другой_валюте_не_пересчитывается_курсом():
    assert ap.payout_of({"kind": "fixed", "value": 50, "currency": "UAH"},
                        2, 20000, "USD") is None


def test_автор_без_продаж_виден():
    said = ap.report_text([{"name": "Канал Б", "param": "b", "people": 90, "orders": 0,
                            "money": {}}], {"kind": "percent", "value": 10})
    assert "Канал Б" in said and "пришло 90" in said and "продаж 0" in said


def test_экран_ничего_не_начисляет():
    said = ap.report_text([{"name": "Канал А", "param": "a", "people": 10, "orders": 1,
                            "money": {"UAH": 100000}}], {"kind": "percent", "value": 10})
    assert "ничего никому не начисляет и не списывает" in said
    assert "к выплате: 100 UAH" in said


def test_дверь_оплаты_авторам_на_месте():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "author_payouts_handler.router" in main


def test_считаются_только_подтверждённые_продажи_по_ссылке(pool):
    _run(_clean(pool))
    now = dt.datetime.now(dt.timezone.utc)
    _run(pool.execute(
        "INSERT INTO managed_bots (bot_id, added_by, username, is_active, token)"
        " VALUES ($1, $2, 'author_bot', TRUE, $3)", BOT_ID, OWNER,
        f"test-only-not-a-real-token-{BOT_ID}"))
    good = _run(pool.fetchval(
        "INSERT INTO bot_deep_links (bot_id, name, start_param)"
        " VALUES ($1, 'Канал А', 'aut-a') RETURNING id", BOT_ID))
    empty = _run(pool.fetchval(
        "INSERT INTO bot_deep_links (bot_id, name, start_param)"
        " VALUES ($1, 'Канал Б', 'aut-b') RETURNING id", BOT_ID))
    buyer, canceller, looker = OWNER + 11, OWNER + 12, OWNER + 13
    for uid, link in ((buyer, good), (canceller, good), (looker, empty)):
        _run(pool.execute(
            "INSERT INTO deep_link_visits (link_id, user_id, visited_at)"
            " VALUES ($1, $2, $3)", link, uid, now - dt.timedelta(days=2)))
    for uid, status in ((buyer, "confirmed"), (canceller, "cancelled")):
        _run(pool.execute(
            "INSERT INTO bot_sales_orders (owner_id, bot_id, customer_chat_id,"
            " total_cents, currency, status, created_at)"
            " VALUES ($1, $2, $3, 300000, 'UAH', $4, $5)",
            OWNER, BOT_ID, uid, status, now - dt.timedelta(days=1)))
    rows = {a["name"]: a for a in _run(ap.by_author(pool, OWNER))}
    assert rows["Канал А"]["orders"] == 1, "отменённый заказ автору не засчитан"
    assert rows["Канал А"]["money"] == {"UAH": 300000}
    assert rows["Канал Б"]["orders"] == 0 and rows["Канал Б"]["people"] == 1


def test_ставка_владельца_запоминается_и_читается(pool):
    _run(_clean(pool))
    assert _run(ap.rate_of(pool, OWNER)) is None
    assert _run(ap.set_rate(pool, OWNER, "10%")) == {"kind": "percent", "value": 10.0}
    assert _run(ap.rate_of(pool, OWNER)) == {"kind": "percent", "value": 10.0}
    assert _run(ap.set_rate(pool, OWNER, "щедро")) is None, "невнятное не сохраняем"
    assert _run(ap.rate_of(pool, OWNER)) == {"kind": "percent", "value": 10.0}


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
    await p.execute("DELETE FROM deep_link_visits WHERE link_id IN"
                    " (SELECT id FROM bot_deep_links WHERE bot_id=$1)", BOT_ID)
    await p.execute("DELETE FROM bot_deep_links WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM bot_sales_orders WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE added_by=$1", OWNER)
    await p.execute("DELETE FROM platform_settings WHERE key=$1", ap.RATE_KEY % OWNER)
