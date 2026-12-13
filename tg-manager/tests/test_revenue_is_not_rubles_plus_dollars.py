"""Выручка менеджера продаж складывается ПО ВАЛЮТАМ, а не в одно число.

У каждого заказа своя валюта (`bot_sales_orders.currency`, схема v204), а сводка
менеджера делала `SUM(total_cents)` по всем подтверждённым заказам сразу. У
владельца, продающего и за рубли, и за доллары, «Выручка» была суммой рублей с
долларами — красивым и неверным числом, по которому судят, работает ли продавец.
Экран при этом печатал его вообще без валюты («Выручка 1250.00»), то есть даже
при одной валюте не говорил, в чём она.

Тот же разрыв уже закрывали у воронки сделок (`pipeline()` отдаёт
`by_currency`) — это второе место того же класса, и CLAUDE.md называет его
прямо.

Одно число сервер отдаёт ТОЛЬКО когда валюта одна; при нескольких — None, и
экран обязан показать разбивку, а не сумму, которой не существует.
"""
from __future__ import annotations

import os

import pytest

from services import bot_sales_persona as bsp

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


def test_the_engine_groups_by_currency():
    import inspect
    src = inspect.getsource(bsp.persona_stats)
    assert "GROUP BY" in src
    assert "revenue_by_currency" in src
    # Единое «итого» только при одной валюте.
    assert "len(by_currency) == 1" in src


def test_the_screen_never_prints_a_sum_without_its_currency():
    import pathlib
    js = (pathlib.Path(__file__).resolve().parent.parent
          / "mini_app" / "screens" / "sales_manager.js").read_text(encoding="utf-8")
    start = js.index("async function spStats")
    body = js[start: js.index("\nasync function ", start + 10)]
    assert "revenue_by_currency" in body
    assert "'Выручка, ' + byCur[0].currency" in body
    assert "byCur.length > 1" in body
    assert "одной суммы у них нет" in body
    # Старая форма — голое число без валюты — не вернулась.
    assert "cell('Выручка', rev)" not in body


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_two_currencies_are_never_added_up_postgres():
    """Запрос с GROUP BY проверяется на настоящей базе, а не на тексте."""
    import asyncio

    import asyncpg

    OWN, BOT = 801311, 557311

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def _cl():
            for t in ("bot_sales_orders", "bot_sales_dialogs", "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWN)
        try:
            await _cl()
            p = await bsp.create_persona(pool, OWN, "Казначей")
            pid = p["id"]
            for cents, cur in ((1000, "USD"), (500, "USD"), (90000, "RUB")):
                o = await bsp.create_order(pool, OWN, BOT, pid, 1, total_cents=cents,
                                           currency=cur)
                await bsp.update_order(pool, o["id"], OWN, status="confirmed")
            st = await bsp.persona_stats(pool, pid, OWN)
            assert st["orders_confirmed"] == 3
            # Ни одного «итого»: трёх заказов в двух валютах одной суммой нет.
            assert st["revenue_cents"] is None
            assert st["avg_order_cents"] is None
            assert st["revenue_currency"] is None
            by = {r["currency"]: r for r in st["revenue_by_currency"]}
            assert by["USD"]["revenue_cents"] == 1500
            assert by["USD"]["orders"] == 2
            assert by["USD"]["avg_order_cents"] == 750
            assert by["RUB"]["revenue_cents"] == 90000
            # Старое поведение дало бы 91500 «чего-то».
            assert sum(r["revenue_cents"] for r in st["revenue_by_currency"]) == 91500
        finally:
            await _cl()
            await pool.close()

    asyncio.new_event_loop().run_until_complete(go())


def test_the_orders_slice_shows_its_money():
    """«Двенадцать заказов» не отвечает на вопрос, с которым заходят на экран."""
    import inspect
    src = inspect.getsource(bsp.order_totals)
    assert "GROUP BY" in src
    assert "_order_conds" in src, "итог считается НЕ по тем же условиям, что срез"
    from tests.miniapp_source import api_source
    api = api_source()
    assert "_bsp.order_totals(" in api
    import pathlib
    js = (pathlib.Path(__file__).resolve().parent.parent
          / "mini_app" / "screens" / "sales_manager.js").read_text(encoding="utf-8")
    assert "d.sums" in js and "c.currency" in js


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_the_slice_total_follows_the_filter_postgres():
    import asyncio

    import asyncpg

    OWN, BOT = 801322, 557322

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def _cl():
            for t in ("bot_sales_orders", "bot_sales_dialogs", "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWN)
        try:
            await _cl()
            p = await bsp.create_persona(pool, OWN, "Счетовод")
            pid = p["id"]
            o1 = await bsp.create_order(pool, OWN, BOT, pid, 1, total_cents=1000,
                                        currency="USD")
            await bsp.create_order(pool, OWN, BOT, pid, 2, total_cents=70000,
                                   currency="RUB")
            await bsp.update_order(pool, o1["id"], OWN, status="done")
            whole = {r["currency"]: r["cents"]
                     for r in await bsp.order_totals(pool, OWN)}
            assert whole == {"USD": 1000, "RUB": 70000}
            done = await bsp.order_totals(pool, OWN, status="done")
            assert [(r["currency"], r["cents"], r["orders"]) for r in done] == [
                ("USD", 1000, 1)]
            # Срез без заказов — пустой итог, а не ноль «чего-то».
            assert await bsp.order_totals(pool, OWN, status="cancelled") == []
        finally:
            await _cl()
            await pool.close()

    asyncio.new_event_loop().run_until_complete(go())
