"""Акция недели: залежавшийся товар или набор с хитом, без ИИ."""
from __future__ import annotations

import pathlib
from datetime import datetime, timedelta, timezone

from services import crm_promo as P
from services import crm_weekly

ROOT = pathlib.Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=90)


def _p(name, sku="", qty=None, price=10000, related="", created=OLD):
    return {"name": name, "sku": sku, "stock_qty": qty, "price_cents": price, "currency": "UAH",
            "related_skus": related, "created_at": created}


def test_stale_product_with_most_money_on_shelf():
    products = [_p("Чай", "tea"), _p("Кружка", "mug", qty=12, price=30000), _p("Ложка", qty=5, price=1000),
                _p("Новинка", qty=50, created=NOW - timedelta(days=5))]
    idea = P.pick(products, {"чай": 7}, NOW)
    assert idea["kind"] == "stale" and idea["product"]["name"] == "Кружка" and idea["hit"]["name"] == "Чай"
    text = P.line(idea)
    assert "«Кружка» больше 30 дней без продаж" in text and "12 шт." in text and "3 600 UAH" in text
    assert "хитом «Чай»" in text


def test_quiet_shop_gets_no_discount_idea():
    assert P.pick([_p("Кружка", qty=12)], {}, NOW) is None


def test_bundle_with_related_product():
    products = [_p("Чай", "tea", related="mug"), _p("Кружка", "mug", qty=2)]
    idea = P.pick(products, {"чай": 5, "кружка": 1}, NOW)
    assert idea["kind"] == "bundle" and "набор «Чай» + «Кружка»" in P.line(idea)
    assert P.pick(products, {"чай": 2}, NOW) is None


def test_digest_line_and_no_ai():
    text = crm_weekly.digest_text({"promo": "📣 Идея акции: тест"})
    assert "📣 Идея акции: тест" in text
    assert "ai_gateway" not in (ROOT / "services/crm_promo.py").read_text(encoding="utf-8")
