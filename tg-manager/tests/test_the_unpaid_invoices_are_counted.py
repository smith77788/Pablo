"""Счета выставлены и не оплачены — одним счётом, а не по карточкам.

Неоплаченный счёт был виден только в карточке конкретного клиента: чтобы
узнать, сколько их всего и на какую сумму, надо было открыть каждого по
очереди. Это деньги, которые лежат на столе.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from services import unpaid_invoices as ui
from services.crm_reliability import UNPAID_AFTER_DAYS

ROOT = Path(__file__).resolve().parents[1]

OLD = dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.timezone.utc)
NEW = dt.datetime(2026, 12, 20, 10, 0, tzinfo=dt.timezone.utc)


def _row(currency="RUB", n=1, cents=100000, oldest=NEW):
    return {"currency": currency, "n": n, "total_cents": cents, "oldest": oldest}


def test_без_счетов_ответа_нет_вовсе():
    assert ui.summary([]) is None
    assert ui.summary([_row(n=0)]) is None, "ноль счетов — это не «счета есть»"


def test_суммы_по_валютам_и_самый_старый_счёт():
    got = ui.summary([_row("RUB", n=2, cents=250000, oldest=NEW),
                      _row("EUR", n=1, cents=50000, oldest=OLD)])
    assert got["count"] == 3
    assert got["money"] == [{"currency": "EUR", "total_cents": 50000},
                            {"currency": "RUB", "total_cents": 250000}]
    assert got["oldest"] == OLD, "самый старый счёт — самый важный"


def test_счёт_без_суммы_остаётся_счётом():
    got = ui.summary([_row(currency="", cents=0, n=4)])
    assert got["count"] == 4 and got["money"] == []


def test_валюты_в_строке_не_складываются():
    said = ui.money_text([{"currency": "RUB", "total_cents": 250000},
                          {"currency": "EUR", "total_cents": 50000}])
    assert "2 500 RUB" in said and "500 EUR" in said and "+" in said, said
    assert ui.money_text([]) == ""


@pytest.mark.asyncio
async def test_сбой_запроса_не_ломает_дашборд():
    class Broken:
        async def fetch(self, *a):
            raise RuntimeError("нет связи")
    assert await ui.waiting(Broken(), 1) is None


@pytest.mark.asyncio
async def test_запрос_считает_только_настоящие_долги():
    class Pool:
        async def fetch(self, q, *a):
            self.q, self.args = q, a
            return []
    pool = Pool()
    await ui.waiting(pool, 42)
    assert pool.args == (42,)
    assert "o.owner_id = $1" in pool.q
    assert "o.paid_at IS NULL" in pool.q
    assert "o.status <> 'cancelled'" in pool.q, "отменённый заказ долгом не является"
    assert f"INTERVAL '{UNPAID_AFTER_DAYS} days'" in pool.q, (
        "свежий счёт — нормальный ход сделки, а не долг")
    assert f"INTERVAL '{ui.OLD_DAYS} days'" in pool.q, (
        "очень старые счета — архив: срочное, которое листают, перестают читать")


def test_дашборд_говорит_суммой_и_ведёт_в_заказы():
    src = (ROOT / "services" / "mini_app_dashboard.py").read_text("utf-8")
    assert "unpaid_invoices" in src and 'add("orders_unpaid"' in src
    i = src.index('add("orders_unpaid"')
    block = src[i - 900:i + 700]
    assert '"screen": "sales_orders"' in block, "беде нужна дверь"
    assert "по валютам" in block
    assert "owner_time" in block, "дату счёта печатаем по часам владельца"
    # Блок вне набора не считается никогда. Проверяем ИМЕНЕМ, а не соседом:
    # следующий блок дописывается в тот же кортеж, и привязка к «_blk21)»
    # падала бы на каждом новом блоке, ничего не говоря о нашем.
    blocks = src[src.index("_blk1, _blk2"):]
    blocks = blocks[:blocks.index(")")]
    assert "_blk21" in blocks, "блок вне набора не считается никогда"
    js = (ROOT / "mini_app" / "screens" / "dashboard.js").read_text("utf-8")
    assert "sales_orders:" in js and "spOrders(" in js
    assert "'orders_unpaid'" in js, "неоплаченный счёт — беда про деньги, а не про технику"
