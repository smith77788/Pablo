"""Новый менеджер продаж начинает в основной валюте владельца.

ЧТО ЛОМАЛОСЬ (23.12). У колонки bot_sales_personas.currency умолчание «USD»,
а основная валюта продукта — рубли (owner_currency.DEFAULT_MAIN). Новый
менеджер получал доллары: прайс, заказы и счета звучали в долларах, пока
владелец сам не находил валюту в «Настройке менеджера». Теперь новый менеджер
берёт основную валюту владельца из его денежных настроек.
"""
from __future__ import annotations

import asyncio

from services import bot_sales_persona as bsp


class _Pool:
    def __init__(self, main):
        self.main, self.inserted = main, None

    async def fetchrow(self, sql, *args):
        if "owner_money_settings" in sql:
            return {"currency": self.main, "manual_rates": None} if self.main else None
        if "INSERT INTO bot_sales_personas" in sql:
            self.inserted = args
            return {"id": 1, "owner_id": args[0], "name": args[1], "currency": args[2]}
        return None


def test_without_money_settings_a_new_manager_is_in_rubles():
    pool = _Pool(None)
    p = asyncio.run(bsp.create_persona(pool, 5, "Анна"))
    assert p["currency"] == "RUB" and pool.inserted == (5, "Анна", "RUB")


def test_a_new_manager_takes_the_owners_main_currency():
    pool = _Pool("eur")
    assert asyncio.run(bsp.create_persona(pool, 5, "Анна"))["currency"] == "EUR"


def test_order_summary_and_price_preview_read_the_one_currency():
    import inspect
    from services import mini_app_sales_setup, sales_orders
    assert 'persona.get("currency") or' not in inspect.getsource(sales_orders)
    assert "catalog_currency(persona)" in inspect.getsource(sales_orders)
    assert 'or "USD"' not in inspect.getsource(mini_app_sales_setup)
