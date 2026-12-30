"""Напоминание об оплате сразу по всем забытым счетам.

Напоминание по одному счёту стоит на карточке заказа (круг 35), но забытых
счетов бывает десяток, и обойти их по одному — работа, которую никто не
делает. Утренний план теперь говорит, сколько их; делать с этим было нечего.
"""
from __future__ import annotations

import re
from pathlib import Path

from services import unpaid_invoices as ui

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text("utf-8")
SRC = (ROOT / "services" / "mini_app_sales.py").read_text("utf-8")
DB = (ROOT / "database" / "db.py").read_text("utf-8")
ROUTES = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")

_BODY = SRC[SRC.index("async def sp_payment_reminders"):]
_BODY = _BODY[:_BODY.index("\n    async def ", 10)] if "\n    async def " in _BODY[10:] \
    else _BODY[:4000]


def test_список_и_счётчик_считают_одно_и_то_же():
    # Иначе «счетов без оплаты: 4» и список, по которому уходят напоминания,
    # разошлись бы — и владелец не понял бы, кому написали.
    assert re.findall(r"INTERVAL '[^']+'", ui._SQL) == \
           re.findall(r"INTERVAL '[^']+'", ui._ROWS_SQL)
    assert "o.paid_at IS NULL" in ui._ROWS_SQL
    assert "o.status <> 'cancelled'" in ui._ROWS_SQL
    assert "ORDER BY o.invoice_sent_at ASC" in ui._ROWS_SQL, "самые старые первыми"


def test_сбой_базы_не_читается_как_некому_напоминать():
    import asyncio

    class _Pool:
        async def fetch(self, *_a):
            raise RuntimeError("база молчит")
    assert asyncio.run(ui.unpaid_rows(_Pool(), 1)) is None
    assert "503" in _BODY, "на сбой отвечаем отказом, а не пустым списком"


def test_предохранители_стоят_на_каждом_заказе():
    assert "sales_orders.payment_reminder_text(o)" in _BODY, (
        "счёт выставлен, не оплачен, заказ не закрыт")
    assert "owner_id = $1" in ui._ROWS_SQL, "чужие заказы не трогаем"
    assert "notify_dedup_ok(pool, uid, key" in _BODY, (
        "отметка занимается атомарно, перед самой отправкой")
    assert "notify_dedup_forget" in _BODY, (
        "неотправленное напоминание не занимает сутки")
    assert "_REMIND_BATCH = 50" in SRC, "сотня сообщений с одного тапа — уже рассылка"


def test_предпросмотр_ничего_не_занимает():
    assert "notify_dedup_peek" in _BODY
    peek = DB[DB.index("async def notify_dedup_peek"):][:1500]
    assert "SELECT 1 FROM notification_dedup" in peek, "только чтение"
    assert "INSERT" not in peek and "UPDATE" not in peek, (
        "занять отметку ради подсчёта — значит не отправить потом ни одной")
    assert "return True" in peek, "сбой чтения — «не знаем», а не «уйдёт»"


def test_маршрут_есть_на_чтение_и_на_отправку():
    assert "/api/miniapp/sales/orders/payment_reminders" in ROUTES
    assert 'add_get("/api/miniapp/sales/orders/payment_reminders"' in SRC
    assert 'add_post("/api/miniapp/sales/orders/payment_reminders"' in SRC
    assert '"will_send": len(batch)' in _BODY and '"left"' in _BODY


def test_реестр_отказов_к_счёту_по_своему_заказу_отношения_не_имеет():
    assert "Реестр отказов здесь НЕ смотрим" in _BODY, (
        "это не рассылка, а счёт по собственному заказу человека")
    assert "contact_opt_out" not in _BODY


def test_экран_спрашивает_до_отправки_и_отчитывается_после():
    fn = JS[JS.index("async function spRemindAllUnpaid()"):][:2000]
    assert "api('/api/miniapp/sales/orders/payment_reminders')" in fn, (
        "сначала смотрим, потом спрашиваем")
    assert "askConfirm(" in fn and "d.reminded_today" in fn and "d.left" in fn
    assert "r.sent" in fn and "r.failed" in fn, "отчёт после отправки"
    assert 'onclick="spRemindAllUnpaid()"' in JS, "кнопка стоит на экране заказов"
    assert JS.index('onclick="spRemindAllUnpaid()"') > JS.index("async function spOrders("), (
        "кнопка рисуется в списке заказов, а не где-то ещё")
