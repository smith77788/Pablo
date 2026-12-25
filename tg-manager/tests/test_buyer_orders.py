"""Все заказы покупателя в одном кармане (services/buyer_orders)."""
from datetime import datetime, timedelta, timezone

from services import buyer_orders as bo

NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)


def test_пусто_объясняет():
    assert "пока нет" in bo.render([], NOW)


def test_заказ_у_продавца_и_затянувшийся_этап():
    rows = [{"id": 5, "status": "confirmed", "items": [{"name": "Пуховик"}],
             "total_cents": 450000, "currency": "UAH", "shop": "Тёплый дом",
             "created_at": NOW - timedelta(days=4), "updated_at": NOW - timedelta(days=3)},
            {"id": 6, "status": "shipping", "items": [{"name": "Шарф"}],
             "total_cents": 50000, "currency": "UAH", "shop": "<x>",
             "created_at": NOW - timedelta(days=1), "updated_at": NOW - timedelta(hours=5)}]
    out = bo.render(rows, NOW)
    assert "№5 Тёплый дом: Пуховик" in out and "подтверждён" in out
    assert "уже 3 дн." in out
    assert "&lt;x&gt;" in out and out.count("⏳") == 1
