"""Паспорт бизнеса: факты из своих заказов за год, без ИИ и без оценки стоимости."""
from datetime import datetime, timezone
from pathlib import Path

from services import crm_business_passport as bp


def _o(buyer, month, total, cur="UAH", items=None):
    return {"buyer": buyer, "created_at": datetime(2026, month, 5, tzinfo=timezone.utc),
            "total_cents": total, "currency": cur, "items": items or []}


ROWS = [
    _o(1, 9, 10000, items=[{"name": "Свеча", "qty": 1, "price_cents": 10000}]),
    _o(1, 10, 20000, items=[{"name": "Свеча", "qty": 2, "price_cents": 10000}]),
    _o(2, 10, 5000, items=[{"name": "Мыло", "qty": 1, "price_cents": 5000}]),
    _o(3, 11, 5000, items='[{"name": "Мыло", "qty": 1, "price_cents": 5000}]'),
    _o(4, 11, 10000, items=[{"name": "Свеча", "qty": 1, "price_cents": 10000}]),
    _o(5, 11, 999, cur="USD"),
]


def test_facts_main_currency_and_repeat():
    f = bp.facts(ROWS)
    assert f["currency"] == "UAH" and f["orders"] == 5 and f["revenue"] == 50000
    assert f["buyers"] == 4 and f["repeat_share"] == 25 and f["avg_check"] == 10000
    assert f["months"] == [("2026-09", 10000), ("2026-10", 25000), ("2026-11", 15000)]
    assert f["top_item"] == "Свеча" and f["top_share"] == 80 and f["best_month"] == "2026-10"


def test_text_warns_on_one_product_and_has_no_valuation():
    t = bp.text(bp.facts(ROWS))
    assert "вернулись за второй покупкой 25%" in t and "зависит от одного товара" in t
    assert "без оценки стоимости" in t
    assert "мало заказов" in bp.text(None)


def test_too_few_orders():
    assert bp.facts(ROWS[:3]) is None and bp.facts([]) is None


def test_csv_and_wiring():
    raw = bp.to_csv(bp.facts(ROWS)).decode("utf-8")
    assert raw.lstrip("\ufeff").splitlines()[1] == "2026-09;100.00"
    root = Path(bp.__file__).parents[1]
    assert "anthropic" not in Path(bp.__file__).read_text()
    assert '"crmbook:passport"' in (root / "bot/handlers/crm_plan.py").read_text()
    assert "crmbook:passport" in (root / "services/crm_sales_book.py").read_text()
