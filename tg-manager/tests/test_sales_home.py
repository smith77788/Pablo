"""Главный экран продаж: тревоги, выручка, строка заказа (services/sales_home.py)."""
from datetime import datetime, timezone

from services import sales_home as sh


def test_тревоги_по_срочности():
    now = {"new": 2, "confirmed": 1, "stuck": 1, "handoffs": 3, "kb_pending": 4}
    keys = [a["key"] for a in sh.alerts(now, ai_down=True, personas=[{"is_active": True, "bot_id": 1}])]
    assert keys == ["ai", "handoffs", "new", "stuck", "kb"]


def test_тихо_когда_всё_хорошо():
    assert sh.alerts({}, ai_down=False, personas=[{"is_active": True, "bot_id": 5}]) == []


def test_ни_один_менеджер_не_работает():
    a = sh.alerts({}, ai_down=False, personas=[{"is_active": False, "bot_id": 5},
                                                {"is_active": True, "bot_id": None}])
    assert [x["key"] for x in a] == ["off"] and a[0]["go"] == "manager"


def test_каждая_тревога_ведёт_на_экран():
    now = {"new": 1, "stuck": 1, "handoffs": 1, "kb_pending": 1}
    for a in sh.alerts(now, ai_down=True, personas=[]):
        assert a["go"] and a["text"]


def test_выручка_в_основной_валюте():
    r = sh.revenue([{"currency": "UAH", "cents": 150000, "n": 5},
                    {"currency": "USD", "cents": 2000, "n": 1}])
    assert r == {"cents": 150000, "currency": "UAH", "orders": 6, "other": 1}
    assert sh.revenue([]) == {"cents": 0, "currency": "", "orders": 0, "other": 0}


def test_строка_заказа():
    o = sh.order_row({"id": 9, "status": "confirmed", "total_cents": 7000, "currency": "UAH",
                      "contact": '{"name": "Оля"}', "bot_username": "zerno_bot",
                      "created_at": datetime(2026, 12, 20, tzinfo=timezone.utc)})
    assert o["status_label"] == "Подтверждён" and o["name"] == "Оля" and o["bot"] == "zerno_bot"
    assert sh.order_row({"id": 1, "status": "new", "contact": "битый"})["name"] == ""
