"""Изобретение №50: квартал передаёт продажу, а не клиента.

Границы, которые здесь стерегутся:

  * пока владелец не вступил, квартала для него нет;
  * себя соседом не предлагаем, пустой квартал за сеть не выдаём;
  * сосед предлагается, только если товар у него в наличии и с ценой;
  * покупатель передаётся ссылкой, а не контактом;
  * проверенность — факты, а не звёзды;
  * квартал ничего не берёт за передачу.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import trade_quarter as tq

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER_A, OWNER_B, OWNER_C = 50_500_001, 50_500_002, 50_500_003
BOT_A, BOT_B, BOT_C = 50_509_001, 50_509_002, 50_509_003
QUARTER = "Левый берег, шины"
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_название_квартала_не_придумывается():
    assert tq.valid_name("  Левый берег, шины ") == "Левый берег, шины"
    assert tq.valid_name("ab") == "", "слишком коротко — не название"
    assert tq.valid_name("<b>рынок</b>") == "", "разметку в название не пускаем"


def test_без_квартала_соседей_не_видно():
    off = tq.screen_text("")
    assert "ни в каком квартале" in off and "/quarter" in off
    assert "ничего не берёт за передачу" in off, "про комиссию сказано сразу"


def test_проверенность_это_факты_а_не_звёзды():
    said = tq.trust_text(12, QUARTER)
    assert "подтверждённых заказов: 12" in said
    assert "★" not in said and "рейтинг" not in said.lower()
    assert "заказов пока нет" in tq.trust_text(0, QUARTER)


def test_покупателю_уходит_ссылка_а_не_его_данные():
    offer = {"name": "Резина R16", "price_cents": 90000, "currency": "UAH",
             "seller": "Шины у моста", "link": "https://t.me/most_bot?start=site"}
    said = tq.hand_over_text(offer)
    assert "https://t.me/most_bot?start=site" in said and "900 UAH" in said
    for leak in ("телефон", "chat_id", "переписк"):
        assert leak not in said.lower()


def test_пустой_квартал_не_выдаётся_за_сеть():
    said = tq.screen_text(QUARTER, {"quarter": QUARTER, "members": 0, "offers": []})
    assert "Витрин в квартале, кроме вашей: 0" in said
    assert "Придумывать «похожее» не буду" in said


def test_дверь_квартала_на_месте():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "trade_quarter_handler.router" in main


def test_себя_соседом_не_предлагаем(pool):
    _run(_clean(pool))
    _run(tq.join(pool, OWNER_A, QUARTER))
    _run(tq.join(pool, OWNER_B, QUARTER))
    _run(tq.join(pool, OWNER_C, "Правый берег"))
    mates = _run(tq.members(pool, QUARTER, without=OWNER_A))
    assert mates == [OWNER_B], "в соседях только свой квартал и не сам владелец"


def test_сосед_без_товара_в_наличии_не_предлагается(pool):
    _run(_clean(pool))
    _run(tq.join(pool, OWNER_A, QUARTER))
    _run(tq.join(pool, OWNER_B, QUARTER))
    _run(_seed(pool, OWNER_B, BOT_B, "most_bot", "bbbbbb22", True, 90000,
               in_stock=False))
    found = _run(tq.neighbours_with(pool, OWNER_A, "резина R16"))
    assert found["quarter"] == QUARTER and found["members"] == 1
    assert found["offers"] == [], "нет в наличии — не сосед с товаром"


def test_сосед_с_товаром_приходит_с_фактами(pool):
    _run(_clean(pool))
    _run(tq.join(pool, OWNER_A, QUARTER))
    _run(tq.join(pool, OWNER_B, QUARTER))
    _run(_seed(pool, OWNER_B, BOT_B, "most_bot", "bbbbbb22", True, 90000))
    found = _run(tq.neighbours_with(pool, OWNER_A, "резина R16"))
    assert len(found["offers"]) == 1
    offer = found["offers"][0]
    assert offer["price_cents"] == 90000
    assert offer["link"] == "https://t.me/most_bot?start=site"
    assert "подтверждённых заказов пока нет" in offer["trust"]


def test_не_вступивший_соседей_не_получает(pool):
    _run(_clean(pool))
    _run(_seed(pool, OWNER_B, BOT_B, "most_bot", "bbbbbb22", True, 90000))
    _run(tq.join(pool, OWNER_B, QUARTER))
    found = _run(tq.neighbours_with(pool, OWNER_A, "резина R16"))
    assert found == {"quarter": "", "members": 0, "offers": []}


# --- живой Postgres --------------------------------------------------------

async def _seed(p, owner, bot_id, username, slug, published, cents, in_stock=True):
    await p.execute(
        "INSERT INTO managed_bots (bot_id, added_by, username, is_active, token)"
        " VALUES ($1, $2, $3, TRUE, $4)", bot_id, owner, username,
        f"test-only-not-a-real-token-{bot_id}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas (owner_id, bot_id, name, company_name, city)"
        " VALUES ($1, $2, 'Продавец', 'Шины у моста', 'Киев') RETURNING id", owner, bot_id)
    await p.execute(
        "INSERT INTO bot_sales_products (owner_id, persona_id, name, description,"
        " price_cents, currency, is_active, in_stock)"
        " VALUES ($1, $2, 'Резина R16 зимняя', 'комплект', $3, 'UAH', TRUE, $4)",
        owner, persona, cents, in_stock)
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
    for owner in (OWNER_A, OWNER_B, OWNER_C):
        await p.execute("DELETE FROM bot_sales_products WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM crm_sites WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM managed_bots WHERE added_by=$1", owner)
        await p.execute("DELETE FROM platform_settings WHERE key=$1", tq.SETTING % owner)
