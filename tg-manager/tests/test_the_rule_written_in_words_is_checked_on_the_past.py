"""Настройка словами: правило проверяется на прошлых заказах (изобретение №27).

«Заказы из Киева — Оле, крупные — мне» становится правилом, но только после
проверки на том, что уже было. Границы, которые здесь стерегутся:

  * распознаётся ровно то, что понято: город и сумма. Непонятая часть фразы
    так и возвращается непонятой, а не достраивается;
  * имя получателя должно совпасть с человеком команды («мне» — владелец);
    не совпало — правило не сохраняется и сказано, кого не нашли;
  * вместе с правилом показывается, сколько заказов оно поймало бы, и
    правило, не поймавшее ни одного, прямо назвается не работающим;
  * «крупный» определяется по прошлым заказам владельца, а не числом с
    потолка;
  * правило выбирает получателя уведомления и ничего не меняет в заказах.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib

import pytest

from services import word_rules as wr

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_921_777
OLYA = 7_921_101
PETR = 7_921_102
BOT_ID = 7_921_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_фраза_владельца_разбирается_на_правила():
    rules = wr.parse("Заказы из Киева — Оле, крупные — мне")
    assert len(rules) == 2
    assert rules[0]["city"] == "киева" and rules[0]["to"] == "оле"
    assert rules[1]["big"] is True and rules[1]["to"] == "мне"
    one = wr.parse_one("заказы дороже 5000 — Петру")
    assert one["min_cents"] == 500000 and one["to"] == "петру"
    assert wr.parse_one("от 3 тыс — мне")["min_cents"] == 300000


def test_непонятое_не_достраивается():
    rule = wr.parse_one("если клиент симпатичный — Оле")
    assert rule["unknown"], "непонятое условие обязано вернуться непонятым"
    assert not rule["city"] and not rule["big"] and rule["min_cents"] is None


def test_получатель_ищется_среди_своих():
    members = [{"user_id": OLYA, "name": "Оля"}, {"user_id": PETR, "name": "Пётр"}]
    assert wr.resolve_to("оле", OWNER, members) == OLYA, "падеж имени — тот же человек"
    assert wr.resolve_to("мне", OWNER, members) == OWNER
    assert wr.resolve_to("васе", OWNER, members) is None, "чужое имя не угадываем"
    assert wr.resolve_to("петру", OWNER, members) == PETR, "«Петру» — это Пётр"
    assert wr.resolve_to("", OWNER, members) is None


def test_правило_ловит_по_городу_и_сумме():
    kyiv = {"total_cents": 100000, "contact": {"city": "Киев", "phone": "0671234567"}}
    lviv = {"total_cents": 900000, "contact": {"city": "Львов"}}
    city_rule = {"city": "киева", "min_cents": None, "big": False}
    assert wr.matches(city_rule, kyiv) and not wr.matches(city_rule, lviv)
    big_rule = {"city": "", "min_cents": None, "big": True}
    assert wr.matches(big_rule, lviv, big_cents=500000)
    assert not wr.matches(big_rule, kyiv, big_cents=500000)
    assert not wr.matches(big_rule, lviv, big_cents=None), (
        "без данных о прошлых заказах «крупный» не определён — правило молчит"
    )
    empty = {"city": "", "min_cents": None, "big": False}
    assert not wr.matches(empty, kyiv), "правило без условия не ловит всё подряд"


def test_экран_называет_неработающее_правило():
    rule = {"city": "киева", "min_cents": None, "big": False, "user_id": OLYA}
    text = wr.screen_text([rule], [{"hits": 0, "total": 20, "big_cents": None}])
    assert "не поймало бы ни одного" in text
    assert "похоже, правило не работает" in text
    ok = wr.screen_text([rule], [{"hits": 7, "total": 20, "big_cents": None}])
    assert "поймало бы 7 из последних 20" in ok
    assert "Заказы оно не меняет" in ok


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "word_rules_handler.router" in main
    desk = (ROOT / "services" / "sales_desk.py").read_text(encoding="utf-8")
    assert "word_rules" in desk, "правило никуда не применяется"
    team = (ROOT / "services" / "sales_team.py").read_text(encoding="utf-8")
    assert '"message", "order", "changed"' in team, (
        "названный правилом человек обязан получать заказ")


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
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM sales_team WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM platform_settings WHERE key=$1", wr.SETTING % OWNER)


async def _seed(p):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,$3,'wr_bot',TRUE) ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE",
        BOT_ID, OWNER, f"1:wr-test-{BOT_ID}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active) "
        "VALUES($1,$2,'Пекарня','UAH',TRUE) RETURNING id", OWNER, BOT_ID)
    await p.execute(
        "INSERT INTO sales_team(owner_id, user_id, role, name) VALUES($1,$2,'manager','Оля')"
        " ON CONFLICT DO NOTHING", OWNER, OLYA)
    chat = 7_921_000
    for i in range(10):
        chat += 1
        city = "Киев" if i % 2 == 0 else "Львов"
        await p.execute(
            "INSERT INTO bot_sales_orders(owner_id, bot_id, persona_id, customer_chat_id,"
            " total_cents, currency, status, contact)"
            " VALUES($1,$2,$3,$4,$5,'UAH','done',$6::jsonb)",
            OWNER, BOT_ID, persona, chat, 10000 * (i + 1),
            json.dumps({"city": city}))
    return int(persona)


def test_правило_сохраняется_с_проверкой(pool):
    _run(_seed(pool))
    res = _run(wr.add(pool, OWNER, "заказы из Киева — Оле, крупные — мне"))
    assert len(res["saved"]) == 2 and not res["skipped"]
    assert res["checks"][0]["hits"] == 5, (
        f"половина прошлых заказов из Киева: {res['checks'][0]}")
    assert res["checks"][1]["hits"] > 0, "крупные считаются по прошлым заказам"
    rules = _run(wr.load(pool, OWNER))
    assert len(rules) == 2 and int(rules[0]["user_id"]) == OLYA
    assert int(rules[1]["user_id"]) == OWNER


def test_неизвестное_имя_не_сохраняется(pool):
    _run(_seed(pool))
    res = _run(wr.add(pool, OWNER, "заказы из Киева — Васе"))
    assert res["saved"] == [] and res["skipped"], "неизвестного человека не выдумываем"
    assert "Васе" in res["skipped"][0]
    assert _run(wr.load(pool, OWNER)) == []


def test_заказ_уходит_тому_кого_назвали(pool):
    _run(_seed(pool))
    _run(wr.add(pool, OWNER, "заказы из Киева — Оле"))
    kyiv = {"total_cents": 50000, "contact": json.dumps({"city": "Киев"}), "note": ""}
    lviv = {"total_cents": 50000, "contact": json.dumps({"city": "Львов"}), "note": ""}
    assert _run(wr.route_order(pool, OWNER, kyiv)) == OLYA
    assert _run(wr.route_order(pool, OWNER, lviv)) is None, (
        "под правило не подходит — правила молчат, работает обычный порядок")
    assert _run(wr.forget(pool, OWNER)) == 1
    assert _run(wr.route_order(pool, OWNER, kyiv)) is None
