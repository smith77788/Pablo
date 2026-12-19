"""Подсказка о найме и расчёт по команде: без ИИ, решает владелец."""
from pathlib import Path

from services import crm_team_load as tl


def test_hint_needs_late_replies_and_growth():
    assert tl.hint({"late": 2, "new_week": 100, "new_prev4": 120}) is None
    assert tl.hint({"late": 6, "new_week": 30, "new_prev4": 120}) is None
    t = tl.hint({"late": 6, "new_week": 45, "new_prev4": 120, "team": 2})
    assert "6 раз ждали" in t and "обычно около 30" in t and "в команде 2" in t


def test_hint_many_late_alone():
    t = tl.hint({"late": 12, "new_week": 10, "new_prev4": 40, "team": 0})
    assert t and "отвечаете вы один" in t and "Новых диалогов" not in t


def test_team_text_is_calculation_only():
    t = tl.team_text([{"name": "Аня <b>", "orders": 3, "revenue": 450000, "currency": "uah"}])
    assert "Аня &lt;b&gt;: заказов 3 на 4 500.00 UAH" in t
    assert "ничего не начисляет и не платит" in t
    assert tl.team_text([]) is None


def test_wiring():
    root = Path(tl.__file__).parents[1]
    assert "anthropic" not in Path(tl.__file__).read_text()
    assert "crm_team_load" in (root / "services/crm_weekly.py").read_text()
    assert "crm_team_load" in (root / "services/crm_sales_book.py").read_text()
