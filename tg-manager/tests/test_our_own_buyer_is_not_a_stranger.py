"""Наш покупатель среди «новых людей» помечен, а не зовётся новым.

Человек однажды купил у бота, потом пришёл в канал — и список новых людей
звал его новым. Продавец писал ему как незнакомцу, а у иного ещё и счёт висит
неоплаченный, то есть это прямые деньги.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from services import customer_orders as co

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "lead_desk.js").read_text("utf-8")


class _Pool:
    def __init__(self, rows=None, boom=False):
        self.rows, self.boom, self.calls = rows or [], boom, []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        if self.boom:
            raise RuntimeError("нет базы")
        return self.rows


def _row(chat, **kw):
    base = {"customer_chat_id": chat, "currency": "RUB", "invoice_currency": None,
            "paid_n": 0, "paid_cents": 0, "last_paid_at": None, "waiting_n": 0,
            "waiting_cents": 0, "oldest_invoice_at": None, "waiting_first_id": None}
    base.update(kw)
    return base


@pytest.mark.asyncio
async def test_вся_страница_читается_одним_запросом():
    pool = _Pool([_row(11, paid_n=1, paid_cents=100000),
                  _row(22, waiting_n=1, waiting_cents=50000,
                       oldest_invoice_at=dt.datetime(2026, 1, 1,
                                                     tzinfo=dt.timezone.utc),
                       waiting_first_id=5)])
    got = await co.for_peers(pool, 1, [11, 22, 33])
    assert len(pool.calls) == 1, "один запрос на всю страницу, а не по строке"
    assert set(got) == {11, 22}, "про 33 мы ничего не знаем — его и нет в ответе"
    assert got[11]["paid_n"] == 1 and got[22]["waiting_n"] == 1
    assert co.overdue(got[22]) is True


@pytest.mark.asyncio
async def test_повторы_и_мусор_в_номерах_не_ломают_запрос():
    pool = _Pool()
    await co.for_peers(pool, 1, [7, 7, 0, None, "нет", -3, "8"])
    assert pool.calls[0][1][1] == [7, 8], pool.calls[0][1]


@pytest.mark.asyncio
async def test_без_номеров_в_базу_не_ходим():
    pool = _Pool()
    assert await co.for_peers(pool, 1, []) == {}
    assert await co.for_peers(pool, 1, [0, None]) == {}
    assert not pool.calls


@pytest.mark.asyncio
async def test_сбой_молчит_а_не_врёт():
    assert await co.for_peers(_Pool(boom=True), 1, [1, 2]) == {}


@pytest.mark.asyncio
async def test_берём_не_больше_страницы():
    pool = _Pool()
    await co.for_peers(pool, 1, list(range(1, co.MAX_PEERS + 100)))
    assert len(pool.calls[0][1][1]) == co.MAX_PEERS


def test_список_новых_людей_помечает_покупателя():
    src = (ROOT / "services" / "mini_app_leads.py").read_text("utf-8")
    i = src.index("async def leads_desk(request")
    body = src[i:i + 6000]
    assert "for_peers" in body
    assert '"orders"' in body
    assert "заказы не прочитаны" in body, "сбой не должен ронять список"


def test_экран_показывает_метку_и_выделяет_долг():
    assert "_ldBuyer(l.orders)" in JS
    i = JS.index("const _ldBuyer =")
    body = JS[i:i + 400]
    assert "o.overdue ? 'var(--danger)'" in body
    assert "o && o.note" in body, "нет сводки — нет и строки"
