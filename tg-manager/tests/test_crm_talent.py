"""Маршрутизация по таланту: кто в команде чаще доводит до заказа."""
from pathlib import Path

from services import crm_talent as ct


def _r(name, won, n):
    return {"name": name, "won": won, "dialogs": n}


def test_best_and_line():
    b = ct.best([_r("Ира", 12, 30), _r("Олег", 3, 20), _r("Новичок", 5, 5)])
    assert b == {"name": "Ира", "won": 12, "dialogs": 30, "pct": 40, "rest_pct": 15}
    t = ct.line(b)
    assert t.startswith("🎯 Чаще всех до заказа доводит Ира: 12 из 30 диалогов (40%)")
    assert "у остальных 15%" in t


def test_no_hint_when_close_or_small():
    assert ct.best([_r("Ира", 8, 30), _r("Олег", 5, 20)]) is None   # 27% vs 25%
    assert ct.best([_r("Ира", 12, 30)]) is None                    # один человек
    assert ct.best([_r("Ира", 9, 9), _r("Олег", 1, 20)]) is None    # мало диалогов у лучшего
    assert ct.best([_r("Ира", 9, 10), _r("Олег", 14, 20)]) is None  # 90 vs 70: меньше чем в 1,5 раза
    assert ct.line(None) is None


def test_name_escaped():
    assert "&lt;b&gt;" in ct.line({"name": "<b>", "won": 1, "dialogs": 10, "pct": 10, "rest_pct": 0})


def test_sql_and_wiring():
    assert "d.owner_id = $1" in ct._SQL and "status <> 'cancelled'" in ct._SQL
    assert "o.created_at >= d.created_at" in ct._SQL
    root = Path(ct.__file__).parents[1]
    assert "crm_talent" in (root / "services/crm_weekly.py").read_text()
    from services.crm_weekly import digest_text
    assert "🎯" in digest_text({"talent": "🎯 X"})
