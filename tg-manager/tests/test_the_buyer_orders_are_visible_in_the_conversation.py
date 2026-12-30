"""Покупателя видно прямо в переписке.

Оператор открывал разговор и видел стадию сделки из карточки CRM, но ничего
про реальные заказы бота-продавца: человеку с висящим неоплаченным счётом
отвечали как незнакомцу.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from services import customer_orders as co
from services.crm_reliability import UNPAID_AFTER_DAYS

ROOT = Path(__file__).resolve().parents[1]


def _row(**kw):
    base = {"currency": "RUB", "invoice_currency": None, "paid_n": 0,
            "paid_cents": 0, "last_paid_at": None, "waiting_n": 0,
            "waiting_cents": 0, "oldest_invoice_at": None}
    base.update(kw)
    return base


def test_без_заказов_строки_нет_вовсе():
    assert co.summary([]) is None
    assert co.summary([_row()]) is None
    assert co.note(None) == ""


def test_оплаченное_и_ждущее_считаются_порознь():
    d = co.summary([_row(paid_n=2, paid_cents=450000, waiting_n=1,
                         waiting_cents=120000)])
    assert d["paid_n"] == 2 and d["waiting_n"] == 1
    assert d["paid_money"] == [{"currency": "RUB", "total_cents": 450000}]
    assert d["waiting_money"] == [{"currency": "RUB", "total_cents": 120000}]
    note = co.note(d)
    assert "оплачено заказов: 2" in note and "ждёт оплаты: 1" in note


def test_валюты_не_складываются():
    d = co.summary([_row(currency="RUB", paid_n=1, paid_cents=100000),
                    _row(currency="USD", paid_n=1, paid_cents=5000)])
    assert d["paid_n"] == 2
    assert [m["currency"] for m in d["paid_money"]] == ["RUB", "USD"]
    note = co.note(d)
    assert "RUB" in note and "USD" in note
    # Ни одной сложенной суммы: 1000 + 50 = 1050 быть не должно.
    assert "1 050" not in note


def test_счёт_моложе_порога_не_кричит():
    now = dt.datetime.now(dt.timezone.utc)
    fresh = co.summary([_row(waiting_n=1, waiting_cents=1000,
                             oldest_invoice_at=now)])
    assert co.overdue(fresh) is False
    old = co.summary([_row(waiting_n=1, waiting_cents=1000,
                           oldest_invoice_at=now - dt.timedelta(
                               days=UNPAID_AFTER_DAYS + 1))])
    assert co.overdue(old) is True


@pytest.mark.asyncio
async def test_сбой_базы_молчит_а_не_врёт():
    class _Bad:
        async def fetch(self, *a):
            raise RuntimeError("нет базы")

    assert await co.for_peer(_Bad(), 1, 2) is None


@pytest.mark.asyncio
async def test_без_номера_собеседника_в_базу_не_ходим():
    class _Never:
        async def fetch(self, *a):
            raise AssertionError("похода в базу быть не должно")

    assert await co.for_peer(_Never(), 1, 0) is None


def test_отменённые_заказы_не_считаются():
    src = (ROOT / "services" / "customer_orders.py").read_text("utf-8")
    assert "o.status <> 'cancelled'" in src
    # Порог ожидания счёта — ОДИН с «Требует внимания» и утренним планом.
    assert "from services.crm_reliability import UNPAID_AFTER_DAYS" in src


def test_переписка_приносит_заказы_и_молчит_при_сбое():
    src = (ROOT / "services" / "unified_inbox.py").read_text("utf-8")
    assert "customer_orders" in src
    assert '**({"orders": orders} if orders else {})' in src
    # Сбой чтения заказов не должен ронять всю переписку.
    i = src.index("заказы покупателя не прочитаны")
    assert "log.warning" in src[i - 120:i]


def test_экран_показывает_строку_и_дверь_в_заказы():
    src = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
    assert "_ibOrdersLine(d.orders)" in src
    assert "function _ibOrdersLine(o)" in src
    # Дверь ведёт в уже существующий экран заказов, а не в новый.
    i = src.index("function _ibOrdersLine(o)")
    body = src[i:i + 1200]
    assert "openSalesManager()" in body
    # Нет сводки — нет и строки: пустая читалась бы как «ничего не покупал».
    assert "if (!o || !o.note) return '';" in body
