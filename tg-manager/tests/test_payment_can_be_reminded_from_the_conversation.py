"""Напомнить об оплате можно прямо из переписки.

Счёт покупателя в переписке уже видно, но тап по нему вёл только в список
заказов: напомнить — значит найти там этот заказ глазами среди остальных.
Напоминание уходит живому человеку, поэтому дверь берётся УЖЕ
СУЩЕСТВУЮЩАЯ, со своими предохранителями, а не заводится вторая.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import js_function

from services import customer_orders as co

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")


def _row(**kw):
    base = {"currency": "RUB", "invoice_currency": None, "paid_n": 0,
            "paid_cents": 0, "last_paid_at": None, "waiting_n": 0,
            "waiting_cents": 0, "oldest_invoice_at": None,
            "waiting_first_id": None}
    base.update(kw)
    return base


def test_напоминают_про_самый_старый_счёт():
    import datetime as dt
    old = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
    new = dt.datetime(2026, 5, 1, tzinfo=dt.timezone.utc)
    d = co.summary([
        _row(currency="USD", waiting_n=1, waiting_cents=5000,
             oldest_invoice_at=new, waiting_first_id=22),
        _row(currency="RUB", waiting_n=1, waiting_cents=100000,
             oldest_invoice_at=old, waiting_first_id=11),
    ])
    assert d["waiting_order_id"] == 11, "напомнить надо про самый забытый счёт"


def test_без_неоплаченного_счёта_номера_заказа_нет():
    d = co.summary([_row(paid_n=1, paid_cents=100000)])
    assert d["waiting_order_id"] is None


def test_кнопка_появляется_только_при_неоплаченном_счёте():
    i = JS.index("function _ibOrdersLine(o)")
    body = JS[i:i + 1800]
    assert "Number(o.waiting_order_id || 0)" in body
    assert "inboxRemindPayment(" in body


def _inbox_remind():
    # Границы самих функций, а не окно фиксированной длины: сдвиг кода не
    # должен молча выключить отрицательные проверки.
    body = js_function("inboxRemindPayment")
    assert body
    return body


def _helper():
    body = js_function("_spConfirmPaymentReminder")
    assert body
    return body


def test_отправка_идёт_уже_существующей_дверью():
    assert "return _spConfirmPaymentReminder(" in _inbox_remind()
    assert "'/api/miniapp/sales/order/' + id + '/payment_reminder'" in _helper()
    assert "method: 'POST'" in _helper()


def test_перед_отправкой_спрашивают():
    helper = _helper()
    assert "askConfirm(" in helper
    # Подтверждение обязано стоять ДО похода на сервер.
    assert helper.index("askConfirm(") < helper.index("api(")
    assert "nav === STACK_REV" in helper
    assert "_ibThreadIsCurrent(epoch)" in _inbox_remind()


def test_неизвестный_итог_просит_обновить_и_не_разрешает_повтор():
    helper = _helper()
    assert "errRu(e," in helper, "причину отказа читает человек, а не консоль"
    sent = helper.index("const r = await api")
    assert "btn.disabled = false" in helper[:sent], "до отправки отказ возвращает тап"
    assert "btn.disabled = false" not in helper[sent:], "после неизвестного итога повтор запрещён"
    assert "Обновите данные" in helper and "noAuthReplay: true" in helper


def test_экран_не_заводит_своих_предохранителей():
    # Сутки молчания, проверку оплаты и принадлежность заказа держит сервер.
    for forbidden in ("notify_dedup", "localStorage", "Date.now()"):
        assert forbidden not in _inbox_remind() + _helper(), forbidden


def test_дверь_с_предохранителями_на_месте():
    src = (ROOT / "services" / "mini_app_sales.py").read_text("utf-8")
    assert '"/api/miniapp/sales/order/{oid}/payment_reminder"' in src
    i = src.index("async def sp_order_payment_reminder(request)")
    body = src[i:i + 2600]
    assert "notify_dedup_ok" in body and "Заказ не найден" in body
