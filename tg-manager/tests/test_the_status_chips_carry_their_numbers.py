"""Чипы состояний заказов несут числа — иначе их проверяют тыком.

Первый вопрос на экране заказов — «сколько новых ждёт». Чипы состояний стояли
без чисел, и узнать, пуст ли срез, можно было только переключившись в него и
обратно. Числа считает сервер (`order_status_counts`) по ТОМУ ЖЕ поиску, что и
список, но БЕЗ фильтра состояния: чипы обязаны показывать всю картину, в том
числе из уже открытого среза, иначе «новый 0» под выбранным «выполнен» было бы
ложью о другом срезе.
"""
from __future__ import annotations

import os
import pathlib

import pytest

from services import bot_sales_persona as bsp

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_the_counts_ignore_the_status_filter_but_keep_the_search():
    import inspect
    src = inspect.getsource(bsp.order_status_counts)
    assert "_order_conds(owner_id, bot_id, None, search)" in src, (
        "фильтр состояния снова сужает сами чипы")
    assert "GROUP BY" in src


def test_the_route_hands_the_counts_over():
    from tests.miniapp_source import api_function
    fn = api_function("sp_orders")
    assert "order_status_counts(" in fn
    assert "search=_q" in fn
    assert '"status_counts"' in fn


def test_the_chip_prints_the_number_only_when_there_is_one():
    js = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text(encoding="utf-8")
    assert "d.status_counts" in js
    assert "stCount[k]" in js
    # «Все» показывает сумму, иначе чип без числа среди чипов с числами.
    assert "reduce((a, x) => a + (stCount[x] || 0), 0)" in js


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_the_numbers_are_real_postgres():
    import asyncio

    import asyncpg

    OWN, BOT = 801344, 557344

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def _cl():
            for t in ("bot_sales_orders", "bot_sales_dialogs", "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWN)
        try:
            await _cl()
            p = await bsp.create_persona(pool, OWN, "Счётчик")
            pid = p["id"]
            a = await bsp.create_order(pool, OWN, BOT, pid, 1, total_cents=100,
                                       customer_username="Ivan")
            await bsp.create_order(pool, OWN, BOT, pid, 2, total_cents=100)
            await bsp.update_order(pool, a["id"], OWN, status="done")
            assert await bsp.order_status_counts(pool, OWN) == {"done": 1, "new": 1}
            # Поиск сужает числа так же, как список.
            assert await bsp.order_status_counts(pool, OWN, search="ivan") == {"done": 1}
            # Чужого не считает.
            assert await bsp.order_status_counts(pool, OWN + 1) == {}
        finally:
            await _cl()
            await pool.close()

    asyncio.new_event_loop().run_until_complete(go())
