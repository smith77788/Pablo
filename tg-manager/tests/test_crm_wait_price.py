"""Цена стала как просили: только по согласию клиента, без ИИ, без отправки."""
from pathlib import Path

from services import crm_wait_price as wp
from services.crm_morning_plan import plan_text

PRODUCTS = [{"id": 1, "name": "Ароматическая свеча", "sku": "", "price_cents": 29900},
            {"id": 2, "name": "Мыло ручной работы", "sku": "", "price_cents": 12000}]


def _w(item, want, name="Оля"):
    return {"id": 1, "item": item, "want_price": want, "contact_id": "c", "name": name}


def test_price_at_or_under_threshold():
    m = wp.matches([_w("ароматическая свеча", 300), _w("ароматическая свеча", 299)], PRODUCTS)
    assert len(m) == 2 and m[0]["product"] == "Ароматическая свеча"
    assert wp.matches([_w("ароматическая свеча", 250)], PRODUCTS) == []


def test_ambiguous_or_unknown_skipped():
    both = [{"id": 1, "name": "Свеча большая", "sku": "", "price_cents": 100},
            {"id": 2, "name": "Свеча малая", "sku": "", "price_cents": 100}]
    assert wp.matches([_w("свеча", 300)], both) == []
    assert wp.matches([_w("плед", 300)], PRODUCTS) == []


def test_label_and_plan_row():
    m = wp.matches([_w("ароматическая свеча", 300)], PRODUCTS)[0]
    assert wp.label(m) == "Оля («ароматическая свеча» ≤ 300)"
    t = plan_text({"wait_price": (1, [wp.label(m)])})
    assert t and "💸 Цена стала как просили" in t and "Оля" in t


def test_only_notify_and_recent_in_sql():
    assert "w.notify" in wp._WISHES_SQL and "kind = 'price'" in wp._WISHES_SQL
    assert "updated_at > NOW()" in wp._PRODUCTS_SQL and "in_stock" in wp._PRODUCTS_SQL
    root = Path(wp.__file__).parents[1]
    assert "crm_wait_price" in (root / "services/crm_morning_plan.py").read_text()
