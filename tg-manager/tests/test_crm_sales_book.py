"""Книга продаж за месяц: итоги по валютам и CSV для бухгалтера, без ИИ."""
import csv
import io
from datetime import date, datetime, timezone
from pathlib import Path

from services import crm_sales_book as book

ROWS = [
    {"id": 1, "created_at": datetime(2026, 11, 3, tzinfo=timezone.utc), "customer_name": "Оля",
     "customer_username": "olya", "items": [{"name": "Свеча", "qty": 2, "price_cents": 1000}],
     "total_cents": 2000, "discount_cents": 0, "currency": "uah", "status": "done",
     "paid_at": datetime(2026, 11, 3, tzinfo=timezone.utc), "paid_amount": 2000, "paid_currency": "UAH"},
    {"id": 2, "created_at": datetime(2026, 11, 9, tzinfo=timezone.utc), "customer_name": "=HYPERLINK(1)",
     "customer_username": "", "items": '[{"name": "Мыло", "qty": 1}]', "total_cents": 500,
     "discount_cents": 50, "currency": "UAH", "status": "new", "paid_at": None,
     "paid_amount": None, "paid_currency": None},
    {"id": 3, "created_at": datetime(2026, 11, 20, tzinfo=timezone.utc), "customer_name": "Ира",
     "customer_username": "", "items": [], "total_cents": 900, "currency": "USD",
     "status": "cancelled", "paid_at": None},
]


def test_summary_by_currency():
    s = book.summary(ROWS)
    assert s["UAH"] == {"orders": 2, "revenue": 2500, "paid": 2000, "unpaid": 500, "cancelled": 0}
    assert s["USD"]["cancelled"] == 1 and s["USD"]["revenue"] == 0


def test_text_says_draft_and_totals():
    t = book.text(date(2026, 11, 1), book.summary(ROWS))
    assert "ноябрь 2026" in t and "черновик" in t and "подаёте вы сами" in t
    assert "заказов 2, выручка 25.00" in t and "ждёт оплаты 5.00" in t and "отмен 1" in t
    assert book.text(date(2026, 11, 1), {}) is None


def test_csv_rows_and_formula_guard():
    raw = book.to_csv(ROWS).decode("utf-8")
    assert raw.startswith("\ufeff")
    rows = list(csv.reader(io.StringIO(raw.lstrip("\ufeff")), delimiter=";"))
    assert rows[0][0] == "Дата" and len(rows) == 4
    assert rows[1][2] == "Оля @olya" and rows[1][3] == "Свеча × 2" and rows[1][8] == "20.00"
    assert not rows[2][2].startswith("=") and rows[2][3] == "Мыло × 1"
    assert rows[3][7] == "отменён"


def test_month_bounds():
    assert book.month_bounds(date(2026, 12, 1)) == (date(2026, 12, 1), date(2027, 1, 1))


def test_no_ai_runs_in_main_and_buttons_handled():
    src = Path(book.__file__).read_text()
    assert "anthropic" not in src and "ai_client" not in src
    root = Path(book.__file__).parents[1]
    assert "crm_sales_book" in (root / "main.py").read_text()
    h = (root / "bot/handlers/crm_plan.py").read_text()
    assert '"crmbook:get:"' in h and '"crmbook:off"' in h
