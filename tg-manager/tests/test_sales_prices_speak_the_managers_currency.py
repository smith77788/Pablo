"""Менеджер продаж называет цены в валюте, выбранной в «Настройке менеджера».

ЧТО ЛОМАЛОСЬ (23.12, скрин владельца). Валюта менеджера — RUB, а клиенту он
называл цены в долларах и «из меню» читал доллары. Валюта бралась из трёх мест:
* у каждого товара своя колонка currency, и форма товара её не шлёт — сервер
  ставил «USD» каждому товару, добавленному вручную; промпт брал её;
* заказ из диалога создавался с currency «USD», а счёт к оплате берёт валюту
  заказа раньше валюты менеджера;
* смена валюты менеджера не трогала уже записанные товары.

ЧТО ТЕПЕРЬ. Одна правда — `catalog_currency(persona)`: промпт, проверка цен,
сводки и счёт берут её. Новый товар и новый заказ получают валюту менеджера,
смена валюты меняет её у товаров, а schema_v533 правит уже записанное.
"""
from __future__ import annotations

import inspect
import os

from services import bot_sales_persona as bsp
from services import mini_app_sales, sales_autopilot, sales_setup

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_one_truth_for_the_currency():
    assert bsp.catalog_currency({"currency": "rub "}) == "RUB"
    assert bsp.catalog_currency({"currency": ""}) == "USD"
    assert bsp.catalog_currency(None) == "USD"


def test_the_prompt_quotes_in_the_managers_currency_even_for_a_usd_product():
    persona = {"name": "Аня", "currency": "RUB", "disclose_prices": True}
    products = [{"name": "Шары", "price_cents": 150000, "currency": "USD",
                 "variants": [{"name": "Большой", "price_cents": 200000}]}]
    sp = bsp.build_system_prompt(persona, products)
    assert "1500.00 RUB" in sp and "2000.00 RUB" in sp
    assert "USD" not in sp


def test_no_reader_of_the_price_takes_the_products_own_currency():
    src = inspect.getsource(bsp.build_system_prompt)
    assert 'pr.get("currency")' not in src
    assert 'p.get("currency") or "USD"' not in inspect.getsource(sales_autopilot._prices)


def test_a_new_product_gets_the_managers_currency():
    src = inspect.getsource(mini_app_sales)
    assert 'currency=d.get("currency", "USD")' not in src
    assert "currency=_bsp.catalog_currency(persona)" in src
    assert "bsp.catalog_currency(persona)" in inspect.getsource(sales_setup.apply_price)


def test_a_new_order_defaults_to_the_managers_currency():
    src = inspect.getsource(bsp.create_order)
    assert 'currency: str = "USD"' not in src
    assert "FROM bot_sales_personas p" in src


def test_changing_the_currency_moves_the_catalogue_with_it():
    src = inspect.getsource(bsp.update_persona)
    assert "UPDATE bot_sales_products SET currency=$3" in src


def test_the_written_prices_are_fixed_by_a_migration():
    with open(os.path.join(ROOT, "schema_v533_sales_prices_in_the_managers_currency.sql"),
              encoding="utf-8") as f:
        sql = f.read()
    assert "UPDATE bot_sales_products" in sql and "UPDATE bot_sales_orders" in sql
    # Счёт уже выставлен — его валюта сверяется с платежом, её не трогаем.
    assert "invoice_sent_at IS NULL" in sql and "paid_at IS NULL" in sql
