"""Заказ можно НАЙТИ, а не только долистать до него.

Экран заказов отдавал страницу по сто штук и больше ничего: чтобы открыть заказ
@ivan или «#128», владелец листал. Номер заказа при этом — главный способ его
назвать: он стоит в тосте после запуска, в переписке с клиентом и в заметке.

Поиск добавлен В ОБЩИЕ УСЛОВИЯ среза (`_order_conds`), а не в список: список,
честный итог и суммы по валютам считаются по ним же. Иначе было бы «показано 3
из 128» под найденной тройкой, а деньги под ней — от всех ста двадцати восьми;
ровно этот разрыв «вижу одно — считаю другое» уже чинили у контактов.
"""
from __future__ import annotations

import os
import pathlib
import re

import pytest

from services import bot_sales_persona as bsp

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_the_search_lives_in_the_shared_conditions():
    import inspect
    src = inspect.getsource(bsp._order_conds)
    assert "search" in src
    assert "customer_username" in src and "customer_name" in src and "note" in src
    # Цифры ищутся И как номер заказа.
    assert "q.isdigit()" in src
    # Параметры биндятся, а не склеиваются в текст запроса.
    assert "args.append" in src
    for fn in (bsp.list_orders, bsp.count_orders, bsp.order_totals):
        assert "search" in inspect.signature(fn).parameters, fn.__name__


def test_the_route_passes_the_same_search_everywhere():
    from tests.miniapp_source import api_function
    fn = api_function("sp_orders")
    # Сколько движковых дверей по заказам зовёт ручка — столько раз обязан уйти
    # и поиск: срез, итог, суммы и счётчики чипов считаются по одному условию.
    doors = re.findall(r"_bsp\.(list_orders|count_orders|order_totals|order_status_counts)\(", fn)
    assert doors, "ручка перестала звать движок заказов — почини измеритель"
    assert fn.count("search=_q") == len(doors), (
        "каждая дверь по заказам обязана считаться по тому же поиску: "
        f"дверей {len(doors)}, поисков {fn.count('search=_q')}"
    )
    assert 'validate_string(q.get("q")' in fn


def test_the_screen_has_a_field_and_says_when_nothing_is_found():
    js = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text(encoding="utf-8")
    assert "function spOrdSearch" in js
    assert "'&q=' + encodeURIComponent(SP_ORD_Q)" in js
    assert "заказов нет" in js
    assert "#номер" in js
    # Поле рисуется и на пустом результате — иначе запрос нечем снять.
    body = js[js.index("async function spOrders(pid, keep)"):]
    assert body.index("const search") < body.index("if (!orders.length)")
    assert body.count("search + chips") == 2


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_the_search_really_narrows_the_slice_postgres():
    import asyncio

    import asyncpg

    OWN, BOT = 801333, 557333

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def _cl():
            for t in ("bot_sales_orders", "bot_sales_dialogs", "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWN)
        try:
            await _cl()
            p = await bsp.create_persona(pool, OWN, "Ищейка")
            pid = p["id"]
            a = await bsp.create_order(pool, OWN, BOT, pid, 11, total_cents=1000,
                                       currency="USD", customer_username="Ivan")
            await bsp.create_order(pool, OWN, BOT, pid, 22, total_cents=2000,
                                   currency="USD", customer_name="Пётр")
            # По нику — один заказ, и регистр не мешает.
            got = await bsp.list_orders(pool, OWN, search="ivan")
            assert [r["id"] for r in got] == [a["id"]]
            assert await bsp.count_orders(pool, OWN, search="ivan") == 1
            assert await bsp.order_totals(pool, OWN, search="ivan") == [
                {"currency": "USD", "orders": 1, "cents": 1000}]
            # По имени кириллицей — другой.
            assert len(await bsp.list_orders(pool, OWN, search="Пётр")) == 1
            # По номеру заказа.
            assert [r["id"] for r in await bsp.list_orders(
                pool, OWN, search=str(a["id"]))] == [a["id"]]
            # Чужого не находит и мусор не роняет запрос.
            assert await bsp.list_orders(pool, OWN, search="%'; DROP--") == []
            assert await bsp.count_orders(pool, OWN, search="") == 2
        finally:
            await _cl()
            await pool.close()

    asyncio.new_event_loop().run_until_complete(go())
