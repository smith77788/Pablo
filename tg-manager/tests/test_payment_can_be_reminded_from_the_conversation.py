"""Напомнить об оплате можно прямо из переписки.

Счёт покупателя в переписке уже видно, но тап по нему вёл только в список
заказов: напомнить — значит найти там этот заказ глазами среди остальных.
Напоминание уходит живому человеку, поэтому дверь берётся УЖЕ
СУЩЕСТВУЮЩАЯ, со своими предохранителями, а не заводится вторая.
"""
from __future__ import annotations

from pathlib import Path

from services import customer_orders as co

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")


def _js_fn(name: str) -> str:
    """Тело функции ЦЕЛИКОМ, по балансу скобок, а не окном в N символов.

    Окно фиксированной длины — молча отключаемый предохранитель: функция
    дорастает до его края, и `assert ... not in body` начинает проходить не
    потому, что запрещённого нет, а потому, что его уже не видно. Ровно это
    поймал tests/test_no_silently_disabled_guards.py.
    """
    i = JS.index(name)
    start = JS.index("{", i)
    depth = 0
    for j in range(start, len(JS)):
        ch = JS[j]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return JS[i:j + 1]
    raise AssertionError(f"не нашёл конец функции {name}")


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
    body = _js_fn("function _ibOrdersLine(o)")
    assert "Number(o.waiting_order_id || 0)" in body
    assert "inboxRemindPayment(" in body


def test_отправка_идёт_уже_существующей_дверью():
    body = _js_fn("async function inboxRemindPayment(")
    assert "'/api/miniapp/sales/order/' + id + '/payment_reminder'" in body
    assert "method: 'POST'" in body


def test_перед_отправкой_спрашивают():
    body = _js_fn("async function inboxRemindPayment(")
    assert "askConfirm(" in body
    # Подтверждение обязано стоять ДО похода на сервер.
    assert body.index("askConfirm(") < body.index("api(")


def test_отказ_сервера_возвращает_кнопку_и_говорит_словами():
    body = _js_fn("async function inboxRemindPayment(")
    assert "errRu(e)" in body, "причину отказа читает человек, а не консоль"
    assert "btn.disabled = false" in body, "после отказа тап должен быть возможен"


def test_экран_не_заводит_своих_предохранителей():
    body = _js_fn("async function inboxRemindPayment(")
    # Сутки молчания, проверку оплаты и принадлежность заказа держит сервер.
    for forbidden in ("notify_dedup", "localStorage", "Date.now()"):
        assert forbidden not in body, forbidden


def test_дверь_с_предохранителями_на_месте():
    src = (ROOT / "services" / "mini_app_sales.py").read_text("utf-8")
    assert '"/api/miniapp/sales/order/{oid}/payment_reminder"' in src
    i = src.index("async def sp_order_payment_reminder(request)")
    body = src[i:i + 2600]
    assert "notify_dedup_ok" in body and "Заказ не найден" in body
