"""Откуда клиенты: люди, покупатели и деньги по ссылкам бота."""
from __future__ import annotations

from services import crm_sources as S
from services import crm_weekly


def test_summarize_and_line():
    rows = [{"name": "Канал", "people": 9, "buyers": 0, "currency": None, "cents": 0},
            {"name": "Канал", "people": 3, "buyers": 3, "currency": "UAH", "cents": 450000},
            {"name": "Реклама", "people": 30, "buyers": 0, "currency": None, "cents": 0}]
    items = S.summarize(rows)
    assert items[0] == {"name": "Канал", "people": 12, "buyers": 3, "money": {"UAH": 450000}}
    text = S.line(items)
    assert text.startswith("🔗 Откуда клиенты за 90 дней: «Канал» — 12 чел., купили 3 на 4 500 UAH")
    assert "«Реклама» — 30 чел., купили 0" in text
    assert S.line([]) is None


def test_first_touch_and_weekly_line():
    assert "DISTINCT ON (dv.user_id)" in S.REPORT_SQL and "o.created_at >= v.visited_at" in S.REPORT_SQL
    assert "🔗 x" in crm_weekly.digest_text({"sources": "🔗 x"})
