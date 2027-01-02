"""По неоплаченному счёту можно напомнить — одной кнопкой и один раз в сутки.

Улучшение 24 показало, сколько счетов висит неоплаченными. Показать и не дать
ничего сделать — половина функции: напомнить об оплате было некому, бот своё
отработал. Напоминание уходит ЧЕЛОВЕКУ, поэтому у двери предохранители.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from services import sales_orders as so

ROOT = Path(__file__).resolve().parents[1]

SENT = dt.datetime(2026, 12, 20, 10, 0, tzinfo=dt.timezone.utc)


def _order(**kw):
    base = {"id": 77, "owner_id": 42, "bot_id": 5, "customer_chat_id": 900,
            "status": "new", "total_cents": 250000, "currency": "RUB",
            "invoice_amount": None, "invoice_currency": None,
            "invoice_sent_at": SENT, "paid_at": None}
    base.update(kw)
    return base


def test_напоминание_называет_заказ_и_сумму():
    said = so.payment_reminder_text(_order())
    assert "№77" in said and "2 500" in said.replace("\u00a0", " "), said
    assert "уже оплатили" in said, "клиент мог заплатить мимо бота"
    assert "передумали" in said, "у человека должен быть выход, кроме оплаты"


def test_сумма_берётся_из_счёта_когда_она_там_своя():
    said = so.payment_reminder_text(
        _order(invoice_amount=99900, invoice_currency="EUR"))
    # money_text печатает знак валюты: евро у счёта, а не рубли заказа.
    assert "€" in said and "999" in said.replace("\u00a0", " "), said
    assert "₽" not in said


def test_по_оплаченному_и_закрытому_заказу_не_напоминают():
    assert so.payment_reminder_text(_order(paid_at=SENT)) is None
    assert so.payment_reminder_text(_order(status="cancelled")) is None, (
        "письмо по отменённому заказу выглядит как ошибка в учёте")
    assert so.payment_reminder_text(_order(status="done")) is None
    assert so.payment_reminder_text(_order(invoice_sent_at=None)) is None, (
        "счёта не было — напоминать не о чем")
    assert so.payment_reminder_text({}) is None


@pytest.mark.asyncio
async def test_напоминание_не_врёт_об_отправке():
    # Напоминать не о чем — отправки нет и быть не может.
    assert await so.remind_payment(None, None, _order(paid_at=SENT)) is False


def test_оба_сообщения_клиенту_идут_одной_дверью():
    src = (ROOT / "services" / "sales_orders.py").read_text("utf-8")
    assert "async def _send_to_customer(" in src
    i = src.index("async def remind_payment(")
    assert "_send_to_customer(pool, http, order, msg, strict_delivery=True)" in src[i:i + 600]
    j = src.index("async def notify_customer(")
    assert "_send_to_customer(pool, http, order, msg," in src[j:j + 600], (
        "второй отправщик разошёлся бы с первым на бизнес-аккаунтах")


def test_у_двери_три_предохранителя():
    src = (ROOT / "services" / "mini_app_sales.py").read_text("utf-8")
    assert 'add_post("/api/miniapp/sales/order/{oid}/payment_reminder"' in src
    i = src.index("async def sp_order_payment_reminder")
    body = src[i:i + 3200]
    assert "owner_id=$2" in body, "чужой заказ не трогаем"
    assert "payment_reminder_text(order)" in body and "409" in body, (
        "оплаченный счёт — честный отказ, а не отправка")
    assert "notify_dedup_ok" in body and "429" in body, (
        "два тапа подряд не должны превращаться в давление")
    assert "notify_dedup_forget" in body, (
        "неотправленное напоминание не должно занимать сутки молчания")
    assert "502" in body, "«бот не смог написать» — это не «отправлено»"


def test_кнопка_стоит_только_на_заказах_которые_ждут_оплаты():
    js = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text("utf-8")
    assert "function _spAwaitsPayment(o)" in js
    cond = js[js.index("function _spAwaitsPayment(o)"):][:420]
    assert "o.invoice_sent_at" in cond and "o.paid_at" in cond
    assert "'cancelled'" in cond and "'done'" in cond, (
        "те же условия, что у двери: иначе кнопка обещает отказ")
    assert "_spAwaitsPayment(o)" in js.replace("function _spAwaitsPayment(o)", "", 1)
    act = js[js.index("async function spOrdRemindPayment(oid, btn)"):]
    assert "return _spConfirmPaymentReminder(" in act[:500]
    helper = js[js.index("async function _spConfirmPaymentReminder("):]
    assert helper.index("askConfirm(") < helper.index("api("), "сообщение уходит человеку"
    assert "Защита от повтора действует сутки" in helper[:1200], (
        "правило названо до тапа, а не после")
