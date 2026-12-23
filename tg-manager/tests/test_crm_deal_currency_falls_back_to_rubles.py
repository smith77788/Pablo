"""Сделка CRM без валюты при сбое чтения настроек ложится в рублях, а не в USD.

Основная валюта продукта — рубли (owner_currency.DEFAULT_MAIN). Раньше
crm_engine при сбое чтения валюты владельца и в самой вставке подставлял
«USD»: сумма сделки читалась в долларах у владельца, который считает в рублях.
"""
from __future__ import annotations

import asyncio

from services import owner_currency
from services.contacts_hub import crm_engine


def test_a_broken_settings_read_gives_the_product_currency(monkeypatch):
    async def broken(pool, owner_id):
        raise RuntimeError("db down")

    monkeypatch.setattr(owner_currency, "get_settings", broken)
    assert asyncio.run(crm_engine._owner_currency(None, 1)) == owner_currency.DEFAULT_MAIN == "RUB"


def test_the_owners_choice_wins(monkeypatch):
    async def eur(pool, owner_id):
        return {"currency": "EUR", "manual_rates": {}}

    monkeypatch.setattr(owner_currency, "get_settings", eur)
    assert asyncio.run(crm_engine._owner_currency(None, 1)) == "EUR"


def test_the_insert_has_no_dollar_default():
    import inspect
    assert "'USD'" not in inspect.getsource(crm_engine.upsert_crm)
