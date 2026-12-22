"""Закупка под прогноз (С8): на сколько дней хватит остатка и сколько докупить."""
from pathlib import Path

from services import crm_stock as cs


def test_plan_and_line():
    rows = [{"name": "Свеча", "stock": 6, "sold": 60},       # 2 в день → 3 дня
            {"name": "Мыло", "stock": 100, "sold": 30},      # 1 в день → 100 дней, не попадает
            {"name": "Чай", "stock": 0, "sold": 9},          # нет на складе
            {"name": "Редкий", "stock": 1, "sold": 2}]       # мало продаж
    p = cs.plan(rows)
    assert [x["name"] for x in p] == ["Чай", "Свеча"]
    assert p[1] == {"name": "Свеча", "stock": 6, "per_week": 14, "days": 3, "buy": 54}
    t = cs.line(p)
    assert t.startswith("📦 Скоро закончится (по остатку в каталоге): «Чай» — уже нет")
    assert "«Свеча» — осталось 6 шт., хватит дней на 3, продаётся около 14 шт. в неделю, на месяц докупить ~54" in t


def test_less_than_a_day_and_escape():
    t = cs.line(cs.plan([{"name": "<b>", "stock": 1, "sold": 90}]))
    assert "&lt;b&gt;" in t and "меньше чем на день" in t


def test_nothing():
    assert cs.line(cs.plan([])) is None
    assert cs.plan([{"name": "x", "stock": None, "sold": 50}])[0]["stock"] == 0


def test_sql_and_wiring():
    assert "o.owner_id = $1" in cs._SQL and "p.owner_id = $1" in cs._SQL
    assert "status <> 'cancelled'" in cs._SQL and "stock_qty IS NOT NULL" in cs._SQL
    root = Path(cs.__file__).parents[1]
    assert "crm_stock" in (root / "services/crm_weekly.py").read_text()
    from services.crm_weekly import digest_text
    assert "📦 Скоро" in digest_text({"stock": "📦 Скоро закончится: x"})
