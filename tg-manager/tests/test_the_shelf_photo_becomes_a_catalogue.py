"""Каталог по фото полки: витрина становится прайсом, цены ставит человек (№11).

Запуск магазина упирался в прайс. Теперь продавец снимает полку, модель
перечисляет товары, а цены он наговаривает голосом. Здесь стерегутся границы,
без которых это стало бы опасным:

  * модель не ставит цены: позиции заводятся БЕЗ цены и ВЫКЛЮЧЕННЫМИ, поэтому
    ничего не может продаться за ноль;
  * цены разбираются только по уже заведённым названиям: со слуха товар не
    заводится, чтобы оговорка не стала позицией прайса;
  * существующий товар с тем же названием не трогаем;
  * сколько распознали, столько и пишем — счёт честный.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import shelf_catalog as sc

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_912_777
BOT_ID = 7_912_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_из_описания_берём_товары_а_не_цены():
    names = sc.names_from_description(
        "Медовик\nЭклеры — 100 грн\nНаполеон 250\nна фото витрина кондитерской\nМедовик")
    assert names == ["Медовик", "Эклеры", "Наполеон"], names
    assert all(not any(ch.isdigit() for ch in n) for n in names), (
        "цена из описания не должна попадать в название")


def test_цены_из_речи_по_известным_названиям():
    names = ["Медовик", "Эклеры"]
    assert sc.voice_prices("медовик полторы тысячи, эклеры по сто", names) == {
        "Медовик": 150000, "Эклеры": 10000}
    assert sc.voice_prices("медовик 1500 эклеры 100", names) == {
        "Медовик": 150000, "Эклеры": 10000}
    assert sc.voice_prices("медовик сто пятьдесят", names) == {"Медовик": 15000}
    assert sc.voice_prices("медовик вкусный", names) == {}, (
        "без числа цену ставить нельзя")
    assert sc.voice_prices("наполеон двести", names) == {}, (
        "товара с таким названием нет — со слуха его заводить нельзя")
    assert sc.voice_prices("", names) == {} and sc.voice_prices("медовик 100", []) == {}


def test_отчёт_честно_считает_и_предупреждает():
    text = sc.report([{"id": 1, "name": "Медовик"}], [{"id": 1, "name": "Медовик"}])
    assert "1 позиций" in text and "Медовик" in text
    assert "не продаётся" in text, "продавцу надо сказать, что без цены товар выключен"
    assert "не удалось" in sc.report([], [])


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "shelf_catalog_handler.router" in main, "/shelf не включён в бота"
    h = (ROOT / "bot" / "handlers" / "shelf_catalog.py").read_text(encoding="utf-8")
    # Цены голосом распознаются только локально (services/local_stt), текстом — как раньше.
    price = h[h.index("async def got_prices"): ]
    assert "_heard_prices(message, bot)" in price and "voice_prices(said" in price
    heard = h[h.index("async def _heard_prices"): h.index("async def got_prices")]
    assert "speech_ready()" in heard and "SPEECH_UNAVAILABLE" in heard
    assert heard.index("speech_ready()") < heard.index("bot.download"), "без распознавателя не скачивать"
    src = (ROOT / "services" / "shelf_catalog.py").read_text(encoding="utf-8")
    assert "Не пиши цены" in src or "не пиши цены" in src, "модель должна быть прямо предупреждена про цены"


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
    await p.execute("DELETE FROM bot_sales_products WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


async def _seed(p):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,$3,'shelf_bot',TRUE) ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE",
        BOT_ID, OWNER, f"1:shelf-{BOT_ID}")
    return int(await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency) "
        "VALUES($1,$2,'Кондитерская','uah') RETURNING id", OWNER, BOT_ID))


def test_позиции_без_цены_выключены(pool):
    persona = _run(_seed(pool))
    added = _run(sc.add_drafts(pool, persona, OWNER, ["Медовик", "Эклеры"]))
    assert len(added) == 2
    rows = _run(pool.fetch(
        "SELECT name, price_cents, is_active FROM bot_sales_products WHERE persona_id=$1 "
        "ORDER BY id", persona))
    assert [int(r["price_cents"]) for r in rows] == [0, 0]
    assert all(r["is_active"] is False for r in rows), (
        "товар без цены включён — он может продаться за ноль")
    assert len(_run(sc.waiting(pool, persona))) == 2


def test_цена_включает_товар_и_снимает_его_из_очереди(pool):
    persona = _run(_seed(pool))
    _run(sc.add_drafts(pool, persona, OWNER, ["Медовик", "Эклеры"]))
    names = [w["name"] for w in _run(sc.waiting(pool, persona))]
    done = _run(sc.apply_prices(pool, persona, sc.voice_prices("медовик 1500", names)))
    assert done == 1
    row = _run(pool.fetchrow(
        "SELECT price_cents, is_active FROM bot_sales_products "
        " WHERE persona_id=$1 AND lower(name)='медовик'", persona))
    assert int(row["price_cents"]) == 150000 and row["is_active"] is True
    left = [w["name"] for w in _run(sc.waiting(pool, persona))]
    assert left == ["Эклеры"]


def test_выключенный_владельцем_товар_голосом_не_включается(pool):
    """Позиция без пометки «с полки» — это решение владельца, и мы его не трогаем."""
    persona = _run(_seed(pool))
    _run(pool.execute(
        "INSERT INTO bot_sales_products(persona_id, owner_id, name, price_cents, is_active) "
        "VALUES($1,$2,'Медовик',0,FALSE)", persona, OWNER))
    assert _run(sc.waiting(pool, persona)) == [], (
        "чужая выключенная позиция попала в очередь «ждут цену»")
    assert _run(sc.apply_prices(pool, persona, {"Медовик": 150000})) == 0
    row = _run(pool.fetchrow(
        "SELECT is_active FROM bot_sales_products WHERE persona_id=$1", persona))
    assert row["is_active"] is False


def test_нулевую_цену_не_ставим(pool):
    persona = _run(_seed(pool))
    _run(sc.add_drafts(pool, persona, OWNER, ["Медовик"]))
    assert _run(sc.apply_prices(pool, persona, {"Медовик": 0})) == 0
    row = _run(pool.fetchrow(
        "SELECT price_cents, is_active FROM bot_sales_products WHERE persona_id=$1", persona))
    assert int(row["price_cents"]) == 0 and row["is_active"] is False


def test_существующий_товар_не_трогаем(pool):
    persona = _run(_seed(pool))
    _run(pool.execute(
        "INSERT INTO bot_sales_products(persona_id, owner_id, name, price_cents, is_active) "
        "VALUES($1,$2,'Медовик',99900,TRUE)", persona, OWNER))
    added = _run(sc.add_drafts(pool, persona, OWNER, ["Медовик", "Эклеры"]))
    assert [a["name"] for a in added] == ["Эклеры"]
    row = _run(pool.fetchrow(
        "SELECT price_cents, is_active FROM bot_sales_products "
        " WHERE persona_id=$1 AND lower(name)='медовик'", persona))
    assert int(row["price_cents"]) == 99900 and row["is_active"] is True, (
        "фото полки переписало цену уже заведённого товара")
