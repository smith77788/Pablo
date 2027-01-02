"""Темп месяца против прошлого (Э1): SQL и арифметика, без ИИ."""
from pathlib import Path

from services import crm_pace as cp


def _row(**kw):
    r = {"currency": "UAH", "now_c": 4_200_000, "prev_same": 3_500_000, "prev_full": 5_200_000,
         "day": 15, "year": 2026, "month": 12}
    r.update(kw)
    return r


def test_pace_and_line():
    p = cp.pace(_row())
    assert p["pct"] == 20 and p["estimate"] == round(4_200_000 * 31 / 15)
    t = cp.line(p)
    assert t.startswith("📈 Месяц: 42 000 UAH") and "35 000 (+20%)" in t
    assert "около 86 800" in t and "52 000 за прошлый месяц" in t and "Отстаём" not in t


def test_behind_adds_hint():
    t = cp.line(cp.pace(_row(now_c=2_000_000)))
    assert "(-43%)" in t and "Отстаём" in t


def test_too_early_or_nothing_to_compare():
    assert cp.pace(_row(day=3)) is None
    assert cp.pace(_row(prev_same=0)) is None
    assert cp.pace(_row(prev_full=0)) is None
    assert cp.line(None) is None
    assert cp.pace(cp.pick([]) or {}) is None


def test_pick_main_currency():
    rows = [_row(currency="USD", now_c=100, prev_full=100), _row()]
    assert cp.pick(rows)["currency"] == "UAH"
    assert cp.pick([_row(now_c=0, prev_full=0)]) is None


def test_sql_and_wiring():
    assert "status <> 'cancelled'" in cp._SQL and "owner_id = $1" in cp._SQL and "LEAST(" in cp._SQL
    root = Path(cp.__file__).parents[1]
    assert "crm_pace" in (root / "services/crm_weekly.py").read_text()
    from services.crm_weekly import digest_text
    assert "📈 Месяц" in digest_text({"pace": "📈 Месяц: 1"})


def test_forecast_accuracy_line():
    snaps = [{"currency": "UAH", "estimate": 9_000_000}, {"currency": "USD", "estimate": 100}]
    rows = [{"currency": "UAH", "prev_full": 10_000_000}]
    t = cp.check_line(snaps, rows, day=5)
    assert t == "🎯 Прогноз на прошлый месяц был около 90 000 UAH, вышло 100 000 UAH: точность 90%."
    assert cp.check_line(snaps, rows, day=11) is None
    assert cp.check_line([], rows, day=2) is None
    assert cp.check_line(snaps, [{"currency": "UAH", "prev_full": 0}], day=2) is None
    assert cp.check_line([{"currency": "UAH", "estimate": 30_000_000}], rows, day=1).endswith("точность 0%.")


def test_snapshot_sql():
    assert "ON CONFLICT (owner_id, month, currency) DO NOTHING" in cp._SNAP_SQL
    assert "owner_id = $1" in cp._PREV_SNAP_SQL and cp.SNAP_DAY == 14
    root = Path(cp.__file__).parents[1]
    assert "crm_pace_snaps" in (root / "schema_v504_crm_pace_snaps.sql").read_text()
