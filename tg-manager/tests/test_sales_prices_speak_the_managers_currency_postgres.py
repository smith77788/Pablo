"""Валюта менеджера в базе: новый заказ, смена валюты и правка записанного."""
import asyncpg
import pytest

from services import bot_sales_persona as bsp
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_orders_and_products_follow_the_managers_currency(migrated_local_dsn):
    owner = 993511
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        pid = await pool.fetchval(
            "INSERT INTO bot_sales_personas(owner_id, name, currency) VALUES($1,'Аня','rub') "
            "RETURNING id", owner)
        prod = await pool.fetchval(
            "INSERT INTO bot_sales_products(persona_id, owner_id, name, price_cents, currency) "
            "VALUES($1,$2,'Шары',150000,'USD') RETURNING id", pid, owner)
        order = await bsp.create_order(pool, owner, 0, pid, 555)
        assert order["currency"] == "RUB"
        explicit = await bsp.create_order(pool, owner, 0, pid, 556, currency="xtr")
        assert explicit["currency"] == "XTR"

        await bsp.update_persona(pool, pid, owner, currency="EUR")
        assert await pool.fetchval(
            "SELECT currency FROM bot_sales_products WHERE id=$1", prod) == "EUR"
