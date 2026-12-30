"""Изобретение №1: покупки из любого чата — и это проверено, а не обещано.

В docs/INVENTIONS_50.md пункт 1 стоял со статусом ⬜ «не начато», хотя
встроенный поиск уже отвечает товарами сети: `net_search.inline_results`
собирает карточки, а `bot/handlers/share_cards.py` подмешивает их в ответ на
inline-запрос. Проверено это было только по частям: сама сборка карточек —
тестами `tests/test_net_search.py`, а ПРОВОДКА (две строки в обработчике,
без которых покупатель в чужом чате не видит ничего) — ничем.

Здесь стерегутся обещания самого изобретения:

  * запрос из любого чата отвечает товарами сети, а не только своей CRM;
  * показываются товары только тех продавцов, кто включил показ в поиске;
  * у каждой карточки есть кнопка, ведущая в личку продавца (иначе «оформить»
    некуда);
  * пустой запрос товарами не отвечает;
  * ответ не длиннее 50 карточек — Telegram отклоняет длиннее, и тогда
    покупатель не увидит НИЧЕГО.

Часть тестов — на настоящем Postgres (INFRAGRAM_TEST_DSN).
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HANDLER = (ROOT / "bot" / "handlers" / "share_cards.py").read_text("utf-8")
DOC = (ROOT / "docs" / "INVENTIONS_50.md").read_text("utf-8")

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
_OWNER = 990_991_701
_BUYER = 990_991_702


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_встроенный_поиск_подмешивает_товары_сети() -> None:
    """Без этих строк покупатель в чужом чате не видит сеть вовсе."""
    assert "net_search.inline_results(pool, query.query)" in HANDLER
    assert "query.query.strip()" in HANDLER, (
        "пустой запрос не должен уходить в поиск товаров")


def test_ответ_не_длиннее_предела_телеграма() -> None:
    """51 карточка — ошибка API, и покупатель не видит ни одной."""
    assert HANDLER.count("[:50]") >= 2


def test_статус_изобретения_1_соответствует_коду() -> None:
    """Статус ⬜ при работающем коде прячет готовое от владельца."""
    block = DOC.split("1. **Покупки из любого чата.**")[1].split("2. **")[0]
    assert "⬜" not in block, "код есть — статус обязан это говорить"
    assert "net_search" in block, "статус без ссылки на код ничего не стоит"


pytestmark_live = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute("DELETE FROM bot_sales_products WHERE persona_id IN "
                       "(SELECT id FROM bot_sales_personas WHERE owner_id=$1)", _OWNER)
    await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", _OWNER)
    await pool.execute("DELETE FROM managed_bots WHERE added_by=$1", _OWNER)
    await pool.execute("DELETE FROM seller_public WHERE owner_id=$1", _OWNER)


async def _seed(pool, *, in_search: bool):
    bot_id = 7_991_701
    await pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, first_name, "
        "is_active) VALUES($1,$2,'synthetic-not-a-token','synthetic_shop_bot',"
        "'Синтетический магазин',TRUE) "
        "ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE", bot_id, _OWNER)
    pid = await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, city) "
        "VALUES($1,$2,'Синтетический магазин','киев') RETURNING id", _OWNER, bot_id)
    await pool.fetchval(
        "INSERT INTO bot_sales_products(persona_id, owner_id, name, description, "
        "price_cents, currency, is_active, in_stock) "
        "VALUES($1,$2,'Пуховик зимний','тёплый пуховик',400000,'UAH',TRUE,TRUE) "
        "RETURNING id", pid, _OWNER)
    from services import net_search
    await net_search.set_in_search(pool, _OWNER, in_search)


@pytestmark_live
def test_покупатель_находит_товар_сети_из_чата():
    from services import net_search

    async def body():
        pool = await _pool()
        try:
            await _seed(pool, in_search=True)
            res = await net_search.inline_results(pool, "пуховик до 5000, киев")
            assert res, "товар продавца сети обязан находиться из чата"
            card = res[0]
            assert "Пуховик" in card.title
            rows = card.reply_markup.inline_keyboard if card.reply_markup else []
            urls = [b.url for row in rows for b in row if b.url]
            assert any("synthetic_shop_bot" in (u or "") for u in urls), (
                "без ссылки в личку продавца оформить заказ негде")
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


@pytestmark_live
def test_продавец_без_согласия_в_поиске_не_показывается():
    from services import net_search

    async def body():
        pool = await _pool()
        try:
            await _seed(pool, in_search=False)
            res = await net_search.inline_results(pool, "пуховик до 5000, киев")
            assert res == [], (
                "показ в поиске — согласие продавца, а не умолчание")
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


@pytestmark_live
def test_пустой_запрос_товарами_не_отвечает():
    from services import net_search

    async def body():
        pool = await _pool()
        try:
            await _seed(pool, in_search=True)
            assert await net_search.inline_results(pool, "   ") == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
