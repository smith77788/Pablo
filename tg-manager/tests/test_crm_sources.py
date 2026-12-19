"""Откуда клиенты: люди, покупатели и деньги по ссылкам бота."""
from __future__ import annotations

from services import crm_sources as S
from services import crm_weekly


def test_summarize_and_line():
    rows = [{"link_id": 1, "name": "Канал", "people": 12, "buyers": 3, "currency": "USD", "cents": 100},
            {"link_id": 1, "name": "Канал", "people": 12, "buyers": 3, "currency": "UAH", "cents": 450000},
            {"link_id": 2, "name": "Реклама", "people": 30, "buyers": 0, "currency": None, "cents": None}]
    items = S.summarize(rows)
    assert items[0] == {"link_id": 1, "name": "Канал", "people": 12, "buyers": 3,
                        "money": {"UAH": 450000, "USD": 100}}
    text = S.line(items)
    assert text.startswith("🔗 Откуда клиенты за 90 дней: «Канал» — 12 чел., с заказом 3 на 4 500 UAH")
    assert "«Реклама» — 30 чел., с заказом 0" in text
    assert S.line([]) is None


def test_first_touch_and_weekly_line():
    assert "DISTINCT ON (dv.user_id)" in S.REPORT_SQL and "o.created_at >= v.visited_at" in S.REPORT_SQL
    assert "🔗 x" in crm_weekly.digest_text({"sources": "🔗 x"})


def test_report_inserts_labels_and_amounts_as_plain_text():
    rows = [{"link_id": 1, "name": "Студия & магазин", "people": 2, "buyers": 1,
             "currency": "X&Y", "cents": 100}]
    rendered = crm_weekly.digest_text({"sources": S.line(S.summarize(rows))})
    assert "Студия &amp; магазин" in rendered
    assert "1 X&amp;Y" in rendered
