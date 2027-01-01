"""Уже отправленное напоминание об оплате видно, а не прячется за отказом.

Сервер не отправляет напоминание по одному счёту чаще раза в сутки. Но и в
списке заказов, и в переписке строка выглядела как нетронутая: владелец жал
кнопку и узнавал об отказе только после тапа. Кнопка, которую сервер всё
равно отклонит, — это обещание, а не действие.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from tests.miniapp_source import js_function

ROOT = Path(__file__).resolve().parents[1]
INBOX = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
SALES = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text("utf-8")


class _Pool:
    def __init__(self, rows=None, boom=False):
        self.rows, self.boom, self.calls = rows or [], boom, []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        if self.boom:
            raise RuntimeError("нет базы")
        return self.rows


@pytest.mark.asyncio
async def test_пачка_ключей_читается_одним_запросом():
    from database import db

    when = dt.datetime(2026, 5, 1, tzinfo=dt.timezone.utc)
    pool = _Pool([{"dedup_key": "pay_remind:7", "last_sent": when}])
    got = await db.notify_dedup_seen(pool, 1, ["pay_remind:7", "pay_remind:8"],
                                     86400)
    assert got == {"pay_remind:7": when}
    assert len(pool.calls) == 1, "один запрос на всю страницу заказов"
    assert "SELECT" in pool.calls[0][0] and "INSERT" not in pool.calls[0][0], \
        "чтение не должно занимать отметку: иначе напоминание потом не уйдёт"


@pytest.mark.asyncio
async def test_без_ключей_в_базу_не_ходим():
    from database import db

    pool = _Pool()
    assert await db.notify_dedup_seen(pool, 1, [], 86400) == {}
    assert not pool.calls


@pytest.mark.asyncio
async def test_сбой_чтения_не_означает_что_никому_не_напоминали():
    from database import db

    assert await db.notify_dedup_seen(_Pool(boom=True), 1, ["k"], 86400) is None


@pytest.mark.asyncio
async def test_в_переписке_при_неизвестности_кнопку_не_предлагают():
    from services import customer_orders as co

    class _P:
        async def fetch(self, sql, *a):
            if "bot_sales_orders" in sql:
                return [{"currency": "RUB", "waiting_n": 1,
                         "waiting_cents": 1000, "paid_n": 0, "paid_cents": 0,
                         "last_paid_at": None,
                         "oldest_invoice_at": dt.datetime(2026, 1, 1,
                                                          tzinfo=dt.timezone.utc),
                         "waiting_first_id": 7}]
            raise RuntimeError("нет базы")  # чтение отметки не удалось

    d = await co.for_peer(_P(), 1, 2)
    assert d["remind_unknown"] is True
    assert d["reminded_at"] is None


@pytest.mark.asyncio
async def test_в_переписке_отметку_показывают_временем():
    from services import customer_orders as co

    when = dt.datetime(2026, 5, 1, 10, tzinfo=dt.timezone.utc)

    class _P:
        async def fetch(self, sql, *a):
            if "bot_sales_orders" in sql:
                return [{"currency": "RUB", "waiting_n": 1,
                         "waiting_cents": 1000, "paid_n": 0, "paid_cents": 0,
                         "last_paid_at": None,
                         "oldest_invoice_at": dt.datetime(2026, 1, 1,
                                                          tzinfo=dt.timezone.utc),
                         "waiting_first_id": 7}]
            return [{"dedup_key": "pay_remind:7", "last_sent": when}]

    d = await co.for_peer(_P(), 1, 2)
    assert d["reminded_at"] == when
    assert not d.get("remind_unknown")


def test_переписка_прячет_кнопку_и_показывает_время():
    # Границы самой функции, а не окно фиксированной длины.
    body = js_function("_ibOrdersLine")
    assert body
    assert "!o.reminded_at && !o.remind_unknown" in body
    assert "Защита от повтора" in body and "Защита не проверена" in body
    assert "✅ Напомнили" not in body


def test_список_заказов_прячет_кнопку_и_показывает_время():
    assert "_spAwaitsPayment(o) && (o.remind_unknown || o.reminded_at)" in SALES
    assert "_spAwaitsPayment(o) && !o.reminded_at && !o.remind_unknown" in SALES
    assert "Защита от повтора" in SALES and "Защита не проверена" in SALES
    assert "✅ Напомнили об оплате" not in SALES


def test_список_заказов_читает_отметки_пачкой_и_показывает_сбой():
    src = (ROOT / "services" / "mini_app_sales.py").read_text("utf-8")
    i = src.index("async def sp_orders(request)")
    body = src[i:i + 4000]
    assert "notify_dedup_seen" in body
    assert "REMIND_EVERY_S" in body
    assert "отметки напоминаний не прочитаны" in body
    assert 'o["remind_unknown"] = True' in body


def test_переписка_отдаёт_отметку_строкой():
    src = (ROOT / "services" / "unified_inbox.py").read_text("utf-8")
    assert '"reminded_at": _iso_v(orders.get("reminded_at"))' in src
