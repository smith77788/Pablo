"""Выполнение обещаний за месяц: внутренняя цифра для владельца, без ИИ."""
from pathlib import Path

from services import crm_promise_rate as pr


def test_rate():
    r = pr.rate(["done"] * 9 + ["open"])
    assert r == {"total": 10, "kept": 9, "broken": 1, "pct": 90}
    assert pr.rate([])["pct"] is None


def test_line_with_previous_and_low_rate():
    t = pr.line(pr.rate(["done"] * 3 + ["open", "check"]), pr.rate(["done"] * 5))
    assert "выполнено 3 из 5 (60%), месяцем раньше 100%" in t
    assert "Не выполнено 2" in t and "обещать реже" in t


def test_too_few():
    assert pr.line(pr.rate(["done"] * 4)) is None
    t = pr.line(pr.rate(["done"] * 6), pr.rate(["done"]))
    assert t.endswith("(100%).") and "месяцем раньше" not in t


def test_sql_and_wiring():
    assert "who = 'us'" in pr._SQL and "status <> 'cancelled'" in pr._SQL and "due_at < NOW()" in pr._SQL
    root = Path(pr.__file__).parents[1]
    assert "crm_promise_rate" in (root / "services/crm_weekly.py").read_text()


def test_weekly_does_not_repeat_promise_and_wish_lines():
    from services.crm_weekly import digest_text
    t = digest_text({"promises": {"kept": 3, "broken": 1}, "promise_rate": "🤝 Обещания клиентам за месяц: X",
                     "wishes": [{"item": "свеча", "n": 3}], "demand": "🗳 Спрос: Y"})
    assert t.count("🤝") == 1 and "🛍 Закупить" not in t
    t2 = digest_text({"promises": {"kept": 3, "broken": 1}, "wishes": [{"item": "свеча", "n": 3}]})
    assert "🤝 Наши обещания" in t2 and "🛍 Закупить" in t2
