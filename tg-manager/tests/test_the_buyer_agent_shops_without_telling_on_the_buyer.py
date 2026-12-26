"""Изобретение №45: закупщик обходит витрины, не рассказывая о покупателе.

Границы, которые здесь стерегутся:

  * обход идёт только по опубликованным витринам и товарам в наличии;
  * продавцам не уходит ничего о покупателе;
  * нашлось не то — так и сказано, похожее не подсовывается;
  * цены сравниваются внутри одной валюты;
  * равные цены — обе, выбор за человеком;
  * видно, сколько витрин обошли.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import buyer_agent as ba

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER_A, OWNER_B = 45_450_001, 45_450_002
BOT_A, BOT_B = 45_459_001, 45_459_002
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_пустой_запрос_не_превращается_в_догадку():
    assert ba.words_of("  ") == []
    said = ba.report_text("", {"words": [], "offers": [], "sites": 0})
    assert "Гадать не буду" in said


def test_разные_валюты_не_складываются_в_одну_кучу():
    offers = [{"price_cents": 90000, "currency": "UAH"},
              {"price_cents": 3000, "currency": "USD"}]
    picked, why = ba.best(offers)
    assert picked == [], "дешевле наугад не выбираем"
    assert "разных валютах" in why and "выбор за вами" in why


def test_равные_цены_обе():
    offers = [{"price_cents": 90000, "currency": "UAH"},
              {"price_cents": 90000, "currency": "UAH"},
              {"price_cents": 120000, "currency": "UAH"}]
    picked, why = ba.best(offers)
    assert len(picked) == 2 and "выбор за вами" in why


def test_дешевле_среди_одной_валюты():
    offers = [{"price_cents": 120000, "currency": "UAH"},
              {"price_cents": 90000, "currency": "UAH"}]
    picked, why = ba.best(offers)
    assert len(picked) == 1 and picked[0]["price_cents"] == 90000
    assert "низкая цена среди найденных" in why


def test_не_нашлось_значит_не_нашлось():
    said = ba.report_text("резина", {"words": ["резина"], "offers": [], "sites": 7})
    assert "ничего не нашлось" in said and "Обошёл витрин: 7" in said
    assert "Похожее подсовывать не буду" in said


def test_в_отчёте_видно_сколько_витрин_обошли():
    found = {"words": ["резина"], "sites": 12, "offers": [
        {"seller": "Шины", "city": "Киев", "name": "Резина R16", "price_cents": 90000,
         "currency": "UAH", "link": "https://t.me/shina_bot?start=site"}]}
    said = ba.report_text("резина", found)
    assert "Обошёл витрин: 12" in said and "Подошло предложений: 1" in said
    assert "Продавцам о вас не ушло ничего" in said


def test_ссылка_на_витрину_не_выдумывается():
    assert ba.link_of("shina_bot", "abcdef12") == "https://t.me/shina_bot?start=site"
    assert ba.link_of("", "abcdef12") == "/p/abcdef12", "без бота — публичная страница"
    assert ba.link_of("", "") == ""


def test_дверь_закупщика_на_месте():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "buyer_agent_handler.router" in main


def test_обход_только_по_опубликованным_витринам(pool):
    _run(_clean(pool))
    _run(_seed(pool, OWNER_A, BOT_A, "shina_a", "aaaaaa11", True, 90000, "UAH"))
    _run(_seed(pool, OWNER_B, BOT_B, "shina_b", "bbbbbb22", False, 50000, "UAH"))
    found = _run(ba.shop_around(pool, "резина R16"))
    assert [o["price_cents"] for o in found["offers"]] == [90000], (
        "неопубликованная витрина в обход не попадает, даже если там дешевле")
    picked, why = ba.best(found["offers"])
    assert len(picked) == 1 and "низкая цена среди найденных" in why


def test_товар_не_в_наличии_в_обход_не_идёт(pool):
    _run(_clean(pool))
    _run(_seed(pool, OWNER_A, BOT_A, "shina_a", "aaaaaa11", True, 90000, "UAH",
               in_stock=False))
    found = _run(ba.shop_around(pool, "резина R16"))
    assert found["offers"] == [] and found["sites"] >= 1


# --- живой Postgres --------------------------------------------------------

async def _seed(p, owner, bot_id, username, slug, published, cents, currency,
                in_stock=True):
    await p.execute(
        "INSERT INTO managed_bots (bot_id, added_by, username, is_active, token)"
        " VALUES ($1, $2, $3, TRUE, $4)", bot_id, owner, username,
        f"test-only-not-a-real-token-{bot_id}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas (owner_id, bot_id, name, company_name, city)"
        " VALUES ($1, $2, 'Продавец', 'Шины', 'Киев') RETURNING id", owner, bot_id)
    await p.execute(
        "INSERT INTO bot_sales_products (owner_id, persona_id, name, description,"
        " price_cents, currency, is_active, in_stock)"
        " VALUES ($1, $2, 'Резина R16 зимняя', 'комплект', $3, $4, TRUE, $5)",
        owner, persona, cents, currency, in_stock)
    await p.execute(
        "INSERT INTO crm_sites (owner_id, slug, published) VALUES ($1, $2, $3)",
        owner, slug, published)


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
    for owner in (OWNER_A, OWNER_B):
        await p.execute("DELETE FROM bot_sales_products WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM crm_sites WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM managed_bots WHERE added_by=$1", owner)
