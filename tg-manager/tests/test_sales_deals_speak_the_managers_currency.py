"""Торг вслепую и посредник для агентов говорят в валюте менеджера.

Валюта прайса одна на менеджера (bot_sales_persona.catalog_currency, #952):
её видит клиент в чате, по ней выставляются заказы и счета. Торг вслепую и
посредник для агентов брали свою колонку товара с запасным «USD» — при сбое
синхронизации клиент торговался бы в долларах у менеджера, который считает
в рублях. Теперь оба читают ту же валюту менеджера.
"""
from __future__ import annotations

import asyncio
import inspect

from services import blind_price, deal_mediator


def test_no_dollar_fallback_left():
    assert 'or "USD"' not in inspect.getsource(blind_price.start)
    assert 'or "USD"' not in inspect.getsource(deal_mediator.seal)
    assert 'or "USD"' not in inspect.getsource(deal_mediator.offer_item)


def test_the_agent_price_list_uses_the_managers_currency(monkeypatch):
    from services import bot_sales_persona as bsp

    async def products(pool, pid, active_only=False):
        return [{"id": 1, "name": "Пицца", "unit": "шт", "price_cents": 1250, "currency": "USD"}]

    monkeypatch.setattr(bsp, "list_products", products)
    got = asyncio.run(deal_mediator.offer(None, {"id": 3, "currency": "RUB", "name": "Анна",
                                                 "bot_username": "shop_bot"}))
    assert [i["currency"] for i in got["items"]] == ["RUB"]
